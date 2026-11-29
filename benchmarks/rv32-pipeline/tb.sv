module tb #(parameter integer STAGES = 2);
    reg clk = 0, rst = 1;
    always #5 clk = !clk;
    wire started, done, fault, retire;
    wire [31:0] checksum;
    pipeline_soc #(.STAGES(STAGES)) soc (clk, rst, started, done, checksum, fault, retire);
    integer cycles = 0, instructions = 0;
    reg [31:0] load_pc;

    initial begin
        repeat (2) @(negedge clk);
        rst = 0;
    end

    always @(posedge clk) begin
        if (!rst && started && !done) begin
            cycles <= cycles + 1;
            if (retire) instructions <= instructions + 1;
            if (soc.mem_en && soc.mem_we == 0) load_pc <= soc.cpu.exec_pc;
            if ($test$plusargs("trace")) begin
                if (soc.mem_en) $display("BUS %h %h %h", soc.mem_addr, soc.mem_we,
                                         soc.mem_we != 0 ? soc.mem_wdata : 32'd0);
                if (retire)
                    $display("RETIRE %h %h %h", soc.cpu.load_pending ? load_pc : soc.cpu.exec_pc,
                             soc.cpu.wb_enable ? soc.cpu.wb_rd : 5'd0,
                             soc.cpu.wb_enable ? soc.cpu.wb_data : 32'd0);
            end
        end
    end

    always @(negedge clk) begin
        if (!rst) begin
            if (fault) $fatal(1, "fault at PC %h", soc.cpu.exec_pc);
            if (done) begin
                $display("RESULT %08h %0d %0d", checksum, cycles, instructions);
                $finish;
            end
        end
    end

    initial begin
        repeat (500000) @(posedge clk);
        $fatal(1, "firmware timeout");
    end
endmodule
