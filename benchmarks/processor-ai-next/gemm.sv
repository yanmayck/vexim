// Output-stationary INT8 tile. A word is four rows at one feature;
// a B word is eight columns at one feature plus the corresponding A address.
module ai_tiled_gemm #(
    parameter integer ROW_LANES = 4
)(
    input wire clk, rst,
    input wire load_valid,
    output wire load_ready,
    input wire load_is_b,
    input wire [5:0] load_index,
    input wire [5:0] load_feature,
    input wire [63:0] load_data,
    input wire start_valid,
    output wire start_ready,
    input wire [2:0] start_rows,
    input wire [3:0] start_cols,
    input wire [6:0] start_terms,
    output wire out_valid,
    input wire out_ready,
    output wire [1:0] out_row,
    output wire [2:0] out_col,
    output wire [31:0] out_data,
    output wire out_last
);
    localparam [1:0] IDLE = 0, CLEAR = 1, RUN = 2, DRAIN = 3;
    localparam [2:0] ROW_STRIDE = 3'(ROW_LANES);
    if (ROW_LANES != 1 && ROW_LANES != 2 && ROW_LANES != 4) begin : gen_invalid_lanes
        initial $fatal(1, "ROW_LANES must be 1, 2, or 4");
    end

    reg [31:0] activations [0:63];
    reg [69:0] weights [0:63];

    reg [1:0] state;
    reg [2:0] rows, row_base;
    reg [3:0] cols;
    reg [6:0] terms, issued;
    reg [1:0] drain_row;
    reg [2:0] drain_col;

    reg [69:0] b_word;
    reg [31:0] a_word;
    reg [63:0] lane_weights;
    reg b_valid, ab_valid, prod_valid;
    reg b_last, ab_last, prod_last;

    wire pending = state == RUN && issued < terms;
    wire [2:0] row_index = row_base + {1'b0, drain_row};
    wire last_col = {1'b0, drain_col} + 4'd1 == cols;
    wire last_row = row_index + 3'd1 == rows;
    wire last_local_row = {1'b0, drain_row} + 3'd1 == ROW_STRIDE;

    assign load_ready = !rst && state == IDLE;
    assign start_ready = load_ready && !load_valid
                         && start_rows > 0 && start_rows <= 4
                         && start_cols > 0 && start_cols <= 8 && start_terms <= 64;
    assign out_valid = !rst && state == DRAIN;
    assign out_row = row_index[1:0];
    assign out_col = drain_col;
    assign out_last = out_valid && last_row && last_col;
    wire start = start_ready && start_valid;
    wire advance = out_valid && out_ready;
    wire lane_reset = rst || state == CLEAR;
    wire write_a = load_valid && load_ready && !load_is_b;
    wire write_b = load_valid && load_ready && load_is_b;

    // Separate synchronous memories allow two on-chip reads per issue stream.
    always @(posedge clk) begin
        if (write_a) activations[load_index] <= load_data[31:0];
        if (write_b) weights[load_index] <= {load_feature, load_data};
        if (pending) b_word <= weights[issued[5:0]];
        if (b_valid) begin
            a_word <= activations[b_word[69:64]];
            lane_weights <= b_word[63:0];
        end
    end

    wire [ROW_LANES*8*32-1:0] sums;
    for (genvar row = 0; row < ROW_LANES; row++) begin : gen_row
        wire [7:0] activation;
        if (ROW_LANES == 4) begin : gen_all_rows
            assign activation = a_word[row*8 +: 8];
        end else begin : gen_subset
            wire [1:0] index = row_base[1:0] + 2'(row);
            assign activation = a_word[index*8 +: 8];
        end
        for (genvar col = 0; col < 8; col++) begin : gen_col
            // Disable state updates in inactive edge-tile lanes.
            wire active = row_base + 3'(row) < rows && 4'(col) < cols;
            ai_int8_lane lane (
                .clk(clk), .rst(lane_reset),
                .mul_enable(ab_valid && active), .acc_enable(prod_valid && active),
                .activation(activation), .weight(lane_weights[col*8 +: 8]),
                .total(sums[(row*8+col)*32 +: 32])
            );
        end
    end
    if (ROW_LANES == 1) begin : gen_drain_single
        assign out_data = sums[drain_col*32 +: 32];
    end else if (ROW_LANES == 2) begin : gen_drain_pair
        assign out_data = sums[{drain_row[0], drain_col}*32 +: 32];
    end else begin : gen_drain_quad
        assign out_data = sums[{drain_row, drain_col}*32 +: 32];
    end

    always @(posedge clk) begin
        if (rst) begin
            state <= IDLE;
            b_valid <= 0;
            ab_valid <= 0;
            prod_valid <= 0;
        end else begin
            b_valid <= pending;
            ab_valid <= b_valid;
            prod_valid <= ab_valid;
            if (pending) begin
                issued <= issued + 7'd1;
                b_last <= issued + 7'd1 == terms;
            end
            if (b_valid) ab_last <= b_last;
            if (ab_valid) prod_last <= ab_last;
            case (state)
                IDLE: if (start) begin
                    rows <= start_rows;
                    cols <= start_cols;
                    terms <= start_terms;
                    row_base <= 0;
                    state <= CLEAR;
                end
                CLEAR: begin
                    issued <= 0;
                    drain_row <= 0;
                    drain_col <= 0;
                    state <= terms == 0 ? DRAIN : RUN;
                end
                RUN: if (prod_valid && prod_last) state <= DRAIN;
                DRAIN: if (advance) begin
                    if (last_row && last_col) begin
                        state <= IDLE;
                    end else if (last_col && last_local_row) begin
                        row_base <= row_base + ROW_STRIDE;
                        state <= CLEAR;
                    end else if (last_col) begin
                        drain_col <= 0;
                        drain_row <= drain_row + 2'd1;
                    end else begin
                        drain_col <= drain_col + 3'd1;
                    end
                end
                default: state <= IDLE;
            endcase
        end
    end
endmodule
