// Serial input wrapper for place-and-route on the iCEBreaker SG48 package.
module ai_harness (
    input wire clk,
    input wire rst,
    input wire bit_in,
    output reg bit_out
);
    reg [89:0] serial_in;
    wire load_ready, start_ready, step_ready, result_valid;
    wire [255:0] result;
    ai_gemv engine (
        .clk(clk), .rst(rst),
        .load_valid(serial_in[0]), .load_ready(load_ready),
        .load_index(serial_in[6:1]), .load_value(serial_in[14:7]),
        .start_valid(serial_in[15]), .start_ready(start_ready),
        .step_valid(serial_in[16]), .step_ready(step_ready),
        .step_index(serial_in[22:17]), .step_weights(serial_in[86:23]),
        .step_use(serial_in[87]), .step_last(serial_in[88]),
        .result_valid(result_valid), .result_ready(serial_in[89]), .result(result)
    );
    always @(posedge clk) begin
        serial_in <= {serial_in[88:0], bit_in};
        bit_out <= ^{load_ready, start_ready, step_ready, result_valid, result};
    end
endmodule
