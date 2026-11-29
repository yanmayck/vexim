"""Emit the Vexim MAC tile and the fixed-point GELU table."""
import argparse
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vexim-tcu-h100"))
from generate import clocked


def emit_tile(folder):
    name = "vexim_tcu_v3_mac"
    module = clocked(name)
    module.input("step_valid", 1)
    module.input("step_first", 1)
    for word in range(8):
        module.input(f"a{word}", 64)
    for word in range(2):
        module.input(f"w{word}", 64)
    module.input("selectors", 32)
    module.input("output_column", 4)

    ready = module.delay(1, "step_valid")
    first = module.delay(1, "step_first")
    selected_column = [module.eq(4, "output_column", column) for column in range(16)]
    selectors = [module.bits("selectors", column * 2 + 1, column * 2) for column in range(16)]
    def lane(word, index):
        start = index % 8 * 8
        return module.bits(word, start + 7, start)

    weights = [module.signed(lane(f"w{column // 8}", column), 8, 16) for column in range(16)]

    outputs = []
    for row in range(16):
        values = [lane(f"a{plane * 2 + row // 8}", row) for plane in range(4)]
        visible = module.const(32, 0)
        for column in range(16):
            low, high = (module.bits(selectors[column], bit, bit) for bit in range(2))
            a = module.mux(8, high, module.mux(8, low, values[3], values[2]),
                           module.mux(8, low, values[1], values[0]))
            product = module.delay(16, module.op(16, "mul", module.signed(a, 8, 16), weights[column]))
            accum = module.wire(32, f"acc_{row}_{column}")
            initial = module.mux(32, first, module.const(32, 0), accum)
            total = module.op(32, "add", initial, module.signed(product, 16, 32))
            module.hold(32, accum, ready, total)
            visible = module.op(32, "or", visible,
                                module.mux(32, selected_column[column], accum, module.const(32, 0)))
        outputs.append(visible)
    for word in range(8):
        module.output(f"sum{word}", 64, module.pack(outputs[2*word:2*word+2], 32))
    module.write(folder, name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    output = parser.parse_args().output
    output.mkdir(parents=True, exist_ok=True)
    emit_tile(output)
    with (output / "gelu_q4.svh").open("w") as table:
        for code in range(256):
            value = code if code < 128 else code - 256
            result = round(value / (1 + math.exp(-1.702 * value / 16)))
            table.write(f"8'h{code:02x}: gelu_q4 = 8'h{result & 255:02x};\n")


if __name__ == "__main__":
    main()
