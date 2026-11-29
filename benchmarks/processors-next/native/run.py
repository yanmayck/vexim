"""Benchmark the FPGA's exact signed INT8 GEMM fixtures on a VNNI CPU."""
import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
MODES = ("dense", "compact", "dense_pack_and_compute", "compact_pack_and_compute")
FEATURES = 64
WEIGHT_OFFSET = FEATURES * 4
CHANNELS = 8


def measure(binary, fixture):
    data = fixture.read_bytes()
    if len(data) != WEIGHT_OFFSET + FEATURES * CHANNELS:
        raise ValueError(f"{fixture} does not have the required 4x8x64 data layout")
    weights = data[WEIGHT_OFFSET:]
    active = sum(any(weights[pos:pos + CHANNELS]) for pos in range(0, len(weights), CHANNELS))
    output = subprocess.run([str(binary)], input=data, capture_output=True, check=True).stdout.decode()
    timings = {mode: [] for mode in MODES}
    for line in output.splitlines():
        mode, elements, timing = line.split()
        if int(elements) != (FEATURES if mode.startswith("dense") else active):
            raise ValueError(f"Unexpected nonzero feature count for {fixture}")
        timings[mode].append(float(timing))
    if any(len(values) != 7 or min(values) <= 0 for values in timings.values()):
        raise ValueError(f"Incomplete timing samples for {fixture}")
    return {
        "fixture_sha256": hashlib.sha256(data).hexdigest(),
        "active_features": active,
        "modes": {mode: {"samples_ns": samples, "median_ns": median(samples)}
                  for mode, samples in timings.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cc", default="gcc")
    parser.add_argument("fixtures", nargs="+", type=Path)
    args = parser.parse_args()
    compiler = shutil.which(args.cc)
    if not compiler:
        parser.error(f"compiler not found: {args.cc}")
    if len({fixture.stem for fixture in args.fixtures}) != len(args.fixtures):
        parser.error("fixture names must be distinct")

    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    binary = output / "gemm_vnni"
    subprocess.run([compiler, "-O3", "-Wall", "-Wextra", "-Werror",
                    str(HERE / "gemm_vnni.c"), "-o", str(binary)], check=True)
    cpuinfo = Path("/proc/cpuinfo")
    cpu = next((line.partition(":")[2].strip() for line in cpuinfo.read_text().splitlines()
                if line.startswith("model name")), None) if cpuinfo.exists() else None
    report = {
        "cpu": cpu or platform.processor(),
        "affinity": sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None,
        "compiler": subprocess.check_output([compiler, "--version"], text=True).splitlines()[0],
        "operation": "4x8x64 signed INT8 GEMM with exact INT32 outputs",
        "fixtures": {fixture.stem: measure(binary, fixture) for fixture in args.fixtures},
    }
    rendered = json.dumps(report, indent=2) + "\n"
    (output / "results.json").write_text(rendered)
    print(rendered, end="")


if __name__ == "__main__":
    main()
