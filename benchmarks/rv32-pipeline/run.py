"""Measure the same freestanding C workloads on RV32 RTL and native x86."""
import argparse
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
SEED = 0x12345678
MASK = 0xffffffff
WORKLOADS = {"crc32": 1, "sort64": 2}


def expected_checksums():
    def next_value(value):
        value ^= (value << 13) & MASK
        value ^= value >> 17
        return value ^ ((value << 5) & MASK)

    seed = SEED
    generated = bytearray()
    for _ in range(256):
        seed = next_value(seed)
        generated.append(seed >> 24)
    seed = SEED
    numbers = []
    for _ in range(64):
        seed = next_value(seed)
        numbers.append(seed >> 16)
    digest = 2166136261
    for number in sorted(numbers):
        digest = (((digest << 5) & MASK) | (digest >> 27)) ^ number
    return {"crc32": zlib.crc32(generated), "sort64": digest}


def run(directory, label, *args):
    log = directory / (label + ".log")
    with log.open("w") as stream:
        proc = subprocess.run(args, cwd=directory, stdout=stream, stderr=subprocess.STDOUT)
    if proc.returncode:
        raise RuntimeError(f"{label} failed ({proc.returncode}). See {log}")
    return log.read_text()


def native(directory, workload, expected, cc):
    run(directory, "native-build", cc, "-O2", f"-DWORKLOAD={workload}",
        str(HERE / "workload.c"), str(HERE / "native.c"), "-o", "native")
    log = run(directory, "native", "./native")
    checksum = re.search(r"^CHECKSUM ([0-9a-f]{8})$", log, re.MULTILINE)
    samples = [float(n) for n in re.findall(r"^NS_PER_RUN (\d+\.\d+)$", log, re.MULTILINE)]
    if not checksum or int(checksum[1], 16) != expected or len(samples) != 5:
        raise RuntimeError(f"Native verification failed. See {directory / 'native.log'}")
    return {"samples_ns": samples, "median_ns": median(samples)}


def route(directory, seed):
    name = f"route-{seed}"
    run(directory, name, "nextpnr-ice40", "--up5k", "--package", "sg48", "--freq", "12",
        "--seed", str(seed), "--timing-allow-fail", "--pcf", "timing.pcf",
        "--json", "mapped.json", "--report", name + ".json")
    routed = json.loads((directory / (name + ".json")).read_text())
    clock, = routed["fmax"].values()
    return clock["achieved"]


def simulate(directory, stages, trace):
    label = f"stages-{stages}"
    run(directory, f"{label}-compile", "iverilog", "-g2012", "-s", "tb",
        f"-Ptb.STAGES={stages}", "-o", f"{label}.sim",
        "alu.sv", "regfile.sv", "core.sv", "soc.sv", "tb.sv")
    flags = ["+trace"] if trace else []
    log = run(directory, f"{label}-simulation", "vvp", f"{label}.sim", *flags)
    result = re.search(r"^RESULT ([0-9a-f]{8}) (\d+) (\d+)$", log, re.MULTILINE)
    if not result:
        raise RuntimeError(f"Missing firmware result for {label} in {directory}")
    checksum, cycles, instructions = result.groups()
    events = [line for line in log.splitlines() if line.startswith(("RETIRE ", "BUS "))]
    return int(checksum, 16), int(cycles), int(instructions), events


def fpga(directory, workload, expected, compiler, simulate_only, jobs, stages):
    for path in ("core.sv", "soc.sv", "harness.sv", "tb.sv", "timing.pcf"):
        shutil.copyfile(HERE / path, directory / path)
    run(directory, "vexim", compiler, "build", str(HERE / "alu.vxm"), "-o", "alu.sv")
    run(directory, "regfile", compiler, "build", str(HERE / "regfile.vxm"), "-o", "regfile.sv")
    run(directory, "firmware", "riscv64-linux-gnu-gcc", "-O2", "-march=rv32i", "-mabi=ilp32",
        "-ffreestanding", "-nostdlib", "-static", "-fno-pie", "-msmall-data-limit=0",
        "-Wl,--build-id=none,--no-relax", f"-Wl,-T,{HERE / 'firmware.ld'}",
        f"-DWORKLOAD={workload}", str(HERE / "start.S"), str(HERE / "workload.c"),
        "-o", "firmware.elf")
    run(directory, "objcopy", "riscv64-linux-gnu-objcopy", "-O", "binary", "-j", ".text",
        "firmware.elf", "firmware.bin")
    firmware = (directory / "firmware.bin").read_bytes()
    rom = struct.unpack("<512I", firmware.ljust(2048, b"\0"))
    (directory / "firmware.hex").write_text("".join(f"{word:08x}\n" for word in rom))

    checksum, cycles, instructions, events = simulate(directory, stages, trace=stages == 3)
    if checksum != expected:
        raise RuntimeError(f"RTL checksum mismatch in {directory}")
    report = {"cycles": cycles, "instructions": instructions, "cpi": cycles / instructions,
              "program_bytes": len(firmware)}
    if stages == 3:
        control_checksum, control_cycles, control_instructions, control_events = simulate(directory, 2, trace=True)
        if (checksum != control_checksum or instructions != control_instructions
                or not events or events != control_events):
            raise RuntimeError(f"Pipeline trace mismatch. See stages-*-simulation.log in {directory}")
        report.update(control_cycles=control_cycles, matched_trace_events=len(events))
    if simulate_only:
        return report

    run(directory, "yosys", "yosys", "-Q", "-p",
        "read_verilog -sv alu.sv regfile.sv core.sv soc.sv harness.sv; "
        f"chparam -set STAGES {stages} harness; synth_ice40 -top harness; "
        "check -assert; write_json mapped.json")
    mapped = json.loads((directory / "mapped.json").read_text())["modules"]["harness"]["cells"]
    kinds = Counter(cell["type"] for cell in mapped.values())
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        seeds = list(pool.map(lambda seed: route(directory, seed), range(1, 6)))
    fmax = median(seeds)
    report.update(lut4=kinds["SB_LUT4"],
                  flip_flops=sum(n for k, n in kinds.items() if k.startswith("SB_DFF")),
                  ram4k=sum(n for k, n in kinds.items() if k.startswith("SB_RAM40_4K")),
                  fmax_mhz_seeds=seeds, median_fmax_mhz=fmax,
                  estimated_at_12mhz_ns=cycles * 1000 / 12,
                  estimated_at_median_fmax_ns=cycles * 1000 / fmax)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--compiler", default="veximc")
    parser.add_argument("--cc", default="gcc")
    parser.add_argument("--jobs", type=int, default=min(5, os.cpu_count() or 1))
    parser.add_argument("--stages", type=int, choices=(2, 3), default=2)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--native-only", action="store_true", help="Run the portable C benchmark only")
    modes.add_argument("--simulate-only", action="store_true", help="Skip FPGA synthesis and routing")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    compiler = shutil.which(args.compiler)
    if not args.native_only and compiler is None:
        parser.error(f"compiler not found: {args.compiler}")
    output = args.output.resolve()
    cpuinfo = Path("/proc/cpuinfo")
    match = re.search(r"^model name\s*:\s*(.+)$", cpuinfo.read_text(), re.MULTILINE) if cpuinfo.exists() else None
    report = {"native_cpu": match[1] if match else platform.processor(), "workloads": {}}
    if not args.native_only:
        report["stages"] = args.stages
    checksums = expected_checksums()
    for name, workload in WORKLOADS.items():
        directory = output / name
        directory.mkdir(parents=True, exist_ok=True)
        result = {"checksum": f"{checksums[name]:08x}"}
        result["native"] = native(directory, workload, checksums[name], args.cc)
        if not args.native_only:
            result["rtl"] = fpga(directory, workload, checksums[name],
                                 str(Path(compiler).absolute()), args.simulate_only,
                                 args.jobs, args.stages)
        report["workloads"][name] = result
    rendered = json.dumps(report, indent=2) + "\n"
    (output / "results.json").write_text(rendered)
    print(rendered, end="")


if __name__ == "__main__":
    main()
