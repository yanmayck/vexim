module tcu42_l2_probe (
    input clk, ce, we,
    input [7:0] address,
    input [255:0] write_data,
    output [255:0] read_data
);
    fakeram7_256x256 bank(.clk(clk), .ce_in(ce), .we_in(we), .addr_in(address),
                         .wd_in(write_data), .rd_out(read_data));
endmodule
