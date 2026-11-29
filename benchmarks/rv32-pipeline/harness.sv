// iCEBreaker timing wrapper with observable firmware status and checksum.
module harness #(parameter integer STAGES = 2) (
    input wire clk, button_n,
    output wire done, fault, checksum_bit
);
    wire started, retire;
    wire [31:0] checksum;
    pipeline_soc #(.STAGES(STAGES)) soc (
        .clk(clk), .rst(!button_n), .started(started), .done(done),
        .checksum(checksum), .fault(fault), .retire(retire)
    );
    assign checksum_bit = ^checksum;
endmodule
