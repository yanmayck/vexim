module sensor_soc_tb #(parameter integer OFFLOAD = 1);
    reg clk = 0, rst = 1;
    always #5 clk = !clk;
    wire started, done, fault, retire;
    wire [31:0] checksum;
    mobile_sensor_soc #(.OFFLOAD(OFFLOAD)) soc (clk, rst, started, done, checksum, fault, retire);

    integer cycles = 0, retired = 0, conflicts = 0, stalls = 0, rejected = 0, tail_beats = 0;
    integer startup_cycles = 0;

    initial begin
        repeat (2) @(negedge clk);
        rst = 0;
    end

    always @(posedge clk) begin
        if (!rst && !started) begin
            startup_cycles <= startup_cycles + 1;
            if (soc.running && soc.mem_en && soc.status_access && soc.dma_status == 4)
                rejected <= rejected + 1;
        end
        if (!rst && !started && soc.dma_grant)
            $fatal(1, "DMA accepted a pre-window invalid command");
        if (!rst && started && !done) begin
            cycles <= cycles + 1;
            if (retire) retired <= retired + 1;
            if (soc.dma_request && soc.cpu_sram) conflicts <= conflicts + 1;
            if (soc.dma_request && !soc.dma_grant) stalls <= stalls + 1;
            if (soc.dma_grant) $display("READ %03h", soc.dma_read_address);
            if (soc.dma_feed_valid) begin
                $display("SAMPLE %08h", soc.ram_read_data);
                if (soc.dma_feed_last) tail_beats <= tail_beats + 1;
            end
        end
    end

    always @(negedge clk) begin
        if (!rst && fault) $fatal(1, "fault at PC %h", soc.cpu.exec_pc);
        if (!rst && done) begin
            if (!started) $fatal(1, "firmware failed startup checks");
            if (OFFLOAD && (tail_beats != 1 || rejected != 3))
                $fatal(1, "frame protocol mismatch tail=%0d rejected=%0d", tail_beats, rejected);
            $display("RESULT %08h %0d %0d %0d %0d %0d %0d", checksum, cycles, retired,
                     conflicts, stalls, rejected, startup_cycles);
            $finish;
        end
    end

    initial begin
        repeat (100000) @(posedge clk);
        $fatal(1, "firmware timeout");
    end
endmodule
