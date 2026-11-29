    wire [31:0] sum, bit_and, bit_or, bit_xor;
    wire less, equal, shift_left, shift_arithmetic;
    wire [4:0] shift_amount;
    wire [31:0] shift_operand;
    wire alu_operation = reg_op || op == 7'h13;
    wire use_sum = active && ((alu_operation && funct == 0) ||
                             op == 7'h17 || op == 7'h67 || op == 7'h03 || op == 7'h23);
    wire use_compare = active && (branch || (alu_operation && (funct == 2 || funct == 3)));
    wire use_logic = active && alu_operation && (funct == 4 || funct == 6 || funct == 7);
    wire use_shift = active && alu_operation && (funct == 1 || funct == 5);

    mobile_alu alu (
        .a(alu_a), .b(alu_b), .subtract(reg_op && funct == 0 && extended == 7'h20),
        .compare_signed(branch ? !funct[1] : !funct[0]),
        .use_sum(use_sum), .use_compare(use_compare), .use_logic(use_logic), .use_shift(use_shift),
        .shift_operand_raw(a), .shift_left_raw(funct == 1), .shift_arithmetic_raw(instruction[30]),
        .sum(sum), .less(less), .equal(equal), .bit_and(bit_and), .bit_or(bit_or), .bit_xor(bit_xor),
        .shift_operand(shift_operand), .shift_amount(shift_amount), .shift_left(shift_left),
        .shift_arithmetic(shift_arithmetic)
    );
