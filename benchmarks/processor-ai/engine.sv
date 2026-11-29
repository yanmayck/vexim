// Eight output channels share one activation read. The host streams a dense
// list of all weights or an indexed list omitting all-zero channel groups.
// A tile contains at most 64 used tokens. The activation RAM survives reset.
module ai_gemv (
    input wire clk,
    input wire rst,

    input wire load_valid,
    output wire load_ready,
    input wire [5:0] load_index,
    input wire [7:0] load_value,

    input wire start_valid,
    output wire start_ready,

    input wire step_valid,
    output wire step_ready,
    input wire [5:0] step_index,
    input wire [63:0] step_weights,
    input wire step_use,
    input wire step_last,

    output reg result_valid,
    input wire result_ready,
    output wire [255:0] result
);
    reg [7:0] activations [0:63];
    reg [7:0] p0_activation;
    reg [63:0] p0_weights;
    reg p0_valid, p0_use, p0_last;
    reg p1_valid, p1_use, p1_last;
    reg running, closing;

    assign load_ready = !rst && !running && !result_valid;
    assign start_ready = load_ready && !load_valid;
    assign step_ready = !rst && running && !closing;
    wire step_accept = step_ready && step_valid;
    wire start_accept = start_ready && start_valid;
    wire lane_reset = rst || start_accept;

    for (genvar i = 0; i < 8; i++) begin : gen_lane
        ai_int8_lane lane (
            .clk(clk), .rst(lane_reset),
            .mul_enable(p0_valid && p0_use), .acc_enable(p1_valid && p1_use),
            .activation(p0_activation), .weight(p0_weights[i*8 +: 8]),
            .total(result[i*32 +: 32])
        );
    end

    always @(posedge clk) begin
        if (load_valid && load_ready)
            activations[load_index] <= load_value;
        if (step_accept && step_use) begin
            p0_activation <= activations[step_index];
            p0_weights <= step_weights;
        end

        if (rst) begin
            running <= 1'b0;
            closing <= 1'b0;
            result_valid <= 1'b0;
            p0_valid <= 1'b0;
            p1_valid <= 1'b0;
        end else begin
            p0_valid <= step_accept;
            p1_valid <= p0_valid;
            if (step_accept) begin
                p0_use <= step_use;
                p0_last <= step_last;
            end
            if (p0_valid) begin
                p1_use <= p0_use;
                p1_last <= p0_last;
            end

            if (result_valid && result_ready)
                result_valid <= 1'b0;
            if (start_accept)
                running <= 1'b1;
            if (step_accept && step_last)
                closing <= 1'b1;
            if (p1_valid && p1_last) begin
                running <= 1'b0;
                closing <= 1'b0;
                result_valid <= 1'b1;
            end
        end
    end
endmodule
