module baseline_probe (
    input wire valid,
    input wire [43:0] stored_tag, query_tag,
    input wire [7:0] stored_set, query_set,
    output wire hit
);
    assign hit = valid && (stored_tag == query_tag) && (stored_set == query_set);
endmodule

module vexim_probe (
    input wire valid,
    input wire [43:0] stored_tag, query_tag,
    input wire [7:0] stored_set, query_set,
    output wire hit
);
    vexim_mshr_probe probe (
        .valid(valid), .stored_line(64'({stored_tag, stored_set})),
        .query_line(64'({query_tag, query_set})), .hit(hit)
    );
endmodule

module prove_probe (
    input wire valid,
    input wire [43:0] stored_tag, query_tag,
    input wire [7:0] stored_set, query_set,
    output wire equivalent
);
    wire baseline, generated;
    baseline_probe reference_dut (valid, stored_tag, query_tag, stored_set, query_set, baseline);
    vexim_probe generated_dut (valid, stored_tag, query_tag, stored_set, query_set, generated);
    assign equivalent = baseline == generated;
endmodule
