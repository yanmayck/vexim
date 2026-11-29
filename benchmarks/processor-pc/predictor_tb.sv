module predictor_tb;
    reg clk = 0, rst = 1;
    always #5 clk = !clk;
    reg [31:0] fetch_pc = 0, train_pc = 0, train_target = 0;
    reg train_valid = 0, train_taken = 0;
    wire [31:0] predicted_pc;
    desktop_branch_predictor dut (
        .clk(clk), .rst(rst), .fetch_pc(fetch_pc),
        .train_pc(train_pc), .train_target(train_target),
        .train_valid(train_valid), .train_taken(train_taken),
        .predicted_pc(predicted_pc)
    );

    task automatic check_prediction(input [31:0] pc, expected);
        fetch_pc = pc;
        #1;
        if (predicted_pc !== expected)
            $fatal(1, "PC %h predicted %h expected %h", pc, predicted_pc, expected);
    endtask

    task automatic train(input [31:0] pc, target, input bit taken);
        @(negedge clk);
        train_pc = pc;
        train_target = target;
        train_taken = taken;
        train_valid = 1;
        @(negedge clk);
        train_valid = 0;
    endtask

    localparam [31:0] A = 32'h12349008, T = 32'h123494c0, B = 32'h12349028, U = 32'h12349018;
    initial begin
        @(negedge clk);
        rst = 0;
        check_prediction(A, A + 4);
        train(A, T, 1);
        check_prediction(A, T);
        repeat (3) train(A, T, 1);
        train(A, T, 0);
        check_prediction(A, T);
        train(A, T, 0);
        check_prediction(A, A + 4);
        repeat (3) train(A, T, 0);
        train(A, T, 1);
        check_prediction(A, A + 4);
        train(A, T, 1);
        check_prediction(A, T);

        check_prediction(B, B + 4);
        train(B, U, 1);
        check_prediction(A, A + 4);
        check_prediction(B, U);
        train(A, 32'h12349800, 1);
        check_prediction(A, A + 4);
        train(A, T + 2, 1);
        check_prediction(A, A + 4);
        check_prediction(B, U);

        @(negedge clk);
        rst = 1;
        @(negedge clk);
        rst = 0;
        check_prediction(B, B + 4);
        $display("PASS: predictor saturation, demotion, tag eviction, target range, and reset");
        $finish;
    end
endmodule
