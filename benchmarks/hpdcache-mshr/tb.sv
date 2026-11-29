module tb #(
    parameter int SETS = 1,
    parameter int WAYS = 4
);
    import hpdcache_pkg::*;

    function automatic hpdcache_cfg_t config_for_test();
        hpdcache_user_cfg_t cfg = '0;
        cfg.paWidth = 56;
        cfg.wordWidth = 64;
        cfg.sets = 256;
        cfg.ways = 8;
        cfg.clWords = 2;
        cfg.reqWords = 1;
        cfg.reqTransIdWidth = 4;
        cfg.reqSrcIdWidth = 3;
        cfg.mshrSets = SETS;
        cfg.mshrWays = WAYS;
        cfg.mshrUseRegbank = SETS == 1;
        cfg.mshrRamByteEnable = 1;
        cfg.mshrWaysPerRamWord = WAYS;
        cfg.mshrSetsPerRam = SETS;
        cfg.cbufEntries = 7;
        cfg.wbufWords = 1;
        cfg.wbufDirEntries = 1;
        cfg.wbufDataEntries = 1;
        cfg.accessWords = 1;
        return hpdcacheBuildConfig(cfg);
    endfunction

    localparam hpdcache_cfg_t CFG = config_for_test();
    typedef logic [CFG.nlineWidth-1:0] line_t;
    typedef logic [CFG.tagWidth-1:0] tag_t;
    typedef logic [CFG.setWidth-1:0] cache_set_t;
    typedef logic [CFG.mshrSetWidth-1:0] mset_t;
    typedef logic [CFG.mshrWayWidth-1:0] mway_t;
    typedef logic [CFG.wayIndexWidth-1:0] cache_way_t;
    typedef logic [3:0] tid_t;
    typedef logic [2:0] sid_t;
    typedef logic [2:0] cbuf_t;
    typedef struct packed {
        tid_t tid;
        sid_t sid;
        cache_set_t cache_set;
        cache_way_t way;
        tag_t tag;
        logic word_idx, need_rsp, prefetch, wback, dirty;
        cbuf_t buffer_id;
    } refill_t;

    logic clk, rst_n, check, alloc, ack;
    cache_set_t query_set;
    tag_t query_tag;
    line_t line;
    mset_t read_set;
    mway_t read_way;
    refill_t pending_request;
    wire [1:0] empty, full, hit, alloc_full;
    wire mway_t alloc_way [2];
    wire refill_t refill [2];

    `define DUT_PARAMS \
        .HPDcacheCfg(CFG), .hpdcache_nline_t(line_t), .hpdcache_tag_t(tag_t), \
        .hpdcache_set_t(cache_set_t), .hpdcache_word_t(logic), .hpdcache_way_t(cache_way_t), \
        .hpdcache_req_tid_t(tid_t), .hpdcache_req_sid_t(sid_t), \
        .mshr_way_t(mway_t), .mshr_set_t(mset_t), .cbuf_id_t(cbuf_t)

    `define DUT_PORTS(I) \
        .clk_i(clk), .rst_ni(rst_n), .empty_o(empty[I]), .full_o(full[I]), \
        .check_i(check), .check_set_i(query_set), .check_tag_i(query_tag), .hit_o(hit[I]), \
        .alloc_i(alloc), .alloc_cs_i(alloc), .alloc_nline_i(line), \
        .alloc_req_id_i(pending_request.tid), .alloc_src_id_i(pending_request.sid), \
        .alloc_word_i(pending_request.word_idx), .alloc_victim_way_i(pending_request.way), \
        .alloc_need_rsp_i(pending_request.need_rsp), .alloc_is_prefetch_i(pending_request.prefetch), \
        .alloc_wback_i(pending_request.wback), .alloc_dirty_i(pending_request.dirty), \
        .alloc_cbuf_id_i(pending_request.buffer_id), .alloc_full_o(alloc_full[I]), .alloc_way_o(alloc_way[I]), \
        .ack_i(ack), .ack_cs_i(ack), .ack_set_i(read_set), .ack_way_i(read_way), \
        .ack_req_id_o(refill[I].tid), .ack_src_id_o(refill[I].sid), .ack_cache_set_o(refill[I].cache_set), \
        .ack_cache_way_o(refill[I].way), .ack_cache_tag_o(refill[I].tag), .ack_word_o(refill[I].word_idx), \
        .ack_need_rsp_o(refill[I].need_rsp), .ack_is_prefetch_o(refill[I].prefetch), \
        .ack_wback_o(refill[I].wback), .ack_dirty_o(refill[I].dirty), .ack_cbuf_id_o(refill[I].buffer_id)

    hpdcache_mshr #(`DUT_PARAMS) reference_dut (`DUT_PORTS(0));
    hpdcache_mshr_vexim #(`DUT_PARAMS) generated_dut (`DUT_PORTS(1));

    int cycles, outstanding, peak;
    int due [SETS][WAYS];
    refill_t expected [SETS][WAYS];

    task automatic tick;
        #2;
        clk = 1;
        #2;
        if ({empty[0], full[0], hit[0], alloc_full[0], alloc_way[0]} !==
            {empty[1], full[1], hit[1], alloc_full[1], alloc_way[1]})
            $fatal(1, "MSHR variant mismatch at cycle %0d", cycles);
        if (ack && refill[0] !== refill[1])
            $fatal(1, "Refill payload mismatch at cycle %0d", cycles);
        clk = 0;
        #1;
        cycles++;
    endtask

    task automatic probe(input line_t address, input bit expect_hit, expect_full);
        check = 1;
        query_tag = tag_t'(address >> CFG.setWidth);
        query_set = cache_set_t'(address);
        tick();
        check = 0;
        if (hit[0] !== expect_hit || alloc_full[0] !== expect_full)
            $fatal(1, "Unexpected probe for %h, hit=%b full=%b", address, hit[0], alloc_full[0]);
    endtask

    function automatic int first_free(input int cache_bank);
        for (int w = 0; w < WAYS; w++)
            if (due[cache_bank][w] == 0) return w;
        return -1;
    endfunction

    task automatic allocate(input line_t address, input int bank, way, sequence_id);
        line = address;
        pending_request = refill_t'(64'hbe62d71cfbad9471) ^
                          refill_t'(64'(sequence_id) * 64'h513724bf);
        pending_request.tag = tag_t'(address >> CFG.setWidth);
        pending_request.cache_set = cache_set_t'(address);
        #1;
        if (int'(alloc_way[0]) != way || int'(alloc_way[1]) != way)
            $fatal(1, "Wrong allocation way for bank %0d", bank);
        expected[bank][way] = pending_request;
        alloc = 1;
        tick();
        alloc = 0;
        due[bank][way] = cycles + 24 + ((sequence_id * 7) % 9);
        outstanding++;
        if (outstanding > peak) peak = outstanding;
    endtask

    task automatic complete(input int bank, way);
        read_set = mset_t'(bank);
        read_way = mway_t'(way);
        // Cache-set metadata is sampled from the still-allocated entry.
        #1;
        if (refill[0].cache_set !== expected[bank][way].cache_set)
            $fatal(1, "Wrong cache set at acknowledgement");
        ack = 1;
        tick();
        ack = 0;
        if (refill[0] !== expected[bank][way])
            $fatal(1, "Corrupt metadata at acknowledgement");
        due[bank][way] = 0;
        outstanding--;
    endtask

    task automatic workload(input string label_name, input bit dependent, same_bank);
        int issued, completed, start;
        line_t address;
        int bank, way, ready_bank, ready_way;
        issued = 0;
        completed = 0;
        start = cycles;
        peak = 0;
        while (completed < 256) begin
            if (cycles - start > 30000) $fatal(1, "timeout");
            ready_bank = -1;
            ready_way = -1;
            for (int s = 0; s < SETS; s++) begin
                for (int w = 0; w < WAYS; w++) begin
                    if (due[s][w] != 0 && due[s][w] <= cycles) begin
                        ready_bank = s;
                        ready_way = w;
                    end
                end
            end
            address = line_t'({44'((64'h80000000000 + 64'(issued)*173) ^ 64'(issued)), 8'(issued * (same_bank ? 8 : 73))});
            bank = int'(address[7:0]) & (SETS - 1);
            way = first_free(bank);
            if (ready_bank >= 0) begin
                complete(ready_bank, ready_way);
                completed++;
            end else if (issued < 256 && way >= 0 && (!dependent || outstanding == 0)) begin
                probe(address, 0, 0);
                allocate(address, bank, way, issued);
                probe(address, 1, first_free(bank) < 0);
                // Same tag in a different cache set mapped to the same MSHR bank.
                probe(address ^ line_t'(SETS), 0, first_free(bank) < 0);
                issued++;
            end else begin
                tick();
            end
        end
        if (empty !== 2'b11 || outstanding != 0 || issued != 256)
            $fatal(1, "Queue did not drain");
        $display("WORKLOAD %s %0d %0d %0d", label_name, cycles - start, completed, peak);
    endtask

    initial begin
        clk = 0;
        rst_n = 0;
        for (int i = 0; i < 2; i++) tick();
        rst_n = 1;
        workload("dependent", 1, 0);
        workload("independent", 0, 0);
        workload("bank_conflict", 0, 1);
        $display("PASS");
        $finish;
    end
endmodule
