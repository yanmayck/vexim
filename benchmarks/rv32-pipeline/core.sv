// Integer pipeline with a synchronous instruction port and data load.
module rv32_pipeline #(parameter integer STAGES = 2) (
    input wire clk, rst,
    output wire fetch_en,
    output reg [31:0] fetch_addr,
    input wire [31:0] instr,
    output wire mem_en,
    output wire [3:0] mem_we,
    output wire [31:0] mem_addr, mem_wdata,
    input wire [31:0] mem_rdata,
    output wire retire,
    output reg fault
);
    reg [31:0] exec_pc;
    reg exec_valid, load_pending;
    reg [4:0] load_rd;
    reg [2:0] load_kind;
    reg [1:0] load_offset;

    wire [31:0] instruction, a, b;
    wire [6:0] op = instruction[6:0];
    wire [2:0] funct = instruction[14:12];
    wire [6:0] extended = instruction[31:25];
    wire [4:0] rd = instruction[11:7], rs1 = instruction[19:15], rs2 = instruction[24:20];
    wire [31:0] imm_i = {{20{instruction[31]}}, instruction[31:20]};
    wire [31:0] imm_s = {{20{instruction[31]}}, instruction[31:25], instruction[11:7]};
    wire [31:0] imm_b = {{19{instruction[31]}}, instruction[31], instruction[7],
                         instruction[30:25], instruction[11:8], 1'b0};
    wire [31:0] imm_u = {instruction[31:12], 12'd0};
    wire [31:0] imm_j = {{11{instruction[31]}}, instruction[31], instruction[19:12],
                         instruction[20], instruction[30:21], 1'b0};
    wire branch = op == 7'h63;
    wire reg_op = op == 7'h33;
    wire [31:0] alu_a = op == 7'h17 ? exec_pc : a;
    reg [31:0] alu_b;
    always @* begin
        case (op)
            7'h33, 7'h63: alu_b = b;
            7'h23: alu_b = imm_s;
            7'h17: alu_b = imm_u;
            default: alu_b = imm_i;
        endcase
    end

    wire [31:0] sum, bit_and, bit_or, bit_xor;
    wire less, equal;
    pipeline_alu alu (
        .a(alu_a), .b(alu_b), .subtract(reg_op && funct == 0 && extended == 7'h20),
        .compare_signed(branch ? !funct[1] : !funct[0]), .sum(sum), .less(less),
        .equal(equal), .bit_and(bit_and), .bit_or(bit_or), .bit_xor(bit_xor)
    );

    wire [4:0] shift_amount = alu_b[4:0];
    wire shift_left = funct == 1;
    wire [31:0] shift_input, shift_output;
    for (genvar i = 0; i < 32; i = i + 1) begin : reverse_bits
        assign shift_input[i] = shift_left ? a[31-i] : a[i];
    end
    wire signed [32:0] signed_shift = {(!shift_left && instruction[30] && a[31]), shift_input};
    wire [32:0] shifted = signed_shift >>> shift_amount;
    for (genvar i = 0; i < 32; i = i + 1) begin : restore_bits
        assign shift_output[i] = shift_left ? shifted[31-i] : shifted[i];
    end

    reg legal, redirect, write_rd, load, store;
    reg [31:0] value, target;
    reg [3:0] write_mask;
    wire active = !rst && !fault && exec_valid && !load_pending;

    always @* begin
        legal = 1;
        redirect = 0;
        write_rd = 0;
        load = 0;
        store = 0;
        target = exec_pc + (branch ? imm_b : imm_j);
        value = sum;
        write_mask = 0;
        case (op)
            7'h37: begin write_rd = 1; value = imm_u; end
            7'h17: write_rd = 1;
            7'h6f: begin write_rd = 1; redirect = 1; value = exec_pc + 32'd4; end
            7'h67: begin
                write_rd = 1;
                redirect = 1;
                legal = funct == 0;
                target = {sum[31:1], 1'b0};
                value = exec_pc + 32'd4;
            end
            7'h63: begin
                case (funct)
                    0: redirect = equal;
                    1: redirect = !equal;
                    4, 6: redirect = less;
                    5, 7: redirect = !less;
                    default: legal = 0;
                endcase
            end
            7'h03: begin
                load = 1;
                case (funct)
                    0, 4: ;
                    1, 5: legal = !sum[0];
                    2: legal = sum[1:0] == 0;
                    default: legal = 0;
                endcase
            end
            7'h23: begin
                store = 1;
                case (funct)
                    0: write_mask = 4'b0001 << sum[1:0];
                    1: begin legal = !sum[0]; write_mask = 4'b0011 << sum[1:0]; end
                    2: begin legal = sum[1:0] == 0; write_mask = 4'b1111; end
                    default: legal = 0;
                endcase
            end
            7'h13, 7'h33: begin
                write_rd = 1;
                if (reg_op && extended != 0 &&
                    !(extended == 7'h20 && (funct == 0 || funct == 5))) legal = 0;
                if (!reg_op && funct == 1 && extended != 0) legal = 0;
                if (!reg_op && funct == 5 && extended != 0 && extended != 7'h20) legal = 0;
                case (funct)
                    1, 5: value = shift_output;
                    2, 3: value = {31'd0, less};
                    4: value = bit_xor;
                    6: value = bit_or;
                    7: value = bit_and;
                    default: ;
                endcase
            end
            7'h0f: legal = funct == 0;  // The data port is in order.
            default: legal = 0;
        endcase
        if (redirect && target[1:0] != 0) legal = 0;
    end

    assign fetch_en = !rst && !fault && !load_pending;
    assign mem_en = active && legal && (load || store);
    assign mem_we = mem_en && store ? write_mask : 4'd0;
    assign mem_addr = sum;
    assign mem_wdata = b << {sum[1:0], 3'b0};
    assign retire = !rst && !fault && (load_pending || (active && legal && !load));

    wire [31:0] aligned_data = mem_rdata >> {load_offset, 3'b0};
    reg [31:0] loaded_value;
    always @* begin
        case (load_kind)
            0: loaded_value = {{24{aligned_data[7]}}, aligned_data[7:0]};
            1: loaded_value = {{16{aligned_data[15]}}, aligned_data[15:0]};
            4: loaded_value = {24'd0, aligned_data[7:0]};
            5: loaded_value = {16'd0, aligned_data[15:0]};
            default: loaded_value = aligned_data;
        endcase
    end

    wire [4:0] wb_rd = load_pending ? load_rd : rd;
    wire [31:0] wb_data = load_pending ? loaded_value : value;
    wire wb_enable = retire && wb_rd != 0 && (load_pending || write_rd);
    wire flush = active && (!legal || redirect);
    wire [31:0] incoming_pc;
    wire incoming_valid;

    generate
        if (STAGES == 3) begin : staged
            reg [31:0] decode_pc, execute_instr;
            reg decode_valid;
            reg [4:0] bypass_rd;
            reg [31:0] bypass_value;
            wire [31:0] read_instr = load_pending ? execute_instr : instr;
            wire [31:0] rf_a, rf_b;

            pipeline_regfile rf (
                .clk(clk), .write_enable(wb_enable), .write_addr(wb_rd), .write_data(wb_data),
                .lhs_addr(read_instr[19:15]), .rhs_addr(read_instr[24:20]), .lhs(rf_a), .rhs(rf_b)
            );
            assign instruction = execute_instr;
            assign incoming_pc = decode_pc;
            assign incoming_valid = decode_valid;
            assign a = rs1 == 0 ? 32'd0 : rs1 == bypass_rd ? bypass_value : rf_a;
            assign b = rs2 == 0 ? 32'd0 : rs2 == bypass_rd ? bypass_value : rf_b;

            always @(posedge clk) begin
                bypass_rd <= wb_enable ? wb_rd : 5'd0;
                if (wb_enable) bypass_value <= wb_data;
                if (rst || flush) begin
                    decode_valid <= 0;
                end else if (!load_pending && !fault) begin
                    decode_pc <= fetch_addr;
                    decode_valid <= 1;
                    execute_instr <= instr;
                end
            end
        end else begin : original
            reg [31:0] registers [1:31];
            assign instruction = instr;
            assign incoming_pc = fetch_addr;
            assign incoming_valid = 1;
            assign a = rs1 == 0 ? 32'd0 : registers[rs1];
            assign b = rs2 == 0 ? 32'd0 : registers[rs2];
            always @(posedge clk) begin
                if (wb_enable) registers[wb_rd] <= wb_data;
            end
        end
    endgenerate

    always @(posedge clk) begin
        if (rst) begin
            fetch_addr <= 0;
            exec_valid <= 0;
            load_pending <= 0;
            fault <= 0;
        end else if (!fault) begin
            if (load_pending) begin
                load_pending <= 0;
            end else begin
                exec_pc <= incoming_pc;
                fetch_addr <= fetch_addr + 32'd4;
                exec_valid <= incoming_valid;
                if (exec_valid) begin
                    if (!legal) begin
                        fault <= 1;
                        exec_valid <= 0;
                    end else if (load) begin
                        load_rd <= rd;
                        load_kind <= funct;
                        load_offset <= sum[1:0];
                        load_pending <= 1;
                    end else begin
                        if (redirect) begin
                            fetch_addr <= target;
                            exec_valid <= 0;
                        end
                    end
                end
            end
        end
    end
endmodule
