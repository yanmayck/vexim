// Four-pin timing wrapper. Data-path timing excludes external serial transfer.
module gemm_harness #(
    parameter integer ROW_LANES = 4
)(
    input wire clk, rst, bit_in,
    output reg bit_out
);
    reg [93:0] stimulus;
    wire load_ready, start_ready, out_valid, out_last;
    wire [1:0] out_row;
    wire [2:0] out_col;
    wire [31:0] out_data;
    ai_tiled_gemm #(.ROW_LANES(ROW_LANES)) gemm (
        .clk(clk), .rst(rst), .load_valid(stimulus[0]), .load_ready(load_ready),
        .load_is_b(stimulus[1]), .load_index(stimulus[7:2]),
        .load_feature(stimulus[13:8]), .load_data(stimulus[77:14]),
        .start_valid(stimulus[78]), .start_ready(start_ready),
        .start_rows(stimulus[81:79]), .start_cols(stimulus[85:82]),
        .start_terms(stimulus[92:86]), .out_ready(stimulus[93]),
        .out_valid(out_valid), .out_row(out_row), .out_col(out_col),
        .out_data(out_data), .out_last(out_last)
    );
    always @(posedge clk) begin
        stimulus <= {stimulus[92:0], bit_in};
        bit_out <= ^{load_ready, start_ready, out_valid, out_last, out_row, out_col, out_data};
    end
endmodule
