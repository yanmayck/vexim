"""Verify buffer-only ECOs in flat OpenROAD Verilog netlists."""
import argparse
from pathlib import Path
import re


def read_netlist(path):
    source = path.read_text()
    instances = {}
    for cell, name, connections in re.findall(r"^[ \t]+(\w+) (\S+) \(([^;]+)\);", source, re.M):
        pins = dict(re.findall(r"\.(\w+)\(([^)]+)\)", connections))
        instances[name] = cell, pins
    if not instances:
        raise ValueError(f"No instances found in {path}")
    return instances, sorted(re.findall(r"^[ \t]*assign .*;", source, re.M))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    reference, reference_assigns = read_netlist(args.reference)
    candidate, candidate_assigns = read_netlist(args.candidate)
    if reference_assigns != candidate_assigns or reference.keys() - candidate.keys():
        raise SystemExit("The ECO changed an assignment or removed an instance.")

    aliases = {}
    buffers = candidate.keys() - reference.keys()
    for name in sorted(buffers):
        cell, pins = candidate[name]
        if not cell.startswith("BUFx") or set(pins) != {"A", "Y"} or pins["Y"] in aliases:
            raise SystemExit(f"The ECO added an unexpected instance {name} ({cell}).")
        aliases[pins["Y"]] = pins["A"]
        print(f"{name} {cell} {pins['A']} -> {pins['Y']}")
    if aliases.keys() & set(aliases.values()):
        raise SystemExit("This checker requires independent buffer branches.")

    for name, (cell, pins) in reference.items():
        new_cell, new_pins = candidate[name]
        restored = {pin: aliases.get(net, net) for pin, net in new_pins.items()}
        if cell != new_cell or pins != restored:
            raise SystemExit(f"The ECO changed the connectivity or master of {name}.")
    print(f"Matched {len(reference)} original instances after removing {len(buffers)} noninverting buffers.")


if __name__ == "__main__":
    main()
