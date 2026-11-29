module tb #(
    parameter integer CASES = 26,
    parameter integer ROW_LANES = 4
);
    reg clk = 0;
    reg rst = 0;
    reg load_valid = 0;
    wire load_ready;
    reg load_is_b = 0;
    reg [5:0] load_index = 0, load_feature = 0;
    reg [63:0] load_data = 0;
    reg start_valid = 0;
    wire start_ready;
    reg [2:0] start_rows = 0;
    reg [3:0] start_cols = 0;
    reg [6:0] start_terms = 0;
    wire out_valid, out_last;
    reg out_ready = 0;
    wire [1:0] out_row;
    wire [2:0] out_col;
    wire [31:0] out_data;
    ai_tiled_gemm #(.ROW_LANES(ROW_LANES)) dut (.*);

    reg [31:0] features [0:CASES*64-1];
    reg [63:0] weights [0:CASES*64-1];
    reg [31:0] expected [0:CASES*32-1];
    reg [23:0] shapes [0:CASES-1];
    integer clocks = 0, checked = 0;

    task tick;
        #5 clk = 1;
        #5 clk = 0;
        clocks = clocks + 1;
        #1;
    endtask

    task write_term(input bit is_b, input integer addr, input integer index, input [63:0] word);
        load_valid = 1;
        load_is_b = is_b;
        load_index = 6'(addr);
        load_feature = 6'(index);
        load_data = word;
        #1;
        if (!load_ready || start_ready) $fatal(1, "bad loader arbitration");
        tick();
        load_valid = 0;
    endtask

    task preload(input integer item, input bit compact);
        integer terms;
        integer k_max;
        k_max = int'(shapes[item][7:0]);
        for (integer k = 0; k < k_max; k = k + 1)
            write_term(0, k, 0, {32'b0, features[item*64+k]});
        terms = 0;
        for (integer k = 0; k < k_max; k = k + 1) begin
            if (!compact || weights[item*64+k] != 0) begin
                write_term(1, terms, k, weights[item*64+k]);
                terms = terms + 1;
            end
        end
        start_rows = shapes[item][18:16];
        start_cols = shapes[item][11:8];
        start_terms = 7'(terms);
    endtask

    task launch;
        start_valid = 1;
        #1;
        if (!start_ready) $fatal(1, "valid shape was rejected");
        tick();
        start_valid = 0;
    endtask

    task drain_job(input integer item, input bit compact, input bit stall, input integer loads);
        integer start_clock, first_result, total_cycles;
        integer compute_cycles, result_count, row, col;
        integer group_count, expected_compute_cycles;
        reg [37:0] snapshot;
        start_clock = clocks;
        first_result = 0;
        compute_cycles = 0;
        result_count = 0;
        while (result_count < int'(start_rows) * int'(start_cols)) begin
            if (clocks - start_clock > 512) $fatal(1, "tile timeout");
            if (load_ready || start_ready) $fatal(1, "new load/start during an active tile");
            if (out_valid) begin
                if (first_result == 0) first_result = clocks - start_clock;
                row = result_count / int'(start_cols);
                col = result_count % int'(start_cols);
                if (out_row !== 2'(row) || out_col !== 3'(col) ||
                    out_data !== expected[item*32+row*8+col] ||
                    out_last !== (result_count + 1 == int'(start_rows) * int'(start_cols)))
                    $fatal(1, "tile %0d compact=%0d row=%0d col=%0d got %h expected %h",
                           item, compact, row, col, out_data, expected[item*32+row*8+col]);
                if (stall && (result_count % 3 == 0)) begin
                    out_ready = 0;
                    snapshot = {out_last, out_row, out_col, out_data};
                    repeat (2) begin
                        tick();
                        if (!out_valid || {out_last, out_row, out_col, out_data} !== snapshot)
                            $fatal(1, "output changed under backpressure");
                    end
                end
                out_ready = 1;
                tick();
                out_ready = 0;
                result_count = result_count + 1;
                checked = checked + 1;
            end else begin
                compute_cycles = compute_cycles + 1;
                tick();
            end
        end
        if (out_valid || !load_ready) $fatal(1, "final beat failed to release the tile");
        total_cycles = clocks - start_clock;
        group_count = (int'(start_rows) + ROW_LANES - 1) / ROW_LANES;
        expected_compute_cycles = group_count * (start_terms != 0 ? int'(start_terms) + 4 : 1);
        if (compute_cycles != expected_compute_cycles ||
            first_result != expected_compute_cycles / group_count)
            $fatal(1, "unexpected compute schedule for tile %0d", item);
        if (!stall) begin
            if (total_cycles != compute_cycles + result_count) $fatal(1, "unexpected drain cycles");
            if (item < 4)
                $display("PERF %0d %0d %0d %0d %0d %0d %0d %0d",
                         item, compact, start_terms, loads, first_result, compute_cycles,
                         result_count, total_cycles);
        end
    endtask

    integer load_start;
    initial begin
        $readmemh("activations.hex", features);
        $readmemh("weights.hex", weights);
        $readmemh("answers.hex", expected);
        $readmemh("shapes.hex", shapes);
        rst = 1;
        tick();
        rst = 0;
        start_valid = 1;
        tick();
        if (start_ready || out_valid || !load_ready) $fatal(1, "invalid shape accepted");
        start_valid = 0;

        for (integer item = 0; item < CASES; item = item + 1) begin
            for (integer mode = 0; mode < 2; mode = mode + 1) begin
                load_start = clocks;
                preload(item, mode != 0);
                load_start = clocks - load_start;
                if (load_start != int'(shapes[item][7:0]) + int'(start_terms))
                    $fatal(1, "unexpected loader transfer count");
                launch();
                drain_job(item, mode != 0, item >= 4, load_start);
            end
        end
        // Abort an in-flight tile and read both memories again after reset.
        preload(0, 0);
        launch();
        repeat (8) tick();
        rst = 1;
        tick();
        rst = 0;
        launch();
        drain_job(0, 0, 1, 0);
        $display("PASS %0d tiles %0d output words", CASES*2+1, checked);
        $finish;
    end
endmodule
