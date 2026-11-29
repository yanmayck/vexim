module harness #(parameter integer OFFLOAD = 1) (
    input wire clk, button_n,
    output wire done, fault, checksum_bit
);
    wire started, retire;
    wire [31:0] checksum;
    mobile_sensor_soc #(.OFFLOAD(OFFLOAD)) soc (
        .clk(clk), .rst(!button_n), .started(started), .done(done),
        .checksum(checksum), .fault(fault), .retire(retire)
    );
    assign checksum_bit = ^checksum;
endmodule
