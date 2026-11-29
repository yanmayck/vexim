module window_tb;
    reg clk = 0, clear_frame = 1;
    reg sample_valid = 0, sample_last = 0;
    reg [9:0] sample = 0;
    wire done;
    wire [31:0] digest;
    reg signed [31:0] samples [256];
    always #5 clk = !clk;

    sensor_window dut (clk, clear_frame, sample_valid, sample_last, sample, done, digest);

    task automatic frame(input integer length, input bit gaps);
        integer rolling;
        reg [31:0] report;
        @(negedge clk);
        clear_frame = 1;
        @(negedge clk);
        clear_frame = 0;
        report = 0;
        for (int i = 0; i < length; i++) begin
            rolling = 0;
            for (int j = (i >= 31 ? i - 31 : 0); j <= i; j++)
                rolling += samples[j];
            if (rolling > 512 || rolling < -512)
                report = (report << 1) ^ rolling;
            if (gaps && i % 7 == 0) begin
                sample_valid = 0;
                repeat (2) @(negedge clk);
            end
            if (done) $fatal(1, "early frame completion");
            sample = samples[i][9:0];
            sample_valid = 1;
            sample_last = i == length - 1;
            @(negedge clk);
        end
        sample_valid = 0;
        sample_last = 0;
        @(negedge clk);
        if (!done || digest !== (report ^ rolling))
            $fatal(1, "length %0d digest %h expected %h", length, digest, report ^ rolling);
        @(negedge clk);
        if (done || digest !== (report ^ rolling)) $fatal(1, "completion did not hold data");
    endtask

    initial begin
        for (int i = 0; i < 256; i++)
            samples[i] = (i * (17 + i) % 1024) - 512;
        // Sum equal to +512 at beat 2 and exceeding it at beat 3.
        samples[0] = 511;
        samples[1] = 1;
        samples[2] = 1;
        frame(1, 0);
        frame(2, 0);
        frame(3, 1);
        frame(31, 0);
        frame(32, 0);
        frame(33, 1);
        frame(256, 0);
        frame(256, 1);
        $display("PASS: window boundaries, gaps, restart and signed arithmetic");
        $finish;
    end
endmodule
