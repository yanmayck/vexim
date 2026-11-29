// Cycle model of the predictive macro used to validate address and data
// stitching. Physical timing and power come from the ORFS Liberty view.
module fakeram_2048x128 (
    input wire clk, ce_in, we_in,
    input wire [10:0] addr_in,
    input wire [127:0] wd_in,
    output reg [127:0] rd_out
);
    reg [127:0] memory [0:2047];
    always @(posedge clk) begin
        if (ce_in) begin
            if (we_in) memory[addr_in] <= wd_in;
            else rd_out <= memory[addr_in];
        end
    end
endmodule
