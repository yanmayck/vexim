module differential;
    parameter integer WIDTH = 4;
    logic clk = 0, rst = 1, ref_clk = 0;
    always #5 clk = !clk;

    logic [31:0] firmware [0:127];
    logic [31:0] data [0:63];
    logic [31:0] waits;
    wire [31:0] pc, mem_addr, mem_wdata, retire_data;
    wire instr_valid, mem_valid, mem_write, retire, retire_illegal;
    wire [4:0] retire_rd;
    // Each variant sees the same wait pattern per transaction, independent of CPI.
    wire instr_ready = waits[1:0] == 0;
    wire mem_ready = waits[4:2] == 0;

`ifdef RV32_ELABORATED
    rv32_multicycle dut (
`else
    rv32_multicycle #(.WIDTH(WIDTH)) dut (
`endif
        .clk(clk), .rst(rst), .pc(pc),
        .instr_valid(instr_valid), .instr_ready(instr_ready), .instr(firmware[pc[8:2]]),
        .mem_valid(mem_valid), .mem_write(mem_write), .mem_addr(mem_addr),
        .mem_wdata(mem_wdata), .mem_ready(mem_ready), .mem_rdata(data[mem_addr[7:2]]),
        .retire(retire), .retire_illegal(retire_illegal),
        .retire_rd(retire_rd), .retire_data(retire_data)
    );

    wire [31:0] ref_pc, ref_addr, ref_wdata;
    wire ref_write, ref_read, ref_illegal;
    rv32_demo model (
        .clk(ref_clk), .rst(rst), .instr(firmware[ref_pc[8:2]]),
        .pc(ref_pc), .mem_rdata(data[ref_addr[7:2]]), .mem_addr(ref_addr),
        .mem_wdata(ref_wdata), .mem_write(ref_write), .mem_read(ref_read),
        .illegal(ref_illegal)
    );

    function automatic [31:0] immediate_op(
        input [6:0] op, input [2:0] funct, input [4:0] rd, rs1, input [11:0] imm
    );
        immediate_op = {imm, rs1, funct, rd, op};
    endfunction

    function automatic [31:0] reg_op(
        input bit subtract, input [4:0] rd, rs1, rs2
    );
        reg_op = {1'b0, subtract, 5'b0, rs2, rs1, 3'b0, rd, 7'h33};
    endfunction

    function automatic [31:0] store(input [4:0] rs1, rs2, input [11:0] imm);
        store = {imm[11:5], rs2, rs1, 3'd2, imm[4:0], 7'h23};
    endfunction

    function automatic [31:0] branch(input [4:0] rs1, rs2, input [12:0] imm);
        branch = {imm[12], imm[10:5], rs2, rs1, 3'b0, imm[4:1], imm[11], 7'h63};
    endfunction

    integer cycles, retired, last_commit, transactions;
    bit fault_seen;
    logic [4:0] expected_rd;
    logic [31:0] random_word = 32'h69107d19;

    // Small deterministic software workload plus directed fault cases.
    initial begin
        for (int i = 0; i < 64; i++) data[i] = 0;
        for (int i = 0; i < 128; i++) firmware[i] = 0;
        firmware[0] = 32'h800000b7;  // lui x1, 0x80000
        firmware[1] = immediate_op(7'h13, 0, 2, 0, 12'hfff);
        firmware[2] = reg_op(0, 3, 1, 2);
        firmware[3] = reg_op(1, 4, 0, 3);
        firmware[4] = immediate_op(7'h13, 0, 0, 4, 1);  // x0 stays zero
        firmware[5] = store(0, 4, 4);
        firmware[6] = immediate_op(7'h03, 2, 5, 0, 4);
        firmware[7] = branch(4, 5, 8);
        firmware[9] = branch(2, 0, 2);  // Misaligned target of an untaken branch is legal
        firmware[10] = immediate_op(7'h13, 0, 6, 0, 3);
        firmware[11] = immediate_op(7'h13, 0, 6, 6, 12'hfff);
        firmware[12] = branch(6, 0, 8);
        firmware[13] = branch(0, 0, -13'sd8);
        for (int i = 14; i < 110; i++) begin
            random_word = {random_word[30:0], random_word[31] ^ random_word[21] ^
                                              random_word[1] ^ random_word[0]};
            case (i % 4)
                0: firmware[i] = reg_op(random_word[15], random_word[4:0],
                                        random_word[9:5], random_word[14:10]);
                1: firmware[i] = immediate_op(7'h13, 0, random_word[4:0],
                                              random_word[9:5], random_word[31:20]);
                2: firmware[i] = store(0, random_word[4:0], {4'b0, random_word[10:5], 2'b0});
                3: firmware[i] = immediate_op(7'h03, 2, random_word[4:0], 0,
                                              {4'b0, random_word[10:5], 2'b0});
            endcase
        end
        reset();
        wait (fault_seen);
        if (retired != 114 || ref_pc != 440) $fatal(1, "workload did not finish");
        $display("WORKLOAD cycles=%0d instructions=%0d", last_commit, retired);
        check_fault(store(0, 2, 2));
        check_fault(immediate_op(7'h03, 2, 3, 0, 2));
        check_fault(branch(0, 0, 2));
        check_fault(immediate_op(7'h13, 1, 5, 0, 0));
        $display("PASS");
        $finish;
    end

    task automatic reset;
        @(negedge clk);
        rst = 1;
        #1 ref_clk = 1;
        #1 ref_clk = 0;
        @(negedge clk);
        rst = 0;
    endtask

    task automatic check_fault(input [31:0] instruction);
        @(negedge clk);
        firmware[0] = instruction;
        reset();
        wait (fault_seen);
        if (retired != 0 || pc != 0) $fatal(1, "fault changed architectural state");
        repeat (3) begin
            @(negedge clk);
            if (retire || instr_valid || mem_valid) $fatal(1, "core did not halt");
        end
    endtask

    always @(posedge clk) begin
        if (rst) begin
            cycles = 0;
            retired = 0;
            transactions = 0;
            fault_seen = 0;
            waits = 32'h476a1f98;
        end else begin
            cycles++;
            if (cycles > 30000) $fatal(1, "timeout");
            if (instr_valid || mem_valid)
                waits <= {waits[30:0], waits[31] ^ waits[21] ^ waits[1] ^ waits[0]};
            if (instr_valid && pc !== ref_pc)
                $fatal(1, "fetch PC mismatch: %h vs %h", pc, ref_pc);
            if (mem_valid) begin
                if (transactions != 0 || !(ref_read || ref_write) || mem_addr !== ref_addr ||
                    mem_write !== ref_write || (mem_write && mem_wdata !== ref_wdata))
                    $fatal(1, "data request mismatch at PC %h", pc);
                if (mem_ready) begin
                    transactions++;
                    if (mem_write) data[mem_addr[7:2]] = mem_wdata;
                end
            end
            if (retire) begin
                expected_rd = model.write_rd && !ref_illegal ? model.rd : 5'd0;
                if (pc !== ref_pc || retire_illegal !== ref_illegal || retire_rd !== expected_rd ||
                    retire_data !== (expected_rd == 0 ? 32'd0 : model.result) ||
                    transactions != ((ref_read || ref_write) ? 1 : 0))
                    $fatal(1, "retire mismatch at PC %h (reference %h)", pc, ref_pc);
                if (retire_illegal) begin
                    fault_seen = 1;
                end else begin
                    retired++;
                    last_commit = cycles;
                    transactions = 0;
                    #1 ref_clk = 1;
                    #1 ref_clk = 0;
                end
            end
        end
    end
endmodule
