module tcu42_operand_bank(input logic clk, en, wr, input logic [8:0] addr,
                          input logic [127:0] din, output logic [127:0] data_out);
`ifdef TCU4_ASAP7
    fakeram_512x128 ram(.clk(clk), .ce_in(en), .we_in(wr), .addr_in(addr),
                        .wd_in(din), .rd_out(data_out));
`else
    logic [127:0] words [512];
    always_ff @(posedge clk)
        if (en) begin
            if (wr) words[addr] <= din;
            else data_out <= words[addr];
        end
`endif
endmodule

module vexim_tcu_v42_tile #(parameter int DIM = 16)(
    input logic clk, rst,
    input logic load_slot,
    input logic [DIM/4-1:0] load_valid,
    input logic [1:0] load_bank [DIM/4],
    input logic [10:0] load_addr [DIM/4],
    input logic [127:0] load_data [DIM/4],
    output logic [1:0] free_slot,
    input logic cmd_valid, cmd_slot,
    output logic cmd_ready, cmd_error,
    input logic [11:0] cmd_k,
    input logic [1:0] cmd_mode,
    input logic cmd_block32,
    input logic signed [9:0] cmd_base,
    input logic out_ready,
    output logic out_valid,
    output logic [$clog2(DIM)-1:0] out_col,
    output logic [32*DIM-1:0] out_data,
    output logic mac_issue,
    output logic [DIM-1:0] row_enable,
    output logic [1:0] cycle_phase
);
    localparam int STRIPS = DIM / 16, LANES = DIM / 4, COL_BITS = $clog2(DIM);
    localparam logic [10:0] SCALE_START = 1024;
    typedef enum logic [2:0] {IDLE, INITIAL_SCALE, LATCH_SCALE, INIT_PE,
                             READ_DATA, READ_SCALE, FLUSH} reader_state;
    reader_state state;
    logic active_slot, sparse;
    logic [7:0] blocks;
    logic [6:0] block_index;
    logic [2:0] step;
    logic signed [9:0] base;
    logic mem_valid, pe_valid, data_pair, scale_pending;
    logic [3:0] end_of_block, final_block, first_block;
    logic [8*DIM-1:0] next_a_scale, next_b_scale, a_scale, b_scale;
    logic [3:0] bank_read, selected_stripe;
    logic [10:0] read_addr [4];
    logic [127:0] data [STRIPS][4];
    wire [9:0] data_address = sparse ? {1'b0,block_index,2'b0} + 10'(step) :
                                        {block_index,3'b0} + 10'(step);
    wire last_read = state == READ_DATA && step == (sparse ? 3'd3 : 3'd7);
    wire last_block = {1'b0,block_index} + 8'd1 == blocks;
    wire take_snapshot = end_of_block[3];
    wire clear_pe = rst || state == INIT_PE || take_snapshot;
    wire read_scales = state == INITIAL_SCALE || state == READ_SCALE;

    // Separate result slots reserve capacity before launch and are retired in order.
    logic result_head, result_tail, result_slot, frame_in_flight;
    logic [1:0] reserved, result_ready;
    logic staged_slot;
    logic [LANES-1:0] staged_valid;
    logic [1:0] staged_bank [LANES];
    logic [10:0] staged_addr [LANES];
    logic [127:0] staged_data [LANES];
    assign free_slot = state == IDLE ? 2'b11 : (active_slot ? 2'b01 : 2'b10);
    wire load_for_command = (|load_valid) && load_slot == cmd_slot;
    wire write_for_command = (|staged_valid) && staged_slot == cmd_slot;
    assign cmd_ready = !rst && state == IDLE && !frame_in_flight && !reserved[result_tail] &&
                       !load_for_command && !write_for_command;
    assign cmd_error = cmd_ready && cmd_valid && (cmd_k == 0 || cmd_k > 2048 ||
                       cmd_k[3:0] != 0 || cmd_block32 || (cmd_mode != 1 && cmd_mode != 2));
    wire start = cmd_valid && cmd_ready && !cmd_error;
    assign mac_issue = pe_valid;

    // The multicast ingress pipeline terminates inside the physical tile.
    // Its slot tag remains live until the SRAM write is visible to a command.
    always_ff @(posedge clk) begin
        staged_valid <= !rst && free_slot[load_slot] ? load_valid : '0;
        if (|load_valid) staged_slot <= load_slot;
        for (int lane=0; lane<LANES; lane++)
            if (load_valid[lane]) begin
                staged_bank[lane] <= load_bank[lane];
                staged_addr[lane] <= load_addr[lane];
                staged_data[lane] <= load_data[lane];
            end
    end

    // Keep each logical bank striped over two SRAMs. There are separate physical
    // SRAMs for the two command slots, so reads and uploads never share a port.
    function automatic logic [9:0] packed_address(input logic [10:0] addr);
        return addr >= SCALE_START ? {3'b100,addr[6:0]} : addr[9:0];
    endfunction

    always_comb begin
        bank_read = 0;
        for (int b=0; b<4; b++) read_addr[b] = 0;
        if (read_scales) begin
            bank_read = 4'b1001;
            read_addr[0] = SCALE_START + 11'(block_index);
            read_addr[3] = read_addr[0];
        end else if (state == READ_DATA) begin
            bank_read = sparse ? 4'b1111 : (4'b0100 | (4'b0001 << data_address[0]));
            read_addr[0] = sparse ? 11'(data_address) : 11'(data_address[9:1]);
            read_addr[1] = read_addr[0];
            read_addr[2] = 11'(data_address);
            read_addr[3] = 11'(data_address[9:1]);
        end
    end

    for (genvar strip=0; strip<STRIPS; strip++) begin : operand_strips
        for (genvar b=0; b<4; b++) begin : banks
            logic [127:0] word_out [2][2];
            localparam int FIRST = 4*strip + (b < 2 ? 0 : 2);
            localparam int SECOND = FIRST + 1;
            wire [9:0] read_word = packed_address(read_addr[b]);
            assign data[strip][b] = word_out[active_slot][selected_stripe[b]];
            for (genvar p=0; p<2; p++) begin : stripes
                wire first = staged_valid[FIRST] && staged_bank[FIRST] == 2'(b) && staged_addr[FIRST][0] == 1'(p);
                wire second = staged_valid[SECOND] && staged_bank[SECOND] == 2'(b) && staged_addr[SECOND][0] == 1'(p);
                // Both slots share the write-data decoder. Only the destination
                // slot gets a write enable, and the inactive lanes are isolated.
                wire [127:0] payload = second ? staged_data[SECOND] : first ? staged_data[FIRST] : 128'd0;
                wire [10:0] write_addr = second ? staged_addr[SECOND] : staged_addr[FIRST];
                wire [9:0] write_word = packed_address(write_addr);
                for (genvar s=0; s<2; s++) begin : slots
                    wire read_en = bank_read[b] && active_slot == 1'(s) && read_word[0] == 1'(p);
                    wire write_en = (first || second) && staged_slot == 1'(s) && free_slot[s];
                    wire [8:0] address = write_en ? write_word[9:1] : read_word[9:1];
                    tcu42_operand_bank ram(.clk(clk), .en(read_en || write_en), .wr(write_en),
                        .addr(address), .din(payload), .data_out(word_out[s][p]));
                end
            end
        end
    end

    wire signed [11:0] partial [DIM][DIM];
    logic [7:0] weights_q [DIM];
    logic [3:0] selectors_q [DIM];
    for (genvar c=0; c<DIM; c++) begin : input_columns
        always_ff @(posedge clk)
            if (mem_valid) begin
                weights_q[c] <= data[c/16][2][8*(c%16)+:8];
                selectors_q[c] <= sparse ? (data_pair ? data[c/16][3][64+4*(c%16)+:4] : data[c/16][3][4*(c%16)+:4]) : 4'b0100;
            end
    end
    for (genvar r=0; r<DIM; r++) begin : rows
        logic [15:0] activation_q;
        logic commit;
        wire [7:0] dense_pair = data_pair ? data[r/16][1][8*(r%16)+:8] : data[r/16][0][8*(r%16)+:8];
        wire issue = pe_valid && |activation_q;
        wire gated;
        always_ff @(posedge clk) begin
            if (mem_valid)
                activation_q <= sparse ? {data[r/16][1][8*(r%16)+:8], data[r/16][0][8*(r%16)+:8]} : {8'b0,dense_pair};
            commit <= !rst && issue;
        end
        assign row_enable[r] = clear_pe || issue || commit;
        tcu4_clock_gate gate(.clk(clk), .en(row_enable[r]), .gated(gated));
        for (genvar c=0; c<DIM; c++) begin : columns
            tcu4_pe pe(.gated(gated), .clear(clear_pe), .issue(issue), .commit(commit),
                       .activation(activation_q), .weight(weights_q[c]),
                       .select_pair(selectors_q[c]), .partial(partial[r][c]));
        end
    end

    function automatic logic signed [31:0] saturate_sum(input logic signed [32:0] x);
        if (x[32] == x[31]) return x[31:0];
        return x[32] ? 32'sh80000000 : 32'sh7fffffff;
    endfunction

    function automatic logic signed [31:0] finish_alignment(
        input logic signed [42:0] left_shift, input logic signed [12:0] right_shift,
        input logic right, left_overflow, right_zero, negative, nonzero, sticky
    );
        logic signed [11:0] quotient;
        quotient = right_shift[12:1];
        if (!nonzero || right_zero) return 0;
        if (right) return 32'(quotient) + 32'(right_shift[0] && (sticky || quotient[0]));
        if (left_overflow || left_shift[42:31] != {12{left_shift[31]}})
            return negative ? 32'sh80000000 : 32'sh7fffffff;
        return left_shift[31:0];
    endfunction

    // Snapshot the completed PE block at its clear edge. Four groups of interleaved
    // column folds execute alongside the following block's MACs.
    logic folding, snapshot_first, snapshot_last;
    logic [1:0] group;
    logic [2:0] fold_pipe, is_final;
    logic [1:0] fold_group [3];
    logic [8*DIM-1:0] snapshot_b_scale;
    wire frame_complete = fold_pipe[2] && is_final[2] && fold_group[2] == 3;
`ifdef TCU4_SRAM_DRAIN
    wire [32*DIM-1:0] accumulator_column [DIM];
    logic store_result, store_slot, read_pending, cached_valid;
    logic [COL_BITS-1:0] write_column;
    wire frame_stored = store_result && write_column == COL_BITS'(DIM-1);
    // Initial scale loading and the first PE block keep new folds out of
    // the accumulator until after the final eleven old columns are stored.
    wire frame_released = DIM == 32 ? store_result && write_column == COL_BITS'(DIM-12) : frame_stored;
    wire stored_slot = DIM == 32 ? store_slot : result_slot;
    wire retire_column = out_valid && out_ready;
    wire read_column = !rst && !store_result && result_ready[result_head] &&
                      (!(read_pending || cached_valid) || (retire_column && out_col != COL_BITS'(DIM-1)));
    wire [COL_BITS-1:0] read_index = out_col + COL_BITS'(retire_column);
    wire [5:0] result_address = store_result ? 6'({stored_slot,write_column}) :
                                                       6'({result_head,read_index});
    wire [32*DIM-1:0] write_data = accumulator_column[write_column];
    wire [32*DIM-1:0] read_data;
    logic [32*DIM-1:0] cached_column;

    assign out_valid = result_ready[result_head] && (read_pending || cached_valid);
    assign out_data = cached_valid ? cached_column : read_data;
    always_ff @(posedge clk) begin
        if (rst) begin
            store_result <= 0;
            write_column <= 0;
            read_pending <= 0;
            cached_valid <= 0;
        end else begin
            if (frame_complete) begin
                store_result <= 1;
                store_slot <= result_slot;
                write_column <= 0;
            end else if (store_result) begin
                write_column <= write_column + 1'b1;
                if (frame_stored) store_result <= 0;
            end
            read_pending <= read_column;
            if (retire_column) cached_valid <= 0;
            // Hold a read result through backpressure or subsequent SRAM writes.
            if (read_pending && !out_ready) begin
                cached_column <= read_data;
                cached_valid <= 1;
            end
        end
    end
`ifdef VERILATOR
    always_ff @(posedge clk)
        if (!rst && DIM == 32 && store_result && take_snapshot)
            $fatal(1, "new output fold started before the old columns drained");
`endif
    for (genvar bank=0; bank<DIM/8; bank++) begin : result_sram
`ifdef TCU4_ASAP7
        fakeram7_64x256 ram(.clk(clk), .ce_in(!rst && (store_result || read_column)),
            .we_in(store_result), .addr_in(result_address), .wd_in(write_data[256*bank+:256]),
            .rd_out(read_data[256*bank+:256]));
`else
        logic [255:0] storage [64];
        logic [255:0] cached;
        always_ff @(posedge clk)
            if (!rst && store_result) storage[result_address] <= write_data[256*bank+:256];
            else if (read_column) cached <= storage[result_address];
        assign read_data[256*bank+:256] = cached;
`endif
    end
`else
    wire frame_stored = frame_complete;
    wire frame_released = frame_stored;
    wire stored_slot = result_slot;
    assign out_valid = result_ready[result_head];
`endif
    for (genvar r=0; r<DIM; r++) begin : epilogue_rows
        logic signed [10:0] a_relative;
`ifndef TCU4_SRAM_DRAIN
        wire [31:0] output_lane [LANES];
`endif
        always_ff @(posedge clk)
            if (take_snapshot)
                a_relative <= $signed({3'b0,a_scale[8*r+:8]}) - 11'sd254 - 11'(base);
        for (genvar c=0; c<LANES; c++) begin : lanes
            logic signed [11:0] dot_block [4];
`ifdef TCU4_SRAM_DRAIN
            logic signed [31:0] total [4];
`else
            logic signed [31:0] total [2][4];
`endif
            logic signed [11:0] dot_q;
            logic signed [10:0] delta_q;
            logic signed [42:0] left_q;
            logic signed [12:0] right_q;
            logic right, left_overflow, right_zero, negative, nonzero, sticky;
            logic signed [31:0] prev0, prev1, prev2, aligned_q;
            wire [4:0] right_amount = 5'(-delta_q);
            wire [11:0] sticky_mask = (12'd1 << (right_amount - 5'd1)) - 1'b1;
            wire [COL_BITS-1:0] col_index = {group,$clog2(LANES)'(c)};
            wire [7:0] scale = snapshot_b_scale[8*col_index+:8];
            wire signed [31:0] sum = saturate_sum(33'(prev2) + 33'(aligned_q));
            for (genvar i=0; i<4; i++) begin : entries
                always_ff @(posedge clk)
                    if (take_snapshot) dot_block[i] <= partial[r][LANES*i+c];
`ifdef TCU4_SRAM_DRAIN
                assign accumulator_column[LANES*i+c][32*r+:32] = total[i];
`endif
            end
`ifndef TCU4_SRAM_DRAIN
            assign output_lane[c] = total[result_head][out_col[COL_BITS-1-:2]];
`endif
            always_ff @(posedge clk) begin
                if (folding) begin
                    dot_q <= dot_block[group];
                    delta_q <= a_relative + $signed({3'b0,scale});
`ifdef TCU4_SRAM_DRAIN
                    prev0 <= snapshot_first ? 32'sd0 : total[group];
`else
                    prev0 <= snapshot_first ? 32'sd0 : total[result_slot][group];
`endif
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
                    prev1 <= prev0;
                end
                if (fold_pipe[1]) begin
                    aligned_q <= finish_alignment(left_q, right_q, right, left_overflow,
                                                  right_zero, negative, nonzero, sticky);
                    prev2 <= prev1;
                end
`ifdef TCU4_SRAM_DRAIN
                if (fold_pipe[2]) total[fold_group[2]] <= sum;
`else
                if (fold_pipe[2]) total[result_slot][fold_group[2]] <= sum;
`endif
            end
        end
`ifndef TCU4_SRAM_DRAIN
        assign out_data[32*r+:32] = output_lane[out_col[$clog2(LANES)-1:0]];
`endif
    end

    always_comb begin
        if (pe_valid) cycle_phase = 0;
        else if (state == FLUSH || (state == IDLE && (frame_in_flight || reserved[result_tail]))) cycle_phase = 2;
        else if (state == IDLE) cycle_phase = 1;
        else cycle_phase = 3;
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            state <= IDLE;
            mem_valid <= 0;
            pe_valid <= 0;
            scale_pending <= 0;
            end_of_block <= 0;
            final_block <= 0;
            first_block <= 0;
            folding <= 0;
            fold_pipe <= 0;
            is_final <= 0;
            frame_in_flight <= 0;
            reserved <= 0;
            result_ready <= 0;
            result_head <= 0;
            result_tail <= 0;
            out_col <= 0;
        end else begin
            mem_valid <= state == READ_DATA;
            pe_valid <= mem_valid;
            for (int b=0; b<4; b++)
                if (bank_read[b]) selected_stripe[b] <= read_addr[b][0];
            if (state == READ_DATA) data_pair <= data_address[0];
            scale_pending <= read_scales;
            if (scale_pending) begin
                for (int strip=0; strip<STRIPS; strip++) begin
                    next_a_scale[128*strip+:128] <= data[strip][0];
                    next_b_scale[128*strip+:128] <= data[strip][3];
                end
            end
            end_of_block <= {end_of_block[2:0], last_read};
            final_block <= {final_block[2:0], last_block};
            first_block <= {first_block[2:0], block_index == 0};
            if (take_snapshot) begin
                snapshot_b_scale <= b_scale;
                snapshot_first <= first_block[3];
                snapshot_last <= final_block[3];
                folding <= 1;
                group <= 0;
            end else if (folding) begin
                group <= group + 1'b1;
                if (group == 3) folding <= 0;
            end
            if (take_snapshot || state == INIT_PE) begin
                a_scale <= next_a_scale;
                b_scale <= next_b_scale;
            end
            fold_pipe <= {fold_pipe[1:0], folding};
            is_final <= {is_final[1:0], snapshot_last};
            fold_group[0] <= group;
            fold_group[1] <= fold_group[0];
            fold_group[2] <= fold_group[1];
            if (frame_stored) begin
                result_ready[stored_slot] <= 1;
            end
            if (frame_released) frame_in_flight <= 0;
            if (out_ready && out_valid) begin
                out_col <= out_col + 1'b1;
                if (out_col == COL_BITS'(DIM-1)) begin
                    reserved[result_head] <= 0;
                    result_ready[result_head] <= 0;
                    result_head <= !result_head;
                end
            end
            case (state)
                IDLE: if (start) begin
                    active_slot <= cmd_slot;
                    sparse <= cmd_mode == 2;
                    blocks <= cmd_k[11:4];
                    base <= cmd_base;
                    block_index <= 0;
                    step <= 0;
                    result_slot <= result_tail;
                    reserved[result_tail] <= 1;
                    result_tail <= !result_tail;
                    frame_in_flight <= 1;
                    state <= INITIAL_SCALE;
                end
                INITIAL_SCALE: state <= LATCH_SCALE;
                LATCH_SCALE: state <= INIT_PE;
                INIT_PE, READ_SCALE: state <= READ_DATA;
                READ_DATA: if (last_read) begin
                    if (last_block) state <= FLUSH;
                    else begin
                        block_index <= block_index + 1'b1;
                        step <= 0;
                        state <= READ_SCALE;
                    end
                end else step <= step + 1'b1;
                FLUSH: if (take_snapshot) state <= IDLE;
                default: state <= IDLE;
            endcase
        end
    end
endmodule
