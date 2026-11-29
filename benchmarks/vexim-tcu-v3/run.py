"""Compile and simulate the v3 mesh. Cycle counts come from Verilator handshakes."""
import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
FIELDS = ("rtl_cycles", "mac_cycles", "prefetch_overlap_cycles", "external_read_bytes", "noc_forward_bytes",
          "replicated_read_baseline_bytes", "external_write_bytes", "dense_equivalent_ops",
          "executed_mac_ops", "host_stages", "verified_int8_values")
STAGE_FIELDS = ("m", "n", "k", "sparse24", "frames", "cycles", "mac_cycles",
                "prefetch_overlap_cycles", "read_beats", "forwarded_beats", "write_beats")


def logged(command, log, **kwargs):
    with log.open("w") as stream:
        subprocess.run(command, check=True, stdout=stream, stderr=subprocess.STDOUT, **kwargs)


def build_simulator(output, args):
    subprocess.run([sys.executable, HERE / "generate.py", output], check=True)
    if args.image:
        container = ["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
                     "-v", f"{REPO}:/repo:ro", "-v", f"{output}:/out", "-w", "/out", args.image]
        runtime = Path("/out")
        sources = Path("/repo/benchmarks/vexim-tcu-v3")
    else:
        container = []
        runtime = output
        sources = HERE
    mac = runtime / "vexim_tcu_v3_mac"
    logged([*container, args.compiler, "build", mac.with_suffix(".vex"),
            "-o", mac.with_suffix(".sv")], output / "vexim-build.log", cwd=output)
    obj = runtime / "obj_dir"
    memory_args = []
    if args.asap7_macros:
        benchmark_dir = sources.parent
        memory_args = ["-DTCU_ASAP7_SRAM",
                       benchmark_dir / "vexim-tcu-asic-v2/asic-flow/fakeram_model.sv"]
    logged([*container, "verilator", "--cc", "--exe", "--build", "-j", str(args.jobs),
            "-Wno-fatal", "--top-module", "vexim_tcu_v3", "--Mdir", obj, f"-I{runtime}",
            *memory_args, mac.with_suffix(".sv"), sources / "mesh.sv", sources / "simulate.cpp"],
           output / "verilator-build.log", cwd=output)
    return container, runtime, obj / "Vvexim_tcu_v3"


def measurements(path, mhz, watts):
    lines = path.read_text().splitlines()
    if not lines or lines[-1] != "PASS":
        raise ValueError(f"simulation failed, see {path}")
    stages = [dict(zip(STAGE_FIELDS, map(int, line.split()[1:]), strict=True))
              for line in lines if line.startswith("LINEAR ")]
    counters = next(line.split()[1:] for line in lines if line.startswith("TOTAL "))
    result = dict(zip(FIELDS, map(int, counters), strict=True))
    cycles = result["rtl_cycles"]
    if cycles:
        ops_per_cycle = result["dense_equivalent_ops"] / cycles
        result["dense_equivalent_ops_per_cycle"] = ops_per_cycle
        result["physical_mac_utilization"] = result["executed_mac_ops"] / (cycles * 2048)
        if mhz is not None:
            result["assumed_clock_mhz"] = mhz
            result["rtl_latency_us_at_assumed_clock"] = cycles / mhz
            result["dense_equivalent_tops_at_assumed_clock"] = ops_per_cycle * mhz / 1e6
            if watts is not None:
                result["provided_power_w"] = watts
                result["dense_equivalent_tops_per_provided_watt"] = (
                    result["dense_equivalent_tops_at_assumed_clock"] / watts)
    return {"counters": result, "linear_stages": stages}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    model = parser.add_mutually_exclusive_group()
    model.add_argument("--graph", action="append", type=Path)
    model.add_argument("--onnx", type=Path)
    parser.add_argument("--input", type=Path, help="signed INT8 row-major input for --onnx")
    parser.add_argument("--cargo", default="cargo")
    parser.add_argument("--compiler", default="veximc")
    parser.add_argument("--image", help="Docker image with veximc, Verilator and a C++ compiler")
    parser.add_argument("--asap7-macros", action="store_true", help="use the predictive SRAM cycle model")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--mhz", type=float, help="assumed v3 clock for normalized time and TOPS")
    parser.add_argument("--power-watts", type=float, help="explicit power input for a modeled TOPS/W")
    args = parser.parse_args()
    if bool(args.onnx) != bool(args.input):
        parser.error("--onnx and --input must be supplied together")
    if args.jobs < 1 or any(v is not None and (not math.isfinite(v) or v <= 0)
                            for v in (args.mhz, args.power_watts)):
        parser.error("jobs, clock and power must be positive")
    if args.power_watts is not None and args.mhz is None:
        parser.error("--power-watts requires --mhz")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)

    if args.onnx:
        import onnx
        from import_onnx import import_graph

        graphs = [import_graph(onnx.load(args.onnx, load_external_data=False),
                               args.input, output / "model")]
    elif args.graph:
        graphs = args.graph
    else:
        demo = output / "demo"
        subprocess.run([sys.executable, HERE / "demo.py", demo], check=True)
        graphs = sorted(demo.glob("*.graph"))
    if len({graph.stem for graph in graphs}) != len(graphs):
        parser.error("each graph needs a distinct filename stem")

    env = dict(os.environ, CARGO_TARGET_DIR=str(output / "cargo"))
    cargo = Path(args.cargo)
    if cargo.is_absolute():
        env["PATH"] = str(cargo.parent) + os.pathsep + env.get("PATH", "")
    logged([args.cargo, "build", "--release", "--locked", "--offline", "--manifest-path",
            HERE / "compiler/Cargo.toml"], output / "cargo-build.log", env=env)
    container, runtime, simulator = build_simulator(output, args)
    results = {}
    for graph in graphs:
        name = graph.stem
        subprocess.run([output / "cargo/release/vexim-nn", graph, output / f"{name}.vxn"], check=True)
        log = output / f"{name}.log"
        logged([*container, simulator, runtime / f"{name}.vxn", runtime / f"{name}.csv"], log)
        results[name] = measurements(log, args.mhz, args.power_watts)
        print(f"{name}  {results[name]['counters']}")
    (output / "results.json").write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
