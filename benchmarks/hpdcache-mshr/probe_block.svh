    // This generated integration keeps the upstream RAM and its timing.
    wire [HPDcacheCfg.u.mshrWays-1:0] vexim_hit_way;
    for (genvar w = 0; w < HPDcacheCfg.u.mshrWays; w++) begin : gen_vexim_probe
        hpdcache_set_t stored_set;
        logic valid;
        if (HPDcacheCfg.u.mshrSets == 1) begin : gen_single_set
            assign stored_set = mshr_cache_set_q[w];
            assign valid = mshr_valid_q[w];
        end else begin : gen_multiple_sets
            assign stored_set = mshr_cache_set_q[w*HPDcacheCfg.u.mshrSets + hpdcache_uint32'(check_set_st1)];
            assign valid = mshr_valid_q[w*HPDcacheCfg.u.mshrSets + hpdcache_uint32'(check_set_st1)];
        end
        vexim_mshr_probe probe (
            .valid(valid),
            .stored_line(64'({mshr_rentry[w].tag, stored_set})),
            .query_line(64'({check_tag_i, check_cache_set_q})),
            .hit(vexim_hit_way[w])
        );
    end
    // Preserve the two-state reduction used by the original comparator.
    bit [HPDcacheCfg.u.mshrWays-1:0] vexim_hit_bits;
    always_comb begin
        vexim_hit_bits = vexim_hit_way;
        hit_o = |vexim_hit_bits;
    end
