"""Build and compare the serialized and parallel INT8 GEMM engines."""
import argparse
import json
import random
import re
import shutil
import subprocess
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
M, N, K = 4, 8, 64
PROFILES = ("dense", "half", "quarter", "empty")


def fixtures():
    for profile, name in enumerate(PROFILES):
        a = [[((73 * k + 19 + 41 * row + 5 * row * k) & 255) - 128 for row in range(M)]
             for k in range(K)]
        b = [[((31 * col + 17 * k + 3 * k * col + 113) & 255) - 128
              if profile < 3 and k % (1 << profile) == 0 else 0 for col in range(N)]
             for k in range(K)]
        yield name, M, N, a, b
    yield "extreme_positive", M, N, [[-128] * M for _ in range(K)], [[-128] * N for _ in range(K)]
    yield "extreme_negative", M, N, [[127] * M for _ in range(K)], [[-128] * N for _ in range(K)]
    rng = random.Random(6250)
    for item in range(20):
        m = rng.randrange(1, M + 1)
        n = rng.randrange(1, N + 1)
        k_max = rng.randrange(1, K + 1)
        a = [[rng.randrange(-128, 128) for _ in range(M)] for _ in range(k_max)]
        b = [[rng.randrange(-128, 128) for _ in range(N)] if rng.random() < 0.55 else [0] * N
             for _ in range(k_max)]
        yield f"edge_{item}", m, n, a, b


def pack(values, width):
    mask = (1 << width) - 1
    return sum((value & mask) << (index * width) for index, value in enumerate(values))


def prepare(output, cases):
    features, weights, answers, shapes = [], [], [], []
    for name, m, n, a, b in cases:
        k_max = len(a)
        features.extend(pack(row, 8) for row in a + [[0] * M] * (K - k_max))
        weights.extend(pack(row, 8) for row in b + [[0] * N] * (K - k_max))
        answers.extend(sum(left[row] * right[col] for left, right in zip(a, b)) & 0xffffffff
                       for row in range(M) for col in range(N))
        shapes.append(pack((k_max, n, m), 8))
        if name in PROFILES:
            native = bytes(v & 255 for matrix in (a, b) for row in matrix for v in row)
            (output / f"{name}.bin").write_bytes(native)
    for name, data, width in (("activations", features, 8), ("weights", weights, 16),
                              ("answers", answers, 8), ("shapes", shapes, 6)):
        (output / f"{name}.hex").write_text("".join(f"{value:0{width}x}\n" for value in data))


def run(output, label, *command, timeout=None):
    log = output / f"{label}.log"
    with log.open("w") as stream:
        result = subprocess.run(command, cwd=output, stdout=stream, stderr=subprocess.STDOUT,
                                timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"{label} exited {result.returncode}. See {log}")
    return log.read_text()


def simulate(directory, cases, lanes):
    run(directory, "iverilog", "iverilog", "-g2012", "-s", "tb", f"-Ptb.CASES={len(cases)}",
        f"-Ptb.ROW_LANES={lanes}", "-o", "tb.sim", "lane.sv", "gemm.sv", str(HERE / "tb.sv"))
    log = run(directory, "simulation", "vvp", "tb.sim", timeout=60)
    total_words = sum(m * n for _, m, n, _, _ in cases) * 2 + 32
    total_tiles = len(cases) * 2 + 1
    if f"PASS {total_tiles} tiles {total_words} output words" not in log.splitlines():
        raise RuntimeError(f"Incomplete simulation in {directory}")
    records = {}
    for match in re.finditer(r"^PERF (\d+) ([01]) (\d+) (\d+) (\d+) (\d+) (\d+) (\d+)$", log, re.M):
        idx, compact, terms, loads, first, compute, outputs, cycles = map(int, match.groups())
        profile = records.setdefault(PROFILES[idx], {})
        mode = "compact" if compact else "dense"
        profile[mode] = {"terms": terms, "load_cycles": loads, "first_result_cycles": first,
                         "compute_cycles": compute, "output_cycles": outputs,
                         "start_through_output_cycles": cycles}
    if set(records) != set(PROFILES) or any(set(modes) != {"dense", "compact"} for modes in records.values()):
        raise RuntimeError(f"Missing performance results in {directory}")
    return {"verified_tiles": total_tiles, "verified_output_words": total_words, "benchmarks": records}


def synthesize(directory, top, lanes):
    files = "lane.sv gemm.sv harness.sv"
    run(directory, f"yosys-{top}", "yosys", "-Q", "-p",
        f"read_verilog -sv {files}; chparam -set ROW_LANES {lanes} {top}; "
        f"synth_ecp5 -top {top}; check -assert; write_json {top}.json", timeout=90)
    data = json.loads((directory / f"{top}.json").read_text())
    kinds = [cell["type"] for cell in data["modules"][top]["cells"].values()]
    return {"lut4": kinds.count("LUT4"), "flip_flops": kinds.count("TRELLIS_FF"),
            "dsp": kinds.count("MULT18X18D"), "block_ram": kinds.count("DP16KD")}


def route(directory, seeds):
    clocks = []
    for seed in range(1, seeds + 1):
        label = f"route-{seed}"
        try:
            run(directory, label, "nextpnr-ecp5", "--85k", "--package", "CABGA381", "--speed", "6",
                "--seed", str(seed), "--freq", "75", "--router", "router2", "--lpf-allow-unconstrained",
                "--timing-allow-fail", "--json", "gemm_harness.json", "--report", label + ".json",
                "--textcfg", label + ".config", timeout=90)
        except subprocess.TimeoutExpired:
            clocks.append(None)
            continue
        report = json.loads((directory / f"{label}.json").read_text())
        clock, = report["fmax"].values()
        clocks.append(clock["achieved"])
    achieved = [value for value in clocks if value is not None]
    if not achieved:
        raise RuntimeError(f"No route completed in {directory}")
    return {"fmax_mhz": clocks, "median_fmax_mhz": median(achieved)}


def calculate_rates(report):
    clock = report["ecp5"]["median_fmax_mhz"]
    for modes in report["benchmarks"].values():
        for entry in modes.values():
            terms = entry["terms"]
            loads = entry["load_cycles"]
            compute = entry["compute_cycles"]
            outputs = entry["output_cycles"]
            cycles = entry["start_through_output_cycles"]
            operations = 2 * M * N * terms
            ingress_bytes = M * K + N * terms
            # Packed B records carry a 6-bit A index in addition to all weights.
            ingress_bits = ingress_bytes * 8 + 6 * terms
            combined_cycles = loads + cycles + 1  # Includes accepted start edge.
            entry.update(
                preload_ns_at_fmax=1000 * loads / clock,
                compute_ns_at_fmax=1000 * compute / clock,
                start_through_output_ns_at_fmax=1000 * cycles / clock,
                first_load_through_output_ns_at_fmax=1000 * combined_cycles / clock,
                compute_gops=operations * clock / (compute * 1000),
                preload_payload_bits=ingress_bits,
                preload_payload_gbps=ingress_bits * clock / (loads * 1000),
                stored_payload_bytes=4 * outputs,
                drained_payload_gbps=32 * outputs * clock / (outputs * 1000),
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--compiler", default="veximc")
    parser.add_argument("--seeds", type=int, default=5)
    parser.add_argument("--lanes", type=int, choices=(1, 2, 4), nargs="+", default=(1, 2, 4))
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--fixtures-only", action="store_true")
    modes.add_argument("--sim-only", action="store_true")
    args = parser.parse_args()
    if args.seeds < 1 or len(set(args.lanes)) != len(args.lanes):
        parser.error("provide a positive seed count and distinct lane counts")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    cases = list(fixtures())
    prepare(output, cases)
    if args.fixtures_only:
        return
    compiler = shutil.which(args.compiler)
    if compiler is None:
        parser.error(f"compiler not found: {args.compiler}")

    report = {"operation": "signed INT8 GEMM tile M=4, N=8, K<=64 with exact INT32 output",
              "variants": {}}
    for lanes in args.lanes:
        directory = output / f"lanes-{lanes}"
        directory.mkdir(exist_ok=True)
        for file in ("activations.hex", "weights.hex", "answers.hex", "shapes.hex"):
            shutil.copyfile(output / file, directory / file)
        for file in ("gemm.sv", "harness.sv"):
            shutil.copyfile(HERE / file, directory / file)
        run(directory, "vexim", str(Path(compiler).absolute()), "build",
            str(HERE.parent / "processor-ai" / "int8_lane.vxm"), "-o", "lane.sv")
        entry = simulate(directory, cases, lanes)
        if not args.sim_only:
            entry["standalone_resources"] = synthesize(directory, "ai_tiled_gemm", lanes)
            entry["ecp5_harness_resources"] = synthesize(directory, "gemm_harness", lanes)
            entry["ecp5"] = route(directory, args.seeds)
            calculate_rates(entry)
        report["variants"][str(lanes)] = entry
    rendered = json.dumps(report, indent=2) + "\n"
    (output / "results.json").write_text(rendered)
    print(rendered, end="")


if __name__ == "__main__":
    main()
