module walk_tb;
    reg clk = 0, rst = 1;
    always #5 clk = !clk;
    reg request_valid = 0, read_ready = 0, read_error = 0, result_ready = 0;
    reg [63:0] read_data;
    wire request_ready, read_valid, result_valid;
    wire [47:0] read_address, result_address;
    wire [1:0] result_fault;
    localparam [47:0] VA = {9'h012, 9'h034, 9'h056, 9'h078, 12'h9ab};

    arm64_walk dut (
        .clk(clk), .rst(rst), .request_valid(request_valid), .request_ready(request_ready),
        .va(VA), .root_page(36'h100), .read_valid(read_valid), .read_ready(read_ready),
        .read_address(read_address), .read_data(read_data), .read_error(read_error),
        .result_valid(result_valid), .result_ready(result_ready), .result_address(result_address),
        .result_fault(result_fault)
    );

    task automatic start;
        @(negedge clk);
        if (!request_ready) $fatal(1, "request slot did not reopen");
        request_valid = 1;
        @(negedge clk);
        request_valid = 0;
    endtask

    task automatic respond(input [47:0] expected_address, input [63:0] descriptor,
                           input bit error);
        repeat (3) begin
            if (!read_valid || read_address !== expected_address || result_valid)
                $fatal(1, "read changed while stalled: %h expected %h", read_address, expected_address);
            @(negedge clk);
        end
        read_data = descriptor;
        read_error = error;
        read_ready = 1;
        @(negedge clk);
        read_ready = 0;
        read_error = 0;
    endtask

    task automatic check_result(input [47:0] expected_address, input [1:0] expected_fault);
        repeat (3) begin
            if (!result_valid || request_ready || read_valid ||
                {result_address, result_fault} !== {expected_address, expected_fault})
                $fatal(1, "result mismatch: %h fault %d", result_address, result_fault);
            @(negedge clk);
        end
        result_ready = 1;
        @(negedge clk);
        result_ready = 0;
    endtask

    initial begin
        @(negedge clk);
        rst = 0;
        start();
        respond(48'h100090, 64'h200003, 0);
        respond(48'h2001a0, 64'h300003, 0);
        respond(48'h3002b0, 64'h400003, 0);
        respond(48'h4003c0, 64'habcd00004403, 0);
        check_result(48'habcd000049ab, 0);

        start();
        respond(48'h100090, 64'h200003, 0);
        respond(48'h2001a0, 64'hc0000401, 0);
        check_result({18'h00003, VA[29:0]}, 0);

        start();
        respond(48'h100090, 64'h200003, 0);
        respond(48'h2001a0, 64'h300003, 0);
        respond(48'h3002b0, 64'h40000401, 0);
        check_result({27'h0000200, VA[20:0]}, 0);

        start();
        respond(48'h100090, 64'h0, 0);
        check_result(0, 1);

        start();
        respond(48'h100090, 64'h200003, 0);
        respond(48'h2001a0, 64'hc0000001, 0);
        check_result(0, 2);

        start();
        respond(48'h100090, 64'h200003, 1);
        check_result(0, 3);

        $display("PASS: four-level page, block leaves, faults, and stalls");
        $finish;
    end
endmodule
