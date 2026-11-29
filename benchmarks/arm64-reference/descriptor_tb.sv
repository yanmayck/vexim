module descriptor_tb;
    reg [1:0] level;
    reg [63:0] entry;
    reg [47:0] va;
    wire table_desc, leaf, af;
    wire [47:0] address;

    arm64_descriptor dut (.level(level), .entry(entry), .va(va),
                          .table_desc(table_desc), .leaf(leaf), .af(af), .address(address));

    initial begin
        for (int walk_level = 0; walk_level < 4; walk_level++) begin
            for (int kind = 0; kind < 4; kind++) begin
                for (int i = 0; i < 64; i++) begin
                    reg is_table, is_leaf;
                    reg [47:0] mask, expected;
                    level = 2'(walk_level);
                    entry = {$random, $random};
                    entry[1:0] = 2'(kind);
                    va = 48'({$random, $random});
                    is_table = kind == 3 && walk_level < 3;
                    is_leaf = (kind == 3 && walk_level == 3) ||
                              (kind == 1 && (walk_level == 1 || walk_level == 2));
                    case (walk_level)
                        1: mask = (48'h1 << 30) - 1;
                        2: mask = (48'h1 << 21) - 1;
                        default: mask = (48'h1 << 12) - 1;
                    endcase
                    expected = is_table ? entry[47:0] & 48'hfffffffff000 :
                               is_leaf ? (entry[47:0] & ~mask) | (va & mask) : 48'd0;
                    #1;
                    if ({table_desc, leaf, af, address} !==
                        {is_table, is_leaf, (is_leaf && entry[10]), expected})
                        $fatal(1, "descriptor mismatch at level %0d kind %0d", level, kind);
                end
            end
        end
        $display("PASS: 1024 descriptor decode cases");
        $finish;
    end
endmodule
