"""Compare a dynamic Vexim RV32 branch predictor with the same pipeline and native x86."""
import argparse
import importlib.util
import json
import os
import platform
import re
import shutil
import struct
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
BASE = HERE.parent / "rv32-pipeline"
spec = importlib.util.spec_from_file_location("rv32_benchmark", BASE / "run.py")
base = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(base)


def build(directory, workload, compiler):
    for path in ("core.sv", "soc.sv", "harness.sv", "tb.sv", "timing.pcf"):
        shutil.copyfile(BASE / path, directory / path)
    base.run(directory, "frontend", "patch", "--batch", "--fuzz=0", "-p1",
             "-i", str(HERE / "frontend.patch"))
    for name, source in (("alu", BASE), ("regfile", BASE), ("predictor", HERE)):
        base.run(directory, name, compiler, "build", str(source / f"{name}.vxm"), "-o", f"{name}.sv")
    base.run(directory, "firmware", "riscv64-linux-gnu-gcc", "-O2", "-march=rv32i", "-mabi=ilp32",
             "-ffreestanding", "-nostdlib", "-static", "-fno-pie", "-msmall-data-limit=0",
             "-Wl,--build-id=none,--no-relax", f"-Wl,-T,{BASE / 'firmware.ld'}",
             f"-DWORKLOAD={workload}", str(BASE / "start.S"), str(BASE / "workload.c"),
             "-o", "firmware.elf")
    base.run(directory, "objcopy", "riscv64-linux-gnu-objcopy", "-O", "binary", "-j", ".text",
             "firmware.elf", "firmware.bin")
    firmware = (directory / "firmware.bin").read_bytes()
    rom = struct.unpack("<512I", firmware.ljust(2048, b"\0"))
    (directory / "firmware.hex").write_text("".join(f"{word:08x}\n" for word in rom))


def simulate(directory, predict):
    label = "tagged" if predict else "control"
    base.run(directory, f"{label}-compile", "iverilog", "-g2012", "-s", "tb", f"-Ptb.PREDICT={predict}",
             "-o", f"{label}.sim", "alu.sv", "regfile.sv", "predictor.sv", "core.sv", "soc.sv", "tb.sv")
    output = base.run(directory, f"{label}-trace", "vvp", f"{label}.sim", "+trace")
    match = re.search(r"^RESULT ([0-9a-f]{8}) (\d+) (\d+) (\d+) (\d+)$", output, re.MULTILINE)
    if not match:
        raise RuntimeError(f"Missing {label} firmware result in {directory}")
    checksum, cycles, instructions, branches, flushes = match.groups()
    events = [row for row in output.splitlines() if row.startswith(("RETIRE ", "BUS "))]
    return (int(checksum, 16), events,
            dict(cycles=int(cycles), retired=int(instructions),
                 control_transfers=int(branches), recovery_flushes=int(flushes)))


def verify_predictor(directory):
    base.run(directory, "predictor-compile", "iverilog", "-g2012", "-s", "predictor_tb",
             "-o", "predictor.sim", "predictor.sv", str(HERE / "predictor_tb.sv"))
    log = base.run(directory, "predictor-simulation", "vvp", "predictor.sim")
    if "PASS: predictor saturation, demotion, tag eviction, target range, and reset" not in log:
        raise RuntimeError("Missing directed predictor test result")


def map_hardware(directory, metrics, predict, seeds, jobs):
    label = "tagged" if predict else "control"
    base.run(directory, f"{label}-synthesis", "yosys", "-Q", "-p",
             "read_verilog -sv alu.sv regfile.sv predictor.sv core.sv soc.sv harness.sv; "
             f"chparam -set PREDICT {predict} harness; synth_ice40 -top harness; "
             f"check -assert; write_json {label}-mapped.json")
    mapped = json.loads((directory / f"{label}-mapped.json").read_text())["modules"]["harness"]["cells"]
    cells = Counter(config["type"] for config in mapped.values())

    def route(seed):
        name = f"{label}-route-{seed}"
        base.run(directory, name, "nextpnr-ice40", "--up5k", "--package", "sg48", "--freq", "12",
                 "--seed", str(seed), "--timing-allow-fail", "--pcf", "timing.pcf",
                 "--json", f"{label}-mapped.json", "--report", f"{name}.json")
        report = json.loads((directory / f"{name}.json").read_text())
        clock, = report["fmax"].values()
        return clock["achieved"]

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        fmax = list(pool.map(route, range(1, seeds + 1)))
    clock = median(fmax)
    metrics.update(lut4=cells["SB_LUT4"],
                   flip_flops=sum(n for kind, n in cells.items() if kind.startswith("SB_DFF")),
                   ram4k=sum(n for kind, n in cells.items() if kind.startswith("SB_RAM40_4K")),
                   fmax_mhz_seeds=fmax, median_fmax_mhz=clock,
                   median_fmax_estimate_ns=metrics["cycles"] * 1000 / clock,
                   board_clock_estimate_ns=(metrics["cycles"] * 1000 / 12 if min(fmax) >= 12 else None))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--compiler", default="veximc")
    parser.add_argument("--cc", default="gcc")
    parser.add_argument("--seeds", type=int, default=3)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--simulate-only", action="store_true")
    args = parser.parse_args()
    compiler = shutil.which(args.compiler)
    if not compiler or min(args.seeds, args.jobs) < 1:
        parser.error("provide veximc and positive seed and job counts")
    compiler = str(Path(compiler).absolute())
    cpuinfo = Path("/proc/cpuinfo")
    cpu = re.search(r"^model name\s*:\s*(.+)$", cpuinfo.read_text(), re.MULTILINE) if cpuinfo.exists() else None
    results = {"native_cpu": cpu[1] if cpu else platform.processor(), "workloads": {}}
    output = args.output.resolve()
    checksums = base.expected_checksums()

    # Measure x86 before launching competing FPGA implementation jobs.
    affinity = os.sched_getaffinity(0) if hasattr(os, "sched_getaffinity") else None
    if affinity:
        os.sched_setaffinity(0, {min(affinity)})
    try:
        for name, workload in base.WORKLOADS.items():
            directory = output / name
            directory.mkdir(parents=True, exist_ok=True)
            checksum = checksums[name]
            results["workloads"][name] = {
                "checksum": f"{checksum:08x}", "native": base.native(directory, workload, checksum, args.cc)
            }
    finally:
        if affinity:
            os.sched_setaffinity(0, affinity)

    for name, workload in base.WORKLOADS.items():
        directory = output / name
        build(directory, workload, compiler)
        if name == next(iter(base.WORKLOADS)):
            verify_predictor(directory)
        expected, trace, control = simulate(directory, 0)
        actual, predicted_trace, tagged = simulate(directory, 1)
        if (actual != checksums[name] or expected != actual or not trace or trace != predicted_trace
                or control["retired"] != tagged["retired"]
                or control["control_transfers"] != tagged["control_transfers"]):
            raise RuntimeError(f"Checksum or architectural trace mismatch for {name}")
        results["workloads"][name].update(control=control, tagged=tagged, matched_events=len(trace))
        if not args.simulate_only:
            map_hardware(directory, control, 0, args.seeds, args.jobs)
            map_hardware(directory, tagged, 1, args.seeds, args.jobs)
    rendered = json.dumps(results, indent=2) + "\n"
    (output / "results.json").write_text(rendered)
    print(rendered, end="")


if __name__ == "__main__":
    main()
