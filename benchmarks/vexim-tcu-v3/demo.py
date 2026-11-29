"""Create deterministic example graphs and matching INT8 fixtures."""
import argparse
from pathlib import Path
import random
import struct


def weights(path, rng, depth, width, sparse):
    values = bytearray(depth * width)
    for col in range(width):
        for start in range(0, depth, 4):
            lanes = list(range(start, min(depth, start + 4)))
            if sparse:
                lanes = rng.sample(lanes, min(2, len(lanes)))
            for lane in lanes:
                values[lane * width + col] = rng.choice([*range(-15, 0), *range(1, 16)]) & 255
    path.write_bytes(values)


class Example:
    def __init__(self, root, name, rows, cols, rng):
        self.root, self.name, self.rng = root, name, rng
        self.lines = [f"input x {rows} {cols} {name}-input.bin"]
        (root / f"{name}-input.bin").write_bytes(bytes(rng.randrange(-48, 49) & 255
                                                       for _ in range(rows * cols)))
        self.features = {"x": cols}

    def linear(self, src, dst, cols, mode="dense", act="identity", shift=7):
        base = f"{self.name}-{dst}"
        weights(self.root / f"{base}.weights", self.rng, self.features[src], cols, mode == "sparse24")
        bias = [self.rng.randrange(-150, 151) for _ in range(cols)]
        (self.root / f"{base}.bias").write_bytes(struct.pack(f"<{cols}i", *bias))
        self.lines.append(f"linear {src} {dst} {cols} {mode} {act} {shift} {base}.weights {base}.bias")
        self.features[dst] = cols

    def write(self, output):
        (self.root / f"{self.name}.graph").write_text("\n".join(self.lines + [f"output {output}", ""]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    root = parser.parse_args().output
    root.mkdir(parents=True, exist_ok=True)
    rng = random.Random(703127)

    comparison = Example(root, "compare", 64, 256, rng)
    comparison.linear("x", "y", 64, mode="sparse24", shift=8)
    comparison.write("y")
    dense = (root / "compare.graph").read_text().replace("sparse24", "dense")
    (root / "compare-dense.graph").write_text(dense)

    mlp = Example(root, "mlp", 45, 67, rng)
    mlp.linear("x", "hidden", 96, mode="sparse24", act="gelu")
    mlp.linear("hidden", "classifier", 19, act="relu")
    mlp.write("classifier")

    transformer = Example(root, "transformer", 36, 64, rng)
    transformer.lines.append("layernorm x norm0")
    transformer.features["norm0"] = 64
    for output in ("q", "k", "v"):
        transformer.linear("norm0", output, 64)
    transformer.lines.append("attention q k v context 4")
    transformer.features["context"] = 64
    transformer.linear("context", "projected", 64)
    transformer.lines.extend(("add x projected residual0", "layernorm residual0 norm1"))
    transformer.features["norm1"] = 64
    transformer.linear("norm1", "hidden", 128, mode="sparse24", act="gelu")
    transformer.linear("hidden", "ffn", 64, mode="sparse24")
    transformer.lines.append("add residual0 ffn y")
    transformer.write("y")

    boundary = Example(root, "bank-limit", 1, 4096, rng)
    boundary.linear("x", "y", 1, mode="sparse24", shift=10)
    boundary.write("y")


if __name__ == "__main__":
    main()
