// One registered point-to-point hop from the edge tile to its neighbour.
// The source tile consumes the packet on the same handshake as this link.
module tcu_hop (
    input logic clk, rst, valid, ready,
    input logic [13:0] index,
    input logic [127:0] data,
    output logic next_valid,
    output logic [13:0] next_index,
    output logic [127:0] next_data
);
    always_ff @(posedge clk) begin
        if (rst)
            next_valid <= 1'b0;
        else begin
            next_valid <= valid && ready;
            if (valid && ready) begin
                next_index <= index;
                next_data <= data;
            end
        end
    end
endmodule

module tcu_word_bank #(
    parameter int ADDR_BITS = 10
) (
    input logic clk, enable, write,
    input logic [ADDR_BITS-1:0] address,
    input logic [127:0] data_in,
    output logic [127:0] data_out
);
`ifdef TCU_ASAP7_SRAM
    fakeram_2048x128 macro_bank(
        .clk(clk), .ce_in(enable), .we_in(write), .addr_in(11'(address)),
        .wd_in(data_in), .rd_out(data_out)
    );
`else
    logic [127:0] words [1 << ADDR_BITS];
    always_ff @(posedge clk)
        if (enable) begin
            if (write)
                words[address] <= data_in;
            else
                data_out <= words[address];
        end
`endif
endmodule

module tcu_v3_tile #(
    parameter int MAX_K = 4096
) (
    input logic clk, rst, load_slot, load_sparse,
    input logic a_valid, b_valid,
    input logic [13:0] a_index, b_index,
    input logic [127:0] a_data, b_data,
    input logic run_slot, run_sparse, issue,
    input logic [11:0] step,
    input logic [3:0] column,
    input logic [1:0] activation,
    input logic [4:0] shift,
    output logic [127:0] result
);
    localparam int GroupBits = $clog2(MAX_K/4);
    logic [127:0] a_read [2][4], b_read [2][4];
    logic [127:0] bias_bank [2][4];
    wire [13:0] weight_index = b_index - 14'd4;
    wire [13:0] sparse_group = weight_index / 14'd3;
    wire [13:0] sparse_plane = weight_index % 14'd3;
    wire [GroupBits-1:0] group_id = run_sparse ? step[GroupBits:1] : step[GroupBits+1:2];
    logic [511:0] activation_words;
    logic [127:0] weights;
    logic [31:0] selectors;
    logic step_valid, step_first;
    logic [1:0] step_lane;
    logic [511:0] sums;

    // A slot either loads or computes. Splitting each plane gives each
    // physically inferred memory one address and one active operation.
    for (genvar s = 0; s < 2; s++) begin : slots
        wire read_slot = issue && run_slot == 1'(s);
        for (genvar p = 0; p < 4; p++) begin : planes
            wire a_write = a_valid && load_slot == 1'(s) && a_index[1:0] == 2'(p);
            wire b_write = b_valid && load_slot == 1'(s) && b_index >= 4 &&
                           (load_sparse ? sparse_plane[1:0] : weight_index[1:0]) == 2'(p);
            wire [GroupBits-1:0] b_write_addr = load_sparse ? sparse_group[GroupBits-1:0] :
                                                                      weight_index[GroupBits+1:2];
            tcu_word_bank #(.ADDR_BITS(GroupBits)) a_mem (
                .clk(clk), .enable(read_slot || a_write), .write(a_write),
                .address(a_write ? a_index[GroupBits+1:2] : group_id),
                .data_in(a_data), .data_out(a_read[s][p])
            );
            tcu_word_bank #(.ADDR_BITS(GroupBits)) b_mem (
                .clk(clk), .enable(read_slot || b_write), .write(b_write),
                .address(b_write ? b_write_addr : group_id),
                .data_in(b_data), .data_out(b_read[s][p])
            );
        end
    end

    always_ff @(posedge clk) begin
        if (b_valid && b_index < 4)
            bias_bank[load_slot][b_index[1:0]] <= b_data;
        step_valid <= issue && !rst;
        if (issue) begin
            step_first <= step == 0;
            step_lane <= step[1:0];
        end
    end

    always_comb begin
        for (int plane = 0; plane < 4; plane++)
            activation_words[128*plane +: 128] = a_read[run_slot][plane];
        weights = b_read[run_slot][run_sparse ? {1'b0, step_lane[0]} : step_lane];
        for (int lane = 0; lane < 16; lane++)
            selectors[lane*2 +: 2] = run_sparse ?
                b_read[run_slot][2][lane*4+int'(step_lane[0])*2 +: 2] : step_lane;
    end

    vexim_tcu_v3_mac mac (
        .clk(clk), .rst(rst), .step_valid(step_valid), .step_first(step_first),
        .a0(activation_words[0+:64]), .a1(activation_words[64+:64]),
        .a2(activation_words[128+:64]), .a3(activation_words[192+:64]),
        .a4(activation_words[256+:64]), .a5(activation_words[320+:64]),
        .a6(activation_words[384+:64]), .a7(activation_words[448+:64]),
        .w0(weights[0+:64]), .w1(weights[64+:64]), .selectors(selectors), .output_column(column),
        .sum0(sums[0+:64]), .sum1(sums[64+:64]), .sum2(sums[128+:64]), .sum3(sums[192+:64]),
        .sum4(sums[256+:64]), .sum5(sums[320+:64]), .sum6(sums[384+:64]), .sum7(sums[448+:64])
    );

    function automatic logic [7:0] gelu_q4(input logic [7:0] value);
        case (value)
            `include "gelu_q4.svh"
            default: gelu_q4 = 0;
        endcase
    endfunction

    always_comb begin
        for (int row = 0; row < 16; row++) begin
            logic signed [32:0] biased, shifted;
            logic [32:0] half, remainder;
            logic [7:0] clipped;
            biased = 33'($signed(sums[32*row +: 32])) +
                     33'($signed(bias_bank[run_slot][column[3:2]][int'(column[1:0])*32 +: 32]));
            shifted = biased >>> shift;
            half = 33'd1 << (shift - 1'b1);
            remainder = $unsigned(biased) & ((33'd1 << shift) - 1'b1);
            if (shift != 0 && (remainder > half || (remainder == half && shifted[0])))
                shifted = shifted + 1'b1;
            clipped = shifted > 127 ? 8'h7f : shifted < -128 ? 8'h80 : shifted[7:0];
            case (activation)
                2'd1: result[8*row +: 8] = clipped[7] ? 8'h00 : clipped;
                2'd2: result[8*row +: 8] = gelu_q4(clipped);
                default: result[8*row +: 8] = clipped;
            endcase
        end
    end
endmodule

module vexim_tcu_v3 #(
    parameter int MAX_K = 4096
) (
    input logic clk, rst,
    input logic cmd_valid,
    output logic cmd_ready, cmd_error,
    input logic [12:0] cmd_k,
    input logic cmd_sparse,
    input logic [1:0] cmd_activation,
    input logic [4:0] cmd_shift,
    input logic [31:0] cmd_a [2], cmd_b [2], cmd_c [4],
    output logic [3:0] rd_valid,
    input logic [3:0] rd_ready,
    output logic [31:0] rd_addr [4],
    input logic [3:0] rsp_valid,
    output logic [3:0] rsp_ready,
    input logic [127:0] rsp_data [4],
    output logic [3:0] wr_valid,
    input logic [3:0] wr_ready,
    output logic [31:0] wr_addr [4],
    output logic [127:0] wr_data [4],
    output logic [3:0] noc_delivered,
    output logic done, mac_issue, prefetch_issue
);
    typedef enum logic [1:0] {IDLE, COMPUTE, FLUSH, WRITE} state_t;
    state_t state;
    logic [1:0] occupied, loaded;
    logic fill_slot, run_slot, loading;
    logic [12:0] depth [2];
    logic [1:0] activation [2];
    logic [4:0] shift [2];
    logic sparse [2];
    logic [31:0] base_addr [4], output_addr [2][4];
    logic [13:0] requested [4], received [4], length [4];
    logic [3:0] link_valid, received_word, all_received, written;
    logic [13:0] link_index [4];
    logic [127:0] link_data [4];
    logic [11:0] step;
    logic [12:0] steps;
    logic [3:0] column;
    logic [1:0] flush_count;
    wire fill_done = loading && (&all_received) && !(|link_valid);
    wire valid_cmd = cmd_k >= 4 && cmd_k <= 13'(MAX_K) &&
                     cmd_k[1:0] == 0 && cmd_activation != 3;
    wire writes_done = &(written | (wr_ready & wr_valid));

    assign cmd_ready = !loading && !occupied[fill_slot];
    assign cmd_error = cmd_ready && cmd_valid && !valid_cmd;
    assign mac_issue = state == COMPUTE;
    assign prefetch_issue = mac_issue && (|received_word);
    assign noc_delivered = link_valid;
    assign steps = sparse[run_slot] ? (depth[run_slot] >> 1) : depth[run_slot];

    for (genvar i = 0; i < 4; i++) begin : streams
        assign rd_valid[i] = loading && requested[i] < length[i];
        assign rd_addr[i] = base_addr[i] + 32'(requested[i]);
        assign rsp_ready[i] = loading && received[i] < requested[i];
        assign received_word[i] = rsp_valid[i] && rsp_ready[i];
        assign all_received[i] = received[i] == length[i];
        assign wr_valid[i] = state == WRITE && !written[i];
        assign wr_addr[i] = output_addr[run_slot][i] + 32'(column);
        tcu_hop hop(.clk(clk), .rst(rst), .valid(rsp_valid[i]), .ready(rsp_ready[i]),
                    .index(received[i]), .data(rsp_data[i]), .next_valid(link_valid[i]),
                    .next_index(link_index[i]), .next_data(link_data[i]));
        localparam int Row = i / 2;
        localparam int Col = i % 2;
        localparam int B = 2 + Col;
        tcu_v3_tile #(.MAX_K(MAX_K)) tile (
            .clk(clk), .rst(rst), .load_slot(fill_slot), .load_sparse(sparse[fill_slot]),
            .a_valid(Col == 0 ? received_word[Row] : link_valid[Row]),
            .a_index(Col == 0 ? received[Row] : link_index[Row]),
            .a_data(Col == 0 ? rsp_data[Row] : link_data[Row]),
            .b_valid(Row == 0 ? received_word[B] : link_valid[B]),
            .b_index(Row == 0 ? received[B] : link_index[B]),
            .b_data(Row == 0 ? rsp_data[B] : link_data[B]),
            .run_slot(run_slot), .run_sparse(sparse[run_slot]), .issue(mac_issue),
            .step(step), .column(column), .activation(activation[run_slot]),
            .shift(shift[run_slot]), .result(wr_data[i])
        );
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            occupied <= 0;
            loaded <= 0;
            fill_slot <= 0;
            run_slot <= 0;
            loading <= 0;
            state <= IDLE;
            step <= 0;
            column <= 0;
            written <= 0;
            done <= 0;
            flush_count <= 0;
        end else begin
            done <= 1'b0;
            if (cmd_valid && cmd_ready && valid_cmd) begin
                occupied[fill_slot] <= 1'b1;
                depth[fill_slot] <= cmd_k;
                activation[fill_slot] <= cmd_activation;
                sparse[fill_slot] <= cmd_sparse;
                shift[fill_slot] <= cmd_shift;
                loading <= 1'b1;
                for (int i = 0; i < 4; i++) begin
                    base_addr[i] <= i < 2 ? cmd_a[i%2] : cmd_b[i%2];
                    length[i] <= i < 2 ? 14'(cmd_k) :
                        14'd4 + (cmd_sparse ? (14'(cmd_k) >> 2) * 14'd3 : 14'(cmd_k));
                    requested[i] <= 0;
                    received[i] <= 0;
                    output_addr[fill_slot][i] <= cmd_c[i];
                end
            end
            if (loading) begin
                for (int i = 0; i < 4; i++) begin
                    if (rd_valid[i] && rd_ready[i])
                        requested[i] <= requested[i] + 1'b1;
                    if (received_word[i])
                        received[i] <= received[i] + 1'b1;
                end
                if (fill_done) begin
                    loaded[fill_slot] <= 1'b1;
                    fill_slot <= !fill_slot;
                    loading <= 1'b0;
                end
            end
            case (state)
                IDLE: if (loaded[run_slot]) begin
                    step <= 0;
                    state <= COMPUTE;
                end
                COMPUTE: if (13'(step) + 13'd1 == steps) begin
                    flush_count <= 0;
                    state <= FLUSH;
                end else
                    step <= step + 1'b1;
                FLUSH: if (flush_count == 2) begin
                    column <= 0;
                    written <= 0;
                    state <= WRITE;
                end else
                    flush_count <= flush_count + 1'b1;
                WRITE: if (writes_done) begin
                    written <= 0;
                    if (column == 15) begin
                        loaded[run_slot] <= 1'b0;
                        occupied[run_slot] <= 1'b0;
                        run_slot <= !run_slot;
                        state <= IDLE;
                        done <= 1'b1;
                    end else
                        column <= column + 1'b1;
                end else
                    written <= written | (wr_valid & wr_ready);
                default: state <= IDLE;
            endcase
        end
    end
endmodule
