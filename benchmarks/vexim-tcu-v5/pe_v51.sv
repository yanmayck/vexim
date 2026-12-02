module tcu51_pe(input wire gated, clear, issue, commit,
                input wire [15:0] activation,
                input wire [7:0] weight,
                input wire [3:0] select_pair,
                output wire signed [11:0] partial);
    wire signed [3:0] picked0 = activation[{select_pair[1:0], 2'b0}+:4];
    wire signed [3:0] picked1 = activation[{select_pair[3:2], 2'b0}+:4];
    wire signed [3:0] a0 = weight[3:0] == 0 ? 4'sd0 : picked0;
    wire signed [3:0] a1 = weight[7:4] == 0 ? 4'sd0 : picked1;
    wire signed [3:0] b0 = picked0 == 0 ? 4'sd0 : $signed(weight[3:0]);
    wire signed [3:0] b1 = picked1 == 0 ? 4'sd0 : $signed(weight[7:4]);
    wire signed [7:0] p0 = a0 * b0;
    wire signed [7:0] p1 = a1 * b1;
    reg signed [8:0] products;
    reg signed [11:0] running_sum;
    wire signed [11:0] extended_products = {{3{products[8]}}, products};
    wire signed [8:0] extended_p0 = {p0[7], p0};
    wire signed [8:0] extended_p1 = {p1[7], p1};

    // The snapshot sees the final commit on the same edge as clear. The
    // product register can accept the first pair of the next block at once.
    assign partial = commit ? running_sum + extended_products : running_sum;
    always @(posedge gated) begin
        if (issue) products <= extended_p0 + extended_p1;
        running_sum <= clear ? 12'sd0 : partial;
    end
endmodule
