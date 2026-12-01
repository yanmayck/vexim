"""Prepare top-edge pin moves from two OpenROAD pin placements."""
import argparse
from pathlib import Path
import re


PIN = re.compile(r"^place_pin -pin_name \{([^{}]+)\} -layer (\w+) -location \{([-\d.]+) ([-\d.]+)\}", re.M)


def read_placement(path):
    return {name: (layer, float(x), float(y)) for name, layer, x, y in PIN.findall(path.read_text())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("spread", type=Path)
    parser.add_argument("moves", type=Path)
    parser.add_argument("--min-pitch-um", type=float, default=0.34)
    args = parser.parse_args()
    original, spread = map(read_placement, (args.original, args.spread))
    if not original or original.keys() != spread.keys():
        parser.error("the pin placements must list the same terminals")
    top = max(y for _, _, y in original.values())
    moves = {name: pos for name, pos in spread.items()
             if pos != original[name] and pos[2] == original[name][2] == top}
    positions = sorted(x for _, x, y in (original | moves).values() if y == top)
    pitch = min((b - a for a, b in zip(positions, positions[1:])), default=0)
    if not moves or pitch + 1e-6 < args.min_pitch_um:
        parser.error(f"the combined placement has no valid moves at {args.min_pitch_um:g} µm pitch")
    args.moves.write_text("".join(f"{name} {layer} {x:g} {y:g}\n" for name, (layer, x, y) in sorted(moves.items())))
    print(f"{len(moves)} top-edge pin moves, minimum pitch {pitch:.3f} µm")


if __name__ == "__main__":
    main()
