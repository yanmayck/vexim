"""Verify dense and compact INT8 GEMV and optionally route the HDL."""
import argparse
import json
import random
import re
import shutil
import subprocess
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
PROFILES = ("dense", "half", "quarter", "empty")
K = 64
N = 8


def fixtures():
    x = [((73 * k + 19) & 255) - 128 for k in range(K)]
    for index, name in enumerate(PROFILES):
        active = lambda k: index < 3 and k % (1 << index) == 0
        yield name, x, [
            [((31 * oc + 17 * k + 3 * k * oc + 113) & 255) - 128 if active(k) else 0
             for oc in range(N)]
            for k in range(K)
        ]

    yield "extreme_positive", [-128] * K, [[-128] * N for _ in range(K)]
    yield "extreme_negative", [127] * K, [[-128] * N for _ in range(K)]
    rng = random.Random(214)
    for i in range(24):
        x = [rng.randint(-128, 127) for _ in range(K)]
        w = [
            [rng.randint(-128, 127) for _ in range(N)] if rng.random() < (i + 1) / 25 else [0] * N
            for _ in range(K)
        ]
        yield f"seeded_{i}", x, w


def pack(values, bits):
    return sum((value & ((1 << bits) - 1)) << (i * bits) for i, value in enumerate(values))


def write_inputs(output, cases):
    features = []
    weights = []
    answers = []
    for name, x, w in cases:
        features.extend(f"{a & 255:02x}\n" for a in x)
        weights.extend(f"{pack(row, 8):016x}\n" for row in w)
        expected = [sum(a * row[oc] for a, row in zip(x, w)) for oc in range(N)]
        answers.append(f"{pack(expected, 32):064x}\n")
        if name in PROFILES:
            raw = bytes(a & 255 for a in x) + bytes(v & 255 for row in w for v in row)
            (output / f"{name}.bin").write_bytes(raw)
    (output / "features.hex").write_text("".join(features))
    (output / "weights.hex").write_text("".join(weights))
    (output / "answers.hex").write_text("".join(answers))


def run(output, label, *command):
    log = output / f"{label}.log"
    with log.open("w") as stream:
        status = subprocess.run(command, cwd=output, stdout=stream, stderr=subprocess.STDOUT)
    if status.returncode:
        raise RuntimeError(f"{label} exited {status.returncode}. See {log}")
    return log.read_text()


def simulate(output, cases):
    run(output, "iverilog", "iverilog", "-g2012", "-s", "tb", f"-Ptb.CASES={len(cases)}",
        "-o", "tb.sim", "lane.sv", "engine.sv", str(HERE / "tb.sv"))
    log = run(output, "simulation", "vvp", "tb.sim")
    count = len(cases) * 2 + 1
    if f"PASS {count} tiles {count*N} output words" not in log.splitlines():
        raise RuntimeError("No complete validation receipt")
    benchmarks = {name: {} for name in PROFILES}
    for item, sparse, accepted, cycles in re.findall(r"^tile (\d+) ([01]) (\d+) (\d+)$", log, re.MULTILINE):
        name = PROFILES[int(item)]
        mode = "compact" if int(sparse) else "dense"
        benchmarks[name][mode] = {"tokens": int(accepted), "compute_cycles": int(cycles)}
    for name, modes in benchmarks.items():
        if set(modes) != {"dense", "compact"}:
            raise RuntimeError(f"Missing benchmark mode for {name}")
    return {"checked_tiles": count, "checked_output_words": count*N, "benchmarks": benchmarks}


def synthesize(output, top, source_files):
    command = f"read_verilog -sv {source_files}; synth_ice40 -dsp -top {top}; check -assert; write_json {top}.json"
    run(output, f"yosys-{top}", "yosys", "-Q", "-p", command)
    cells = json.loads((output / f"{top}.json").read_text())["modules"][top]["cells"]
    kinds = [cell["type"] for cell in cells.values()]
    return {
        "lut4": kinds.count("SB_LUT4"),
        "flip_flops": sum(cell.startswith("SB_DFF") for cell in kinds),
        "dsp": kinds.count("SB_MAC16"),
        "block_ram": sum(cell.startswith("SB_RAM40_4K") for cell in kinds),
    }


def route(output, seeds):
    timings = []
    for seed in range(1, seeds + 1):
        label = f"route-{seed}"
        run(output, label, "nextpnr-ice40", "--up5k", "--package", "sg48", "--seed", str(seed),
            "--freq", "12", "--timing-allow-fail", "--pcf", "icebreaker.pcf",
            "--json", "ai_harness.json", "--report", label + ".json")
        data = json.loads((output / (label + ".json")).read_text())
        clock, = data["fmax"].values()
        timings.append(clock["achieved"])
    return timings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--compiler", default="veximc")
    parser.add_argument("--seeds", type=int, default=5)
    parser.add_argument("--acc-bits", type=int, choices=(22, 32), default=22)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fixtures-only", action="store_true")
    mode.add_argument("--sim-only", action="store_true")
    args = parser.parse_args()
    if args.seeds <= 0:
        parser.error("--seeds must be positive")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    cases = list(fixtures())
    write_inputs(output, cases)
    if args.fixtures_only:
        return

    compiler = shutil.which(args.compiler)
    if compiler is None:
        parser.error(f"compiler not found: {args.compiler}")
    width = args.acc_bits
    params = {"ACC_BITS": width, "ACC_MSB": width - 1, "PROD_PAD": width - 16,
              "PROD_ONES": (1 << (width - 16)) - 1, "OUT_PAD": 33 - width,
              "OUT_ONES": (1 << (33 - width)) - 1}
    flags = [arg for name, value in params.items() for arg in ("--param", f"{name}={value}")]
    run(output, "vexim", str(Path(compiler).absolute()), "build", str(HERE / "int8_lane.vxm"), *flags,
        "-o", "lane.sv")
    for name in ("engine.sv", "harness.sv", "icebreaker.pcf"):
        shutil.copyfile(HERE / name, output / name)
    result = {"operation": "N=8, K=64, batch 1 signed INT8 GEMV with exact INT32 output",
              "accumulator_bits": width}
    result.update(simulate(output, cases))
    result["activation_preload_cycles"] = K

    if not args.sim_only:
        result["standalone_resources"] = synthesize(output, "ai_gemv", "lane.sv engine.sv")
        result["harness_resources"] = synthesize(output, "ai_harness", "lane.sv engine.sv harness.sv")
        fmax = route(output, args.seeds)
        result["icebreaker"] = {"fmax_mhz": fmax, "median_fmax_mhz": median(fmax)}
        for modes in result["benchmarks"].values():
            for mode in modes.values():
                cycles = mode["compute_cycles"]
                mode["compute_ns_at_median_fmax"] = 1000 * cycles / median(fmax)
                mode["compute_plus_preload_ns_at_median_fmax"] = 1000 * (cycles + K) / median(fmax)
    report = json.dumps(result, indent=2) + "\n"
    (output / "results.json").write_text(report)
    print(report, end="")


if __name__ == "__main__":
    main()
