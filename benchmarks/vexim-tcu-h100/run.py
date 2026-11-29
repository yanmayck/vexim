"""Generate Vexim, verify PMU and results with Verilator, and map the ECP5."""
import argparse
import concurrent.futures
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from ecp5_route import route_seed

MEASURED_SEEDS = (2, 3, 4, 5, 6)
WIRELENGTH_SEEDS = {3}


def command(output, name, args, timeout=None):
    log = output / f"{name}.log"
    with log.open("w") as stream:
        result = subprocess.run(args, cwd=output, stdout=stream, stderr=subprocess.STDOUT,
                                timeout=timeout)
    if result.returncode != 0:
        raise RuntimeError(f"{shlex.join(map(str, args))} failed with {result.returncode}. See {log}")


def generate(output, compiler, hard_rows):
    command(output, "generate", [sys.executable, HERE / "generate.py", output,
                                 "--hard-rows", str(hard_rows)])
    for path in sorted(output.glob("vexim_*.vex")):
        command(output, path.stem, [compiler, "build", path.name, "-o", path.with_suffix(".sv").name])
    shutil.copyfile(HERE / "harness.sv", output / "harness.sv")


def simulate(output, jobs):
    command(output, "verilator-build", ["verilator", "--cc", "--exe", "--build", "-j", str(jobs),
            "-Wno-fatal", "--top-module", "vexim_tcu_top", "vexim_tcu_top.sv", HERE / "tb.cpp"])
    command(output, "simulation", ["./obj_dir/Vvexim_tcu_top"])
    print((output / "simulation.log").read_text(), end="", flush=True)


def synthesize(output, harness):
    inputs, top, netlist = ("vexim_tcu_top.sv harness.sv", "timing_top", "timing.json") if harness else (
        "vexim_tcu_top.sv", "vexim_tcu_top", "mapped.json")
    command(output, "synthesis-timing" if harness else "synthesis", ["yosys", "-Q", "-p",
            f"read_verilog -sv {inputs}; synth_ecp5 -top {top}; check -assert; stat; write_json {netlist}"])


def route_one(output, seed, untimed):
    prefix = f"tcu-seed-{seed}"
    mode = output / f"{prefix}.mode"
    if not untimed:
        result = route_seed(output, output / "timing.json", "tcu", seed, timeout=3600)
        mode.write_text("timing-driven\n")
        return result
    command(output, prefix, ["nextpnr-ecp5", "--85k", "--package", "CABGA381", "--speed", "6",
            "--router", "router2", "--no-tmdriv", "--json", "timing.json", "--freq", "75",
            "--lpf-allow-unconstrained", "--timing-allow-fail", "--seed", str(seed),
            "--report", f"{prefix}.json", "--textcfg", f"{prefix}.config"], timeout=3600)
    (clock,) = json.loads((output / f"{prefix}.json").read_text())["fmax"].values()
    mode.write_text("wirelength fallback\n")
    return {"seed": seed, "fmax_mhz": clock["achieved"]}


def route(output, jobs, seeds, untimed):
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        results = pool.map(lambda seed: route_one(output, seed, untimed or seed in WIRELENGTH_SEEDS),
                           seeds)
        for seed in results:
            print(f"Seed {seed['seed']}: {seed['fmax_mhz']:.2f} MHz", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--compiler", default="veximc")
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--seed", type=int, choices=range(1, 7), action="append",
                        help="Reroute individual seeds with --phase route")
    parser.add_argument("--untimed-placement", action="store_true",
                        help="Retry with nextpnr's timing-driven search disabled")
    parser.add_argument("--hard-rows", type=int, choices=range(8), default=7)
    parser.add_argument("--phase", choices=("all", "generate", "simulate", "map", "route", "report"),
                        default="all")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    if args.seed and (args.phase != "route" or len(set(args.seed)) != len(args.seed)):
        parser.error("select distinct seeds only with --phase route")
    if args.untimed_placement and args.phase != "route":
        parser.error("--untimed-placement is only available with --phase route")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if args.phase in ("all", "generate"):
        compiler = shutil.which(args.compiler)
        if not compiler:
            parser.error(f"compiler not found: {args.compiler}")
        generate(output, str(Path(compiler).absolute()), args.hard_rows)
    if args.phase in ("all", "simulate"):
        simulate(output, args.jobs)
    if args.phase in ("all", "map"):
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(2, args.jobs)) as pool:
            list(pool.map(lambda harness: synthesize(output, harness), (False, True)))
    if args.phase in ("all", "route"):
        route(output, args.jobs, args.seed or MEASURED_SEEDS, args.untimed_placement)
    if args.phase in ("all", "report"):
        subprocess.run([sys.executable, HERE / "benchmark_vs_h100.py", output], check=True)


if __name__ == "__main__":
    main()
