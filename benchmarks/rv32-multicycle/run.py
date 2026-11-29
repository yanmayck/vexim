"""Compare verified RV32 slice widths on the iCEBreaker FPGA."""
import argparse
import json
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
TOP = "rv32_multicycle"


def run(directory, label, *command):
    log = directory / f"{label}.log"
    with log.open("w") as stream:
        status = subprocess.run(command, cwd=directory, stdout=stream, stderr=subprocess.STDOUT)
    if status.returncode:
        raise RuntimeError(f"{label} exited {status.returncode}. See {log}")
    return log.read_text()


def synthesize(directory, top, width, name, sources):
    run(directory, name, "yosys", "-Q", "-p",
        f"read_verilog -sv {sources}; chparam -set WIDTH {width} {top}; "
        f"synth_ice40 -top {top}; check -assert; write_json {name}.json")


def simulate(directory, label, options, sources):
    binary = f"{label}.sim"
    run(directory, f"{label}-compile", "iverilog", "-g2012", "-s", "differential",
        *options, "-o", binary, *sources, str(HERE.parent / "rv32" / "reference.sv"),
        str(HERE / "differential.sv"))
    test = run(directory, label, "vvp", binary)
    workload = re.search(r"^WORKLOAD cycles=(\d+) instructions=(\d+)$", test, re.MULTILINE)
    if not workload or "PASS" not in test.splitlines():
        raise RuntimeError(f"Missing successful differential trace in {directory / (label + '.log')}")
    return tuple(map(int, workload.groups()))


def benchmark(output, compiler, width, simulate_only):
    directory = output / f"width-{width}"
    directory.mkdir(parents=True, exist_ok=True)
    parts = 32 // width
    overrides = {"WIDTH": width, "ADDR": (32 * parts - 1).bit_length(),
                 "DEPTH": 32 * parts, "WIDE": width + 2, "PACKED": width + 1,
                 "MASK": (1 << width) - 1}
    options = [arg for key, value in overrides.items() for arg in ("--param", f"{key}={value}")]
    run(directory, "vexim", compiler, "build", str(HERE / "datapath.vxm"), *options,
        "-o", "slice.sv")
    cycles, instructions = simulate(directory, "simulation", [f"-Pdifferential.WIDTH={width}"],
                                    ["slice.sv", str(HERE / "core.sv")])
    result = {"width": width, "instructions": instructions, "cycles": cycles, "cpi": cycles / instructions}
    if simulate_only:
        return result

    for name in ("core.sv", "harness.sv", "timing.pcf"):
        shutil.copyfile(HERE / name, directory / name)
    run(directory, "elaboration", "yosys", "-Q", "-p",
        f"read_verilog -sv slice.sv core.sv; hierarchy -check -top {TOP} "
        f"-chparam WIDTH {width}; proc; opt_clean; write_verilog -noattr rtl.sv")
    if simulate(directory, "exported-simulation", ["-DRV32_ELABORATED"], ["rtl.sv"]) != (cycles, instructions):
        raise RuntimeError(f"Exported RTL changed workload timing for width {width}")
    synthesize(directory, TOP, width, "core", "slice.sv core.sv")
    cells = json.loads((directory / "core.json").read_text())["modules"][TOP]["cells"]
    counts = Counter(cell["type"] for cell in cells.values())
    synthesize(directory, "harness", width, "harness", "slice.sv core.sv harness.sv")

    seeds = []
    for seed in range(1, 6):
        report = f"seed-{seed}.json"
        run(directory, f"seed-{seed}", "nextpnr-ice40", "--up5k", "--package", "sg48",
            "--pcf", "timing.pcf", "--freq", "12", "--seed", str(seed), "--timing-allow-fail",
            "--json", "harness.json", "--report", report)
        timing = json.loads((directory / report).read_text())
        clock, = timing["fmax"].values()
        seeds.append({"seed": seed, "fmax_mhz": clock["achieved"],
                      "packed_lc": timing["utilization"]["ICESTORM_LC"]["used"]})

    fmax = median(seed["fmax_mhz"] for seed in seeds)
    result.update(lut4=counts["SB_LUT4"],
                  flip_flops=sum(n for cell, n in counts.items() if cell.startswith("SB_DFF")),
                  ram4k=sum(n for cell, n in counts.items() if cell.startswith("SB_RAM40_4K")),
                  fmax_mhz=fmax, time_12mhz_us=cycles / 12,
                  time_at_median_fmax_us=cycles / fmax, routing=seeds)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", default="veximc")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-ram4k", type=int, default=1)
    parser.add_argument("--max-lut4", type=int)
    parser.add_argument("--simulate-only", action="store_true")
    args = parser.parse_args()
    compiler = shutil.which(args.compiler)
    if compiler is None:
        parser.error(f"compiler not found: {args.compiler}")
    if args.max_ram4k < 0 or (args.max_lut4 is not None and args.max_lut4 < 0):
        parser.error("resource budgets must be nonnegative")
    output = args.output.resolve()
    variants = [benchmark(output, str(Path(compiler).absolute()), width, args.simulate_only)
                for width in (2, 4, 8)]
    report = {"variants": variants}
    if not args.simulate_only:
        metrics = ("lut4", "flip_flops", "ram4k", "time_at_median_fmax_us")
        frontier = []
        for variant in variants:
            costs = tuple(variant[key] for key in metrics)
            dominated = any(
                all(other[key] <= cost for key, cost in zip(metrics, costs))
                and any(other[key] < cost for key, cost in zip(metrics, costs))
                for other in variants
            )
            if not dominated:
                frontier.append(variant["width"])
        eligible = [v for v in variants if v["ram4k"] <= args.max_ram4k
                    and (args.max_lut4 is None or v["lut4"] <= args.max_lut4)
                    and all(seed["fmax_mhz"] >= 12 for seed in v["routing"])]
        winner = min(eligible, key=lambda v: (v["cycles"], v["time_at_median_fmax_us"]), default=None)
        report.update(pareto_widths=frontier, selected_width=winner["width"] if winner else None,
                      selected_rtl=f"width-{winner['width']}/rtl.sv" if winner else None)
    rendered = json.dumps(report, indent=2) + "\n"
    (output / "results.json").write_text(rendered)
    print(rendered, end="")


if __name__ == "__main__":
    main()
