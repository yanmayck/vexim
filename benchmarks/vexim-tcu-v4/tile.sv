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

// Each PE owns its clocked state. Keeping the register local prevents
// multi-clock partials from being inferred as one multi-port memory.
module tcu4_pe(input logic gated, clear, work_row,
               input logic [1:0] mode, input logic [7:0] a8, b,
               input logic [15:0] a4, input logic [3:0] sel,
               output logic signed [20:0] partial);
    wire signed [3:0] a_low = mode == 2 ? a4[4*int'(sel[1:0])+:4] : a8[3:0];
    wire signed [3:0] a_high = mode == 2 ? a4[4*int'(sel[3:2])+:4] : a8[7:4];
    wire active8 = work_row && mode == 0 && b != 0;
    wire low = work_row && mode != 0 && a_low != 0 && b[3:0] != 0;
    wire high = work_row && mode != 0 && a_high != 0 && b[7:4] != 0;
    // The two lanes share the INT8 multiplier. Its lower weight
    // nibble is unsigned in INT8 and signed in the packed mode.
    wire signed [7:0] a0 = active8 ? $signed(a8) : low ? 8'(a_low) : 8'sd0;
    wire signed [7:0] a1 = active8 ? $signed(a8) : high ? 8'(a_high) : 8'sd0;
    wire signed [4:0] b0 = active8 ? $signed({1'b0,b[3:0]}) :
                                        low ? $signed({b[3],b[3:0]}) : 5'sd0;
    wire signed [3:0] b1 = active8 || high ? $signed(b[7:4]) : 4'sd0;
    wire signed [12:0] p0 = a0 * b0;
    wire signed [11:0] p1 = a1 * b1;
    always_ff @(posedge gated)
        if (clear)
            partial <= 0;
        else if (active8 || low || high)
            partial <= partial + 21'(p0) +
                (mode == 0 ? (21'(p1) <<< 4) : 21'(p1));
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
);
    // Banks 0/1 hold alternating A vectors. Bank 2 holds B values.
    // Bank 3 holds two groups of B selectors per beat and B exponents.
    typedef enum logic [3:0] {IDLE, SCALE_RD, SCALE_LATCH, CLEAR, ISSUE,
                             DRAIN, FOLD, OUTPUT} state_t;
    state_t state;
    logic [1:0] mode;
    logic block32;
    logic [11:0] k, offset;
    logic [6:0] block_index;
    logic [5:0] step;
    logic [3:0] column;
    logic signed [9:0] base;
    logic pending, parity;
    logic [127:0] data [4];
    logic [127:0] a_scale, b_scale;
    logic [3:0] read_en;
    logic [10:0] read_addr [4];
    wire signed [20:0] partial [16][16];
    logic signed [31:0] total [16][16];

    wire [5:0] block_size = block32 ? 6'd32 : 6'd16;
    // INT8 accepts a short tail; MX payloads have an entire block.
    wire [11:0] left = k - offset;
    wire [5:0] depth = left < 12'(block_size) ? left[5:0] : block_size;
    wire [5:0] count = mode == 0 ? depth : mode == 1 ? depth >> 1 : depth >> 2;
    wire [11:0] step_address = (mode == 0 ? offset : mode == 1 ? offset >> 1 : offset >> 2)
                               + 12'(step);
    wire end_block = offset + 12'(depth) == k;
    wire valid_command = cmd_k != 0 && cmd_k <= 2048 && cmd_mode != 3 &&
                         (cmd_mode == 0 || (cmd_block32 ? cmd_k[4:0] == 0 : cmd_k[3:0] == 0));
    assign cmd_ready = state == IDLE && !rst;
    assign cmd_error = cmd_ready && cmd_valid && (!valid_command || |load_valid);
    assign out_valid = state == OUTPUT;
    assign out_col = column;
    assign mac_issue = state == ISSUE;

    always_comb begin
        read_en = 0;
        for (int bank = 0; bank < 4; bank++)
            read_addr[bank] = 0;
        if (state == SCALE_RD) begin
            read_en = 4'b1001;
            read_addr[0] = 11'd1024 + 11'(block_index);
            read_addr[3] = 11'd1024 + 11'(block_index);
        end else if (state == ISSUE) begin
            read_en[2] = 1;
            read_addr[2] = step_address[10:0];
            if (mode == 2) begin
                read_en[1:0] = 2'b11;
                read_en[3] = 1;
                read_addr[0] = step_address[10:0];
                read_addr[1] = step_address[10:0];
                read_addr[3] = step_address[11:1];
            end else begin
                read_en[{1'b0,step_address[0]}] = 1;
                read_addr[0] = step_address[11:1];
                read_addr[1] = step_address[11:1];
            end
        end
    end

    for (genvar bank=0; bank<4; bank++) begin : memory
        wire wr = cmd_ready && !cmd_valid && load_valid[bank];
        tcu4_bank storage(.clk(clk), .en(wr || read_en[bank]), .wr(wr),
                          .addr(wr ? load_addr[bank] : read_addr[bank]),
                          .din(load_data[bank]), .data_out(data[bank]));
    end

    for (genvar r=0; r<16; r++) begin : rows
        wire [7:0] a8 = parity ? data[1][8*r+:8] : data[0][8*r+:8];
        wire [15:0] a4 = {data[1][8*r+:8], data[0][8*r+:8]};
        wire work_row = pending && (mode == 2 ? |a4 : |a8);
        wire gated;
        assign row_enable[r] = rst || state == CLEAR || work_row;
        tcu4_clock_gate gate(.clk(clk), .en(row_enable[r]), .gated(gated));

        for (genvar c=0; c<16; c++) begin : columns
            wire [7:0] b = data[2][8*c+:8];
            wire [3:0] sel = data[3][4*c+64*int'(parity)+:4];
            tcu4_pe pe(.gated(gated), .clear(rst || state == CLEAR), .work_row(work_row),
                       .mode(mode), .a8(a8), .b(b), .a4(a4), .sel(sel), .partial(partial[r][c]));
        end
    end

    function automatic logic signed [31:0] saturate(input logic signed [63:0] x);
        if (x > 64'sd2147483647) saturate = 32'sh7fffffff;
        else if (x < -64'sd2147483648) saturate = 32'sh80000000;
        else saturate = x[31:0];
    endfunction

    // One shifter per row is shared across the sixteen columns at block
    // boundaries. Round right shifts to nearest even and saturate both ends.
    function automatic logic signed [31:0] align_block(
        input logic signed [20:0] dot,
        input logic signed [10:0] delta
    );
        logic signed [31:0] q, biased;
        logic [5:0] sh;
        logic [31:0] low_mask, remainder, half_value;
        logic signed [63:0] left_shift;
        if (dot == 0)
            return 0;
        if (delta >= 31)
            return dot[20] ? 32'sh80000000 : 32'sh7fffffff;
        if (delta <= -22)
            return 0;
        if (delta >= 0) begin
            left_shift = 64'(dot) <<< delta[4:0];
            return saturate(left_shift);
        end
        sh = 6'(-delta);
        biased = 32'(dot);
        q = biased >>> sh[4:0];
        low_mask = (32'd1 << sh[4:0]) - 1;
        remainder = $unsigned(biased) & low_mask;
        half_value = 32'd1 << (sh[4:0] - 1'b1);
        return q + ((remainder > half_value || (remainder == half_value && q[0])) ? 32'sd1 : 32'sd0);
    endfunction

    for (genvar r=0; r<16; r++) begin : fold_rows
        wire signed [10:0] e_delta = mode == 0 ? 11'sd0 :
            $signed({3'b0,a_scale[8*r+:8]}) + $signed({3'b0,b_scale[8*int'(column)+:8]})
            - 11'sd254 - 11'(base);
        wire signed [31:0] aligned = align_block(partial[r][column], e_delta);
        assign out_data[32*r+:32] = total[r][column];
        always_ff @(posedge clk)
            if (state == FOLD)
                total[r][column] <= saturate(64'(aligned) +
                    (offset == 0 ? 64'sd0 : 64'(total[r][column])));
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            state <= IDLE;
            pending <= 0;
            parity <= 0;
            column <= 0;
            offset <= 0;
            block_index <= 0;
            step <= 0;
        end else begin
            pending <= state == ISSUE;
            if (state == ISSUE)
                parity <= step_address[0];
            case (state)
                IDLE: if (cmd_valid && cmd_ready && !cmd_error) begin
                    k <= cmd_k;
                    block32 <= cmd_block32;
                    base <= cmd_base;
                    mode <= cmd_mode;
                    offset <= 0;
                    block_index <= 0;
                    state <= cmd_mode == 0 ? CLEAR : SCALE_RD;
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
                    if (step+1'b1 == count)
                        state <= DRAIN;
                    else
                        step <= step+1'b1;
                end
                DRAIN: begin
                    column <= 0;
                    state <= FOLD;
                end
                FOLD: if (column == 15) begin
                    column <= 0;
                    if (end_block)
                        state <= OUTPUT;
                    else begin
                        offset <= offset + 12'(depth);
                        block_index <= block_index + 1'b1;
                        state <= mode == 0 ? CLEAR : SCALE_RD;
                    end
                end else column <= column + 1'b1;
                OUTPUT: if (out_ready) begin
                    if (column == 15)
                        state <= IDLE;
                    else
                        column <= column + 1'b1;
                end
                default: state <= IDLE;
            endcase
        end
    end
endmodule
