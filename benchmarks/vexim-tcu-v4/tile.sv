// One physical read/write port. Each word holds sixteen lanes.
module tcu4_bank(input logic clk, en, wr, input logic [10:0] addr,
                 input logic [127:0] din, output logic [127:0] data_out);
`ifdef TCU4_ASAP7
    fakeram_2048x128 ram(.clk(clk), .ce_in(en), .we_in(wr), .addr_in(addr),
                         .wd_in(din), .rd_out(data_out));
`else
    logic [127:0] words [2048];
    always_ff @(posedge clk)
        if (en) begin
            if (wr) words[addr] <= din;
            else data_out <= words[addr];
        end
`endif
endmodule

module tcu4_clock_gate(input logic clk, en, output logic gated);
`ifdef TCU4_ASAP7
    ICGx1_ASAP7_75t_R icg (.CLK(clk), .ENA(en), .SE(1'b0), .GCLK(gated));
`else
    logic latch_en;
    always_latch
        if (!clk) latch_en = en;
    assign gated = clk && latch_en;
`endif
endmodule

// Both lanes use signed 4 x 4 multipliers.
module tcu4_pe(input logic gated, clear, issue, commit,
               input logic [15:0] activation,
               input logic [7:0] weight,
               input logic [3:0] select_pair,
               output logic signed [11:0] partial);
    wire signed [3:0] a0 = weight[3:0] == 0 ? 4'sd0 : activation[{select_pair[1:0], 2'b0}+:4];
    wire signed [3:0] a1 = weight[7:4] == 0 ? 4'sd0 : activation[{select_pair[3:2], 2'b0}+:4];
    wire signed [7:0] p0 = a0 * $signed(weight[3:0]);
    wire signed [7:0] p1 = a1 * $signed(weight[7:4]);
    logic signed [8:0] products;
    always_ff @(posedge gated) begin
        if (issue)
            products <= 9'(p0) + 9'(p1);
        if (clear)
            partial <= 0;
        else if (commit)
            partial <= partial + 12'(products);
    end
endmodule

module vexim_tcu_v4_tile(
    input logic clk, rst,
    input logic [3:0] load_valid,
    input logic [10:0] load_addr [4],
    input logic [127:0] load_data [4],
    input logic cmd_valid, output logic cmd_ready, cmd_error,
    input logic [11:0] cmd_k,
    input logic [1:0] cmd_mode,
    input logic cmd_block32,
    input logic signed [9:0] cmd_base,
    input logic out_ready,
    output logic out_valid,
    output logic [3:0] out_col,
    output logic [511:0] out_data,
    output logic mac_issue,
    output logic [15:0] row_enable
`ifdef TCU4_PROFILE
    , output logic [1:0] cycle_phase
`endif
);
    localparam logic [10:0] ScaleStart = 1024;
    localparam logic [10:0] TotalStart = 1152;
    typedef enum logic [3:0] {IDLE, SCALE_RD, SCALE_LATCH, CLEAR, ISSUE,
                             DRAIN, FOLD, OUTPUT_RD, OUTPUT} state_t;
    state_t state;
    logic sparse;
    logic [7:0] blocks;
    logic [6:0] block_index;
    logic [2:0] step;
    logic [1:0] drain;
    logic [3:0] column;
    logic signed [9:0] base;
    logic mem_valid, pe_valid, parity;
    logic [127:0] data [4];
    logic [127:0] bank_input [4];
    logic [127:0] a_scale, b_scale;
    logic [3:0] rd_en, wr_en;
    logic [10:0] address [4];
    wire signed [11:0] partial [16][16];
    logic [7:0] weights_q [16];
    logic [3:0] selectors_q [16];

    logic fold_phase, last_issued;
    logic [2:0] fold_pipe;
    logic [3:0] fold_col [3];
    logic [2:0] first_block;
    logic [2:0] last_column;
    wire read_total = state == FOLD && !fold_phase && !last_issued;
    wire write_total = state == FOLD && fold_pipe[2];
    wire end_block = {1'b0,block_index} + 8'd1 == blocks;
    wire [9:0] step_address = sparse ? {1'b0,block_index,2'b0} + 10'(step) :
                                                    {block_index,3'b0} + 10'(step);
    wire valid_command = cmd_k != 0 && cmd_k <= 2048 && cmd_k[3:0] == 0 &&
                         !cmd_block32 && (cmd_mode == 1 || cmd_mode == 2);
    assign cmd_ready = state == IDLE && !rst;
    assign cmd_error = cmd_ready && cmd_valid && (!valid_command || |load_valid);
    assign out_valid = state == OUTPUT;
    assign out_col = column;
    assign mac_issue = state == ISSUE;
`ifdef TCU4_PROFILE
    always_comb begin
        if (pe_valid)
            cycle_phase = 0;
        else case (state)
            ISSUE, DRAIN, FOLD, OUTPUT_RD, OUTPUT: cycle_phase = 2;
            default: cycle_phase = 3;
        endcase
    end
`endif

    always_comb begin
        rd_en = 0;
        wr_en = 0;
        for (int bank = 0; bank < 4; bank++) begin
            address[bank] = load_addr[bank];
            if (cmd_ready && !cmd_valid)
                wr_en[bank] = load_valid[bank] && load_addr[bank] < TotalStart;
        end
        case (state)
            SCALE_RD: begin
                rd_en = 4'b1001;
                address[0] = ScaleStart + 11'(block_index);
                address[3] = address[0];
            end
            ISSUE: begin
                rd_en[2] = 1;
                address[2] = {1'b0,step_address};
                if (sparse) begin
                    rd_en[1:0] = 2'b11;
                    rd_en[3] = 1;
                    address[0] = {1'b0,step_address};
                    address[1] = {1'b0,step_address};
                    address[3] = {2'b0,step_address[9:1]};
                end else begin
                    rd_en[{1'b0,step_address[0]}] = 1;
                    address[0] = {2'b0,step_address[9:1]};
                    address[1] = {2'b0,step_address[9:1]};
                end
            end
            FOLD, OUTPUT_RD: begin
                rd_en = {4{read_total || state == OUTPUT_RD}};
                wr_en = {4{write_total}};
                for (int bank = 0; bank < 4; bank++)
                    address[bank] = TotalStart + (write_total ? 11'(fold_col[2]) : 11'(column));
            end
            default: begin end
        endcase
    end

    for (genvar bank=0; bank<4; bank++) begin : memory
        tcu4_bank storage(.clk(clk), .en(wr_en[bank] || rd_en[bank]), .wr(wr_en[bank]),
                          .addr(address[bank]), .din(bank_input[bank]), .data_out(data[bank]));
    end

    // This stage terminates the mode and SRAM fanout paths before the PEs.
    for (genvar c=0; c<16; c++) begin : input_columns
        always_ff @(posedge clk)
            if (mem_valid) begin
                weights_q[c] <= data[2][8*c+:8];
                selectors_q[c] <= sparse ? (parity ? data[3][64+4*c+:4] : data[3][4*c+:4]) : 4'b0100;
            end
    end

    for (genvar r=0; r<16; r++) begin : rows
        logic [15:0] activation_q;
        logic commit;
        wire [7:0] dense_pair = parity ? data[1][8*r+:8] : data[0][8*r+:8];
        wire issue = pe_valid && |activation_q;
        wire clear_pe = rst || state == CLEAR;
        wire gated;
        always_ff @(posedge clk) begin
            if (mem_valid)
                activation_q <= sparse ? {data[1][8*r+:8], data[0][8*r+:8]} :
                                         {8'b0, dense_pair};
            commit <= !rst && issue;
        end
        assign row_enable[r] = clear_pe || issue || commit;
        tcu4_clock_gate gate(.clk(clk), .en(row_enable[r]), .gated(gated));

        for (genvar c=0; c<16; c++) begin : columns
            tcu4_pe pe(.gated(gated), .clear(clear_pe), .issue(issue), .commit(commit),
                       .activation(activation_q), .weight(weights_q[c]),
                       .select_pair(selectors_q[c]), .partial(partial[r][c]));
        end
    end

    function automatic logic signed [31:0] saturate_sum(input logic signed [32:0] x);
        if (x[32] == x[31])
            return x[31:0];
        return x[32] ? 32'sh80000000 : 32'sh7fffffff;
    endfunction

    // Partial products need just 12 signed bits for a block of 16.
    // Left shifts carry 43 bits for overflow detection; right shifts
    // retain a guard bit plus a sticky bit for round-to-nearest-even.
    function automatic logic signed [31:0] finish_alignment(
        input logic signed [42:0] left_shift, input logic signed [12:0] right_shift,
        input logic right, left_overflow, right_zero, negative, nonzero, sticky
    );
        logic signed [11:0] quotient;
        quotient = right_shift[12:1];
        if (!nonzero || right_zero)
            return 0;
        if (right)
            return 32'(quotient) + 32'(right_shift[0] && (sticky || quotient[0]));
        if (left_overflow || left_shift[42:31] != {12{left_shift[31]}})
            return negative ? 32'sh80000000 : 32'sh7fffffff;
        return left_shift[31:0];
    endfunction

    // Four groups of four outputs share the idle operand SRAMs. Reads
    // issue on even cycles and the pipelined writes land on odd cycles.
    wire [7:0] column_scale = b_scale[8*column+:8];
    for (genvar r=0; r<16; r++) begin : fold_rows
        logic signed [11:0] dot_q;
        logic signed [10:0] a_relative, delta_q;
        logic signed [42:0] left_q;
        logic signed [12:0] right_q;
        logic right, left_overflow, right_zero, negative, nonzero, sticky;
        logic signed [31:0] previous_q, aligned_q, total_q;
        wire [4:0] right_amount = 5'(-delta_q);
        wire [11:0] sticky_mask = (12'd1 << (right_amount - 5'd1)) - 1'b1;
        wire [31:0] stored = data[r/4][32*(r%4)+:32];
        wire [31:0] result = saturate_sum(33'(aligned_q) + 33'(total_q));
        assign out_data[32*r+:32] = stored;
        assign bank_input[r/4][32*(r%4)+:32] = write_total ? result : load_data[r/4][32*(r%4)+:32];
        always_ff @(posedge clk) begin
            if (state == CLEAR)
                a_relative <= $signed({3'b0,a_scale[8*r+:8]}) - 11'sd254 - 11'(base);
            if (read_total) begin
                dot_q <= partial[r][column];
                delta_q <= a_relative + $signed({3'b0,column_scale});
            end
            if (fold_pipe[0]) begin
                left_q <= 43'(dot_q) <<< delta_q[4:0];
                right_q <= $signed({dot_q,1'b0}) >>> right_amount;
                right <= delta_q < 0;
                left_overflow <= delta_q >= 31;
                right_zero <= delta_q <= -13;
                negative <= dot_q[11];
                nonzero <= dot_q != 0;
                sticky <= |($unsigned(dot_q) & sticky_mask);
                previous_q <= first_block[0] ? 32'sd0 : $signed(stored);
            end
            if (fold_pipe[1]) begin
                aligned_q <= finish_alignment(left_q, right_q, right, left_overflow,
                                              right_zero, negative, nonzero, sticky);
                total_q <= previous_q;
            end
        end
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            state <= IDLE;
            mem_valid <= 0;
            pe_valid <= 0;
            fold_pipe <= 0;
            parity <= 0;
            column <= 0;
            block_index <= 0;
            step <= 0;
        end else begin
            mem_valid <= state == ISSUE;
            pe_valid <= mem_valid;
            if (state == ISSUE)
                parity <= step_address[0];
            fold_pipe <= {fold_pipe[1:0], read_total};
            if (read_total) begin
                fold_col[0] <= column;
                first_block[0] <= block_index == 0;
                last_column[0] <= column == 15;
            end
            for (int i=1; i<3; i++) begin
                fold_col[i] <= fold_col[i-1];
                first_block[i] <= first_block[i-1];
                last_column[i] <= last_column[i-1];
            end
            case (state)
                IDLE: if (cmd_valid && cmd_ready && !cmd_error) begin
                    blocks <= cmd_k[11:4];
                    sparse <= cmd_mode == 2;
                    base <= cmd_base;
                    block_index <= 0;
                    state <= SCALE_RD;
                end
                SCALE_RD: state <= SCALE_LATCH;
                SCALE_LATCH: begin
                    a_scale <= data[0];
                    b_scale <= data[3];
                    state <= CLEAR;
                end
                CLEAR: begin
                    step <= 0;
                    state <= ISSUE;
                end
                ISSUE: begin
                    if (step == (sparse ? 3'd3 : 3'd7)) begin
                        drain <= 0;
                        state <= DRAIN;
                    end else
                        step <= step + 1'b1;
                end
                DRAIN: begin
                    if (drain == 2) begin
                        column <= 0;
                        fold_phase <= 0;
                        last_issued <= 0;
                        state <= FOLD;
                    end else
                        drain <= drain + 1'b1;
                end
                FOLD: begin
                    fold_phase <= !fold_phase;
                    if (read_total) begin
                        column <= column + 1'b1;
                        last_issued <= column == 15;
                    end
                    if (write_total && last_column[2]) begin
                        if (end_block)
                            state <= OUTPUT_RD;
                        else begin
                            block_index <= block_index + 1'b1;
                            state <= SCALE_RD;
                        end
                    end
                end
                OUTPUT_RD: state <= OUTPUT;
                OUTPUT: if (out_ready) begin
                    column <= column + 1'b1;
                    state <= column == 15 ? IDLE : OUTPUT_RD;
                end
                default: state <= IDLE;
            endcase
        end
    end
endmodule
