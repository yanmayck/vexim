module tb #(
    parameter integer CASES = 4
);
    reg clk = 0;
    reg rst = 0;
    reg load_valid = 0;
    wire load_ready;
    reg [5:0] load_index = 0;
    reg [7:0] load_value = 0;
    reg start_valid = 0;
    wire start_ready;
    reg step_valid = 0;
    wire step_ready;
    reg [5:0] step_index = 0;
    reg [63:0] step_weights = 0;
    reg step_use = 0;
    reg step_last = 0;
    wire result_valid;
    reg result_ready = 0;
    wire [255:0] result;

    reg [7:0] features [0:CASES*64-1];
    reg [63:0] weights [0:CASES*64-1];
    reg [255:0] answers [0:CASES-1];
    integer clocks = 0;

    ai_gemv dut (.*);

    task tick;
        #5 clk = 1;
        #5 clk = 0;
        clocks = clocks + 1;
        #1;
    endtask

    task load_features(input integer item);
        for (integer k = 0; k < 64; k = k + 1) begin
            load_index = k;
            load_value = features[item*64+k];
            load_valid = 1;
            // An activation-store handshake has priority over a start.
            start_valid = 1;
            #1;
            if (!load_ready || start_ready) $fatal(1, "load/start arbitration");
            tick();
        end
        load_valid = 0;
        start_valid = 0;
    endtask

    task send_step(input integer k, input reg [63:0] w, input reg used, input reg last);
        step_valid = 1;
        step_index = k;
        step_weights = w;
        step_use = used;
        step_last = last;
        #1;
        if (!step_ready) $fatal(1, "unexpected input backpressure");
        tick();
        step_valid = 0;
        if (last && step_ready) $fatal(1, "input accepted following last marker");
    endtask

    task run_tile(input integer item, input bit sparse, input bit bubble);
        integer last_term;
        integer accepted;
        integer started_at;
        integer elapsed;
        last_term = sparse ? -1 : 63;
        accepted = 0;
        if (sparse)
            for (integer k = 0; k < 64; k = k + 1)
                if (weights[item*64+k] != 64'b0) last_term = k;

        start_valid = 1;
        #1;
        if (!start_ready) $fatal(1, "unexpected start backpressure");
        tick();
        start_valid = 0;
        started_at = clocks;

        if (last_term < 0) begin
            send_step(0, 0, 0, 1);
            accepted = 1;
        end else begin
            for (integer k = 0; k <= last_term; k = k + 1) begin
                if (!sparse || weights[item*64+k] != 64'b0) begin
                    if (bubble && (k % 5 == 2 || k % 7 == 3)) tick();
                    send_step(k, weights[item*64+k], 1, k == last_term);
                    accepted = accepted + 1;
                    if (result_valid) $fatal(1, "result before pipeline drains");
                end
            end
        end

        while (!result_valid && clocks - started_at < 256) tick();
        elapsed = clocks - started_at;
        if (!result_valid || result !== answers[item])
            $fatal(1, "case %0d sparse=%0d got %h expected %h", item, sparse, result, answers[item]);
        if (!bubble && elapsed != accepted + 2)
            $fatal(1, "case %0d sparse=%0d cycles=%0d tokens=%0d", item, sparse, elapsed, accepted);
        if (!bubble && item < 4)
            $display("tile %0d %0d %0d %0d", item, sparse, accepted, elapsed);

        repeat (4) begin
            if (!result_valid || result !== answers[item] || start_ready || load_ready || step_ready)
                $fatal(1, "unstable output under backpressure");
            tick();
        end
        result_ready = 1;
        tick();
        result_ready = 0;
        if (result_valid || !load_ready) $fatal(1, "result release failed");
    endtask

    initial begin
        $readmemh("features.hex", features);
        $readmemh("weights.hex", weights);
        $readmemh("answers.hex", answers);
        rst = 1;
        tick();
        rst = 0;
        for (integer item = 0; item < CASES; item = item + 1) begin
            load_features(item);
            run_tile(item, 0, item >= 4);
            run_tile(item, 1, item >= 4);
        end

        // Reset an in-flight, unterminated tile, then restart using saved activations.
        start_valid = 1;
        tick();
        start_valid = 0;
        send_step(0, 64'h8080808080808080, 1, 0);
        rst = 1;
        tick();
        rst = 0;
        #1;
        if (!start_ready || result_valid || step_ready) $fatal(1, "in-flight reset failed");
        run_tile(CASES-1, 1, 1);
        $display("PASS %0d tiles %0d output words", CASES*2+1, (CASES*2+1)*8);
        $finish;
    end
endmodule
