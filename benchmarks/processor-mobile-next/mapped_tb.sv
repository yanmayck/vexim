// Architectural smoke test on the SoC synthesized to iCE40 primitives.
module mapped_tb;
    reg clk = 0, rst = 1;
    always #5 clk = !clk;
    wire started, done, fault, retire;
    wire [31:0] checksum;
    mobile_sensor_soc soc (clk, rst, started, done, checksum, fault, retire);

    integer cycles = 0, retired = 0;

    initial begin
        repeat (2) @(negedge clk);
        rst = 0;
    end

    always @(posedge clk) begin
        if (!rst && started && !done) begin
            cycles <= cycles + 1;
            if (retire) retired <= retired + 1;
        end
    end

    always @(negedge clk) begin
        if (!rst && fault) $fatal(1, "mapped SoC fault");
        if (!rst && done) begin
            if (!started) $fatal(1, "mapped SoC did not start measurement");
            $display("MAPPED %08h %0d %0d", checksum, cycles, retired);
            $finish;
        end
    end

    initial begin
        repeat (100000) @(posedge clk);
        $fatal(1, "mapped SoC timeout");
    end
endmodule
