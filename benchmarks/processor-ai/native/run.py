"""Measure native VNNI GEMV using bit-identical FPGA fixtures."""
import argparse
import hashlib
import json
import platform
import shutil
import subprocess
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
MODES = ("dense", "compact")


def measure(binary, fixture):
    data = fixture.read_bytes()
    if len(data) != 576:
        raise ValueError(f"{fixture} must contain exactly 576 bytes")
    keep = sum(any(data[64 + 8 * k:72 + 8 * k]) for k in range(64))
    result = subprocess.run([str(binary)], input=data, stdout=subprocess.PIPE, check=True)
    measurements = {mode: [] for mode in MODES}
    for line in result.stdout.decode().splitlines():
        mode, elements, elapsed = line.split()
        if int(elements) != (64 if mode == "dense" else keep):
            raise RuntimeError(f"Unexpected active rows in {fixture}")
        measurements[mode].append(float(elapsed))
    if any(len(samples) != 7 or min(samples) <= 0 for samples in measurements.values()):
        raise RuntimeError(f"Incomplete measurement for {fixture}")
    return {"fixture_sha256": hashlib.sha256(data).hexdigest(), "active_features": keep, "modes": {
        mode: {"median_ns": median(samples), "samples_ns": samples} for mode, samples in measurements.items()
    }}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cc", default="gcc")
    parser.add_argument("fixtures", nargs="+", type=Path)
    args = parser.parse_args()

    compiler = shutil.which(args.cc)
    if not compiler:
        parser.error(f"compiler not found: {args.cc}")
    if len({p.stem for p in args.fixtures}) != len(args.fixtures):
        parser.error("fixture filenames must have distinct stems")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    binary = output / "gemv_vnni"
    subprocess.run([compiler, "-O3", "-Wall", "-Wextra", "-Werror",
                    str(HERE / "gemv_vnni.c"), "-o", str(binary)], check=True)

    cpuinfo = Path("/proc/cpuinfo")
    cpu = next((line.partition(":")[2].strip() for line in cpuinfo.read_text().splitlines()
                if line.startswith("model name")), None) if cpuinfo.exists() else None
    result = {
        "cpu": cpu or platform.processor(),
        "compiler": subprocess.check_output([compiler, "--version"], text=True).splitlines()[0],
        "operation": "N=8, K=64, batch 1 signed INT8 GEMV with exact INT32 accumulation",
        "fixtures": {fixture.stem: measure(binary, fixture) for fixture in args.fixtures},
    }
    rendered = json.dumps(result, indent=2) + "\n"
    (output / "results.json").write_text(rendered)
    print(rendered, end="")


if __name__ == "__main__":
    main()
