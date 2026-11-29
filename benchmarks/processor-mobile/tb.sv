module mobile_tb;
    reg clk = 0, rst = 1;
    always #5 clk = !clk;
    wire started, done, fault, retire;
    wire [31:0] checksum;
    pipeline_soc #(.STAGES(3)) soc (clk, rst, started, done, checksum, fault, retire);

    wire [96:0] adder = {soc.cpu.alu.sum_a, soc.cpu.alu.sum_b, soc.cpu.alu.subtract_control, soc.cpu.sum};
    wire [66:0] comparator = {soc.cpu.alu.cmp_a, soc.cpu.alu.cmp_b, soc.cpu.alu.signed_control,
                             soc.cpu.less, soc.cpu.equal};
    wire [159:0] logic_unit = {soc.cpu.alu.logic_a, soc.cpu.alu.logic_b,
                               soc.cpu.bit_and, soc.cpu.bit_or, soc.cpu.bit_xor};
    wire [70:0] shifter = {soc.cpu.shift_operand, soc.cpu.shift_amount, soc.cpu.shift_left,
                           soc.cpu.shift_arithmetic, soc.cpu.shift_output};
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
            if (soc.mem_en)
                $display("BUS %08h %01h %08h", soc.mem_addr, soc.mem_we,
                         soc.mem_we != 0 ? soc.mem_wdata : 32'd0);
            if (retire)
                $display("RETIRE %08h %02h %08h", soc.cpu.load_pending ? load_pc : soc.cpu.exec_pc,
                         soc.cpu.wb_enable ? soc.cpu.wb_rd : 5'd0,
                         soc.cpu.wb_enable ? soc.cpu.wb_data : 32'd0);

            $display("ACTIVITY %b %b %b %b", adder, comparator, logic_unit, shifter);
        end
    end

    always @(negedge clk) begin
        if (!rst && fault) $fatal(1, "fault at PC %h", soc.cpu.exec_pc);
        if (!rst && done) begin
            $display("RESULT %08h %0d %0d", checksum, cycles, instructions);
            $finish;
        end
    end

    initial begin
        repeat (500000) @(posedge clk);
        $fatal(1, "firmware timeout");
    end
endmodule
