"""Bind the eight Vexim memory halves to characterized single-port macros."""
import argparse
from pathlib import Path
import re

ASAP = "fakeram_2048x128"
SKY = "sky130_sram_2kbyte_1rw1r_32x512_8"


def wrapper(platform):
    asap = platform == "asap7"
    aw = 11 if asap else 9
    banks = 1 << (12 - aw)
    code = ["""module tcu_sram128 (
    input wire clk, wr, rd,
    input wire [11:0] address,
    input wire [127:0] din,
    output wire [127:0] dout
);""", f"  reg [{11-aw}:0] selected;",
        f"  always @(posedge clk) if (rd) selected <= address[11:{aw}];",
        f"  wire [127:0] words [0:{banks-1}];"]
    for bank in range(banks):
        code.append(f"  wire sel_{bank} = (rd | wr) && address[11:{aw}] == {12-aw}'d{bank};")
        address = f"address[{aw-1}:0]"
        if asap:
            code.append(f"  {ASAP} ram_{bank} (.clk(clk), .ce_in(sel_{bank}), .we_in(wr), "
                        f".addr_in({address}), .wd_in(din), .rd_out(words[{bank}]));")
        else:
            for part in range(4):
                stripe = f"[{part*32+31}:{part*32}]"
                code.extend((f"  {SKY}", "`ifdef TCU_SKY_MODEL", "    #(.VERBOSE(0))", "`endif"))
                code.append(f"    ram_{bank}_{part} (.clk0(clk), .csb0(~sel_{bank}), "
                            f".web0(~wr), .wmask0(4'b1111), .addr0({address}), .din0(din{stripe}), "
                            f".dout0(words[{bank}]{stripe}), .clk1(1'b0), .csb1(1'b1), "
                            ".addr1(9'b0), .dout1());")
    return "\n".join(code + ["  assign dout = words[selected];", "endmodule", ""])


def bind(source, platform):
    for kind in "ab":
        for bank in (0, 1):
            words = {}
            for half in ("lo", "hi"):
                name = f"sram_{kind}{bank}_{half}"
                write = (rf"  logic \[63:0\] \\{name} \[0:4095\];\n"
                         rf"  // Vexim line \d+\n"
                         rf"  always_ff @\(posedge \\clk \) begin\n"
                         rf"    if \((\\\w+) \) \\{name} \[(\\\w+) \] <= (\\\w+) ;\n"
                         r"  end\n")
                read = rf"  always_ff @\(posedge \\clk \) (\\\w+) <= \\{name} \[(\\\w+) \];\n"
                w, r = re.search(write, source), re.search(read, source)
                if not w or not r or w[2] != r[2]:
                    raise ValueError(f"Expected a single-port Vexim array for {name}")
                words[half] = (w, r)
            low, low_read = words["lo"]
            high, high_read = words["hi"]
            if low.group(1, 2) != high.group(1, 2):
                raise ValueError("SRAM halves need common enable and address")
            select = f"(\\issue_read  && \\compute_bank  == 1'b{bank})"
            instance = (f"  tcu_sram128 sram_{kind}{bank} (.clk(\\clk ), .wr({low[1]} ), "
                        f".rd({select}), .address({low[2]} ), .din({{{high[3]} , {low[3]} }}), "
                        f".dout({{{high_read[1]} , {low_read[1]} }}));\n")
            source = source.replace(low[0], instance, 1).replace(high[0], "", 1)
            source = source.replace(low_read[0], "", 1).replace(high_read[0], "", 1)
    return source + "\n" + wrapper(platform)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform", choices=("asap7", "sky130hd"))
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.write_text(bind(args.source.read_text(), args.platform))
