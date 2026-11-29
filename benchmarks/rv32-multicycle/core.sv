// Educational seven-instruction profile.  Requests complete on valid && ready.
module rv32_multicycle #(
    parameter integer WIDTH = 4,
    localparam integer PARTS = 32 / WIDTH,
    localparam integer INDEX_BITS = $clog2(PARTS)
) (
    input logic clk, rst,
    output logic [31:0] pc,
    output wire instr_valid,
    input logic instr_ready,
    input logic [31:0] instr,
    output wire mem_valid, mem_write,
    output wire [31:0] mem_addr, mem_wdata,
    input logic mem_ready,
    input logic [31:0] mem_rdata,
    output wire retire, retire_illegal,
    output wire [4:0] retire_rd,
    output wire [31:0] retire_data
);
    typedef enum logic [3:0] {
        FETCH, DECODE, READ_ADDR, READ_DATA, EXEC_SETUP,
        ARITH, MEMORY, WRITEBACK, COMMIT, FAULT, HALTED
    } state_t;
    typedef enum logic [1:0] { FALLTHROUGH, EXECUTE, TARGET } operation_t;

    state_t state;
    operation_t operation;
    logic [INDEX_BITS-1:0] part;
    localparam [INDEX_BITS-1:0] LAST_PART = {INDEX_BITS{1'b1}};
    logic second_source, carry;
    logic [31:0] instruction, valid_regs, a, b;
    logic [31:0] lhs, rhs, assembled, next_pc;

    wire [4:0] rs1 = instruction[19:15];
    wire [4:0] rs2 = instruction[24:20];
    wire [4:0] rd = instruction[11:7];
    wire [2:0] funct3 = instruction[14:12];
    wire [6:0] funct7 = instruction[31:25];
    wire [6:0] opcode = instruction[6:0];

    wire lui = opcode == 7'h37;
    wire addi = opcode == 7'h13 && funct3 == 0;
    wire add = opcode == 7'h33 && funct3 == 0 && funct7 == 0;
    wire sub = opcode == 7'h33 && funct3 == 0 && funct7 == 7'h20;
    wire beq = opcode == 7'h63 && funct3 == 0;
    wire lw = opcode == 7'h03 && funct3 == 2;
    wire sw = opcode == 7'h23 && funct3 == 2;
    wire writes_rd = (lui || addi || add || sub || lw) && rd != 0;
    wire needs_rs2 = add || sub || beq || sw;

    wire [31:0] imm_i = {{20{instruction[31]}}, instruction[31:20]};
    wire [31:0] imm_s = {{20{instruction[31]}}, instruction[31:25], instruction[11:7]};
    wire [31:0] imm_b = {{19{instruction[31]}}, instruction[31], instruction[7],
                        instruction[30:25], instruction[11:8], 1'b0};

    wire [4:0] source_reg = second_source ? rs2 : rs1;
    wire [WIDTH-1:0] read_data;
    wire [WIDTH+1:0] sum;
    wire [31:0] arithmetic_word = {sum[WIDTH:1], assembled[31:WIDTH]};
    wire [WIDTH-1:0] operand_part = valid_regs[source_reg] ? read_data : {WIDTH{1'b0}};

    rv32_slice datapath (
        .clk(clk), .read_addr({source_reg, part}), .read_data(read_data),
        .write_en(!rst && state == WRITEBACK),
        .write_addr({rd, part}), .write_data(assembled[part*WIDTH +: WIDTH]),
        .lhs(lhs[WIDTH-1:0]), .rhs(rhs[WIDTH-1:0]),
        .invert_rhs(operation == EXECUTE && (sub || beq)),
        .carry(carry), .sum(sum)
    );

    assign instr_valid = !rst && state == FETCH;
    assign mem_valid = !rst && state == MEMORY;
    assign mem_write = mem_valid && sw;
    assign mem_addr = assembled;
    assign mem_wdata = b;
    assign retire = !rst && (state == COMMIT || state == FAULT);
    assign retire_illegal = !rst && state == FAULT;
    assign retire_rd = (!rst && state == COMMIT && writes_rd) ? rd : 5'd0;
    assign retire_data = retire_rd != 0 ? assembled : 32'd0;

    always_ff @(posedge clk) begin
        if (rst) begin
            state <= FETCH;
            pc <= 0;
            valid_regs <= 0;
        end else begin
            case (state)
                FETCH: if (instr_ready) begin
                    instruction <= instr;
                    state <= DECODE;
                end
                DECODE: begin
                    if (!(lui || addi || add || sub || beq || lw || sw)) begin
                        state <= FAULT;
                    end else begin
                        lhs <= pc;
                        rhs <= 32'd4;
                        carry <= 0;
                        part <= 0;
                        operation <= FALLTHROUGH;
                        state <= ARITH;
                    end
                end
                READ_ADDR: state <= READ_DATA;
                READ_DATA: begin
                    if (second_source)
                        b <= {operand_part, b[31:WIDTH]};
                    else
                        a <= {operand_part, a[31:WIDTH]};
                    part <= part + 1'b1;
                    if (part != LAST_PART) begin
                        state <= READ_ADDR;
                    end else if (!second_source && needs_rs2) begin
                        second_source <= 1;
                        state <= READ_ADDR;
                    end else begin
                        state <= EXEC_SETUP;
                    end
                end
                EXEC_SETUP: begin
                    lhs <= a;
                    rhs <= sw ? imm_s : (addi || lw) ? imm_i : b;
                    carry <= sub || beq;
                    operation <= EXECUTE;
                    state <= ARITH;
                end
                ARITH: begin
                    lhs <= lhs >> WIDTH;
                    rhs <= rhs >> WIDTH;
                    carry <= sum[WIDTH+1];
                    assembled <= arithmetic_word;
                    part <= part + 1'b1;
                    if (part == LAST_PART) begin
                        case (operation)
                            FALLTHROUGH: begin
                                next_pc <= arithmetic_word;
                                if (lui) begin
                                    assembled <= {instruction[31:12], 12'b0};
                                    state <= writes_rd ? WRITEBACK : COMMIT;
                                end else begin
                                    second_source <= 0;
                                    state <= READ_ADDR;
                                end
                            end
                            EXECUTE: begin
                                if (lw || sw) begin
                                    state <= arithmetic_word[1:0] == 0 ? MEMORY : FAULT;
                                end else if (beq && arithmetic_word == 0) begin
                                    lhs <= pc;
                                    rhs <= imm_b;
                                    carry <= 0;
                                    operation <= TARGET;
                                end else begin
                                    state <= writes_rd ? WRITEBACK : COMMIT;
                                end
                            end
                            TARGET: begin
                                next_pc <= arithmetic_word;
                                state <= arithmetic_word[1:0] == 0 ? COMMIT : FAULT;
                            end
                            default: state <= FAULT;
                        endcase
                    end
                end
                MEMORY: if (mem_ready) begin
                    if (lw) assembled <= mem_rdata;
                    state <= writes_rd ? WRITEBACK : COMMIT;
                end
                WRITEBACK: begin
                    part <= part + 1'b1;
                    if (part == LAST_PART) state <= COMMIT;
                end
                COMMIT: begin
                    if (writes_rd) valid_regs[rd] <= 1;
                    pc <= next_pc;
                    state <= FETCH;
                end
                FAULT: state <= HALTED;
                HALTED: ;
                default: state <= FAULT;
            endcase
        end
    end
endmodule
