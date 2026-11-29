"""Compare cycle-identical RV32I execution units with optional operand isolation."""
import argparse
import json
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
BASE = HERE.parent / "rv32-pipeline"
SEED = 0x12345678
MASK = 0xffffffff
WORKLOADS = {"crc32": 1, "sort64": 2, "sensor": 3}
MODES = ("open", "isolated")
CATEGORIES = ("adder", "comparator", "logic", "shifter")
WORDS_IN_ROM = 512


def xorshift(value):
    value ^= (value << 13) & MASK
    value ^= value >> 17
    return (value ^ (value << 5)) & MASK


def checksums():
    values = []
    seed = SEED
    for _ in range(256):
        seed = xorshift(seed)
        values.append(seed)
    crc = zlib.crc32(bytes(value >> 24 for value in values))
    digest = 2166136261
    for sample in sorted(value >> 16 for value in values[:64]):
        digest = (((digest << 5) & MASK) | (digest >> 27)) ^ sample
    readings = [(value >> 22) - 512 for value in values]
    report = 0
    for i in range(len(readings)):
        window = sum(readings[max(0, i - 31):i + 1])
        if abs(window) > 512:
            report = ((report << 1) ^ window) & MASK
    return {"crc32": crc, "sort64": digest, "sensor": report ^ (window & MASK)}


def run(directory, label, *command):
    log = directory / f"{label}.log"
    with log.open("w") as stream:
        result = subprocess.run(command, cwd=directory, stdout=stream, stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError(f"{label} exited with code {result.returncode}. See {log}")
    return log.read_text()


def execution_core():
    core = (BASE / "core.sv").read_text()
    start = "    wire [31:0] sum, bit_and, bit_or, bit_xor;\n"
    end = "    wire [31:0] shift_input, shift_output;\n"
    if core.count(start) != 1 or core.count(end) != 1:
        raise ValueError("The RV32 pipeline execution block changed")
    prefix, separator, tail = core.partition(start)
    old_execute, separator, suffix = tail.partition(end)
    if not separator or "pipeline_alu alu (" not in old_execute:
        raise ValueError("The RV32 pipeline ALU instantiation changed")
    core = prefix + (HERE / "execute.svh").read_text() + "\n" + end + suffix
    replacements = {
        "shift_left ? a[31-i] : a[i]": "shift_left ? shift_operand[31-i] : shift_operand[i]",
        "instruction[30] && a[31]": "shift_arithmetic && shift_operand[31]",
    }
    for old, new in replacements.items():
        if core.count(old) != 1:
            raise ValueError(f"The RV32 pipeline shifter expression changed: {old}")
        core = core.replace(old, new)
    return core


def materialize(directory, compiler, mode):
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("soc.sv", "harness.sv", "timing.pcf"):
        shutil.copyfile(BASE / name, directory / name)
    shutil.copyfile(HERE / "tb.sv", directory / "tb.sv")
    (directory / "core.sv").write_text(execution_core())
    run(directory, "alu", compiler, "build", str(HERE / "alu.vxm"),
        "--param", f"ISOLATE={int(mode == 'isolated')}", "-o", "alu.sv")
    run(directory, "regfile", compiler, "build", str(BASE / "regfile.vxm"), "-o", "regfile.sv")


def prepare_firmware(directory, workload):
    source = HERE / "sensor.c" if workload == WORKLOADS["sensor"] else BASE / "workload.c"
    run(directory, "firmware", "riscv64-linux-gnu-gcc", "-O2", "-march=rv32i", "-mabi=ilp32",
        "-ffreestanding", "-nostdlib", "-static", "-fno-pie", "-msmall-data-limit=0",
        "-Wl,--build-id=none,--no-relax", f"-Wl,-T,{BASE / 'firmware.ld'}",
        f"-DWORKLOAD={workload}", str(HERE / "start.S"), str(source), "-o", "firmware.elf")
    run(directory, "objcopy", "riscv64-linux-gnu-objcopy", "-O", "binary", "-j", ".text",
        "firmware.elf", "firmware.bin")
    image = (directory / "firmware.bin").read_bytes()
    words = struct.unpack(f"<{WORDS_IN_ROM}I", image.ljust(WORDS_IN_ROM * 4, b"\0"))
    (directory / "firmware.hex").write_text("".join(f"{word:08x}\n" for word in words))
    return source


def native(directory, source, workload, expected, cc):
    run(directory, "native-build", cc, "-O2", "-march=native", f"-DWORKLOAD={workload}",
        str(source), str(BASE / "native.c"), "-o", "native")
    log = run(directory, "native", "./native")
    checksum = re.search(r"^CHECKSUM ([0-9a-f]{8})$", log, re.MULTILINE)
    samples = [float(value) for value in re.findall(r"^NS_PER_RUN (\d+\.\d+)$", log, re.MULTILINE)]
    if not checksum or int(checksum[1], 16) != expected or len(samples) != 5:
        raise RuntimeError(f"Native workload verification failed. See {directory / 'native.log'}")
    return {"samples_ns": samples, "median_ns": median(samples)}


def simulate(directory, expected):
    run(directory, "iverilog", "iverilog", "-g2012", "-s", "mobile_tb", "-o", "tb.sim",
        "alu.sv", "regfile.sv", "core.sv", "soc.sv", "tb.sv")
    log = run(directory, "simulation", "vvp", "tb.sim")
    summary = re.search(r"^RESULT ([0-9a-f]{8}) (\d+) (\d+)$", log, re.MULTILINE)
    if not summary or int(summary[1], 16) != expected:
        raise RuntimeError(f"RTL workload verification failed. See {directory / 'simulation.log'}")
    cycles, instructions = (int(value) for value in summary.groups()[1:])
    lines = log.splitlines()
    events = [line for line in lines if line.startswith(("RETIRE ", "BUS "))]
    activity = [line.split()[1:] for line in lines if line.startswith("ACTIVITY ")]
    if (len(activity) != cycles or not events or
            instructions != sum(event.startswith("RETIRE ") for event in events)):
        raise RuntimeError(f"Incomplete measurement window in {directory / 'simulation.log'}")
    return {"cycles": cycles, "instructions": instructions}, events, activity


def compare_activity(baseline, candidate):
    known_bits = dict.fromkeys(CATEGORIES, 0)
    counts = {mode: dict.fromkeys(CATEGORIES, 0) for mode in MODES}
    widths = (97, 67, 160, 71)
    unknown = str.maketrans("01xz", "1100")
    binary = str.maketrans("xz", "00")
    last = None
    for pair in zip(baseline, candidate, strict=True):
        if any(tuple(map(len, sample)) != widths for sample in pair):
            raise ValueError("An execution activity sample has incorrect widths")
        masked = [[(int(bits.translate(unknown), 2), int(bits.translate(binary), 2))
                   for bits in sample] for sample in pair]
        if last is not None:
            for index, category in enumerate(CATEGORIES):
                (bm, bv), (cm, cv) = (sample[index] for sample in masked)
                (pbm, pbv), (pcm, pcv) = (sample[index] for sample in last)
                known = bm & cm & pbm & pcm
                known_bits[category] += known.bit_count()
                counts["open"][category] += ((bv ^ pbv) & known).bit_count()
                counts["isolated"][category] += ((cv ^ pcv) & known).bit_count()
        last = masked
    return counts, known_bits


def route(directory, seed):
    name = f"route-{seed}"
    run(directory, name, "nextpnr-ice40", "--up5k", "--package", "sg48", "--freq", "12",
        "--timing-allow-fail", "--seed", str(seed), "--pcf", "timing.pcf",
        "--json", "mapped.json", "--report", f"{name}.json")
    report = json.loads((directory / f"{name}.json").read_text())
    clock, = report["fmax"].values()
    return clock["achieved"]


def physical(directory, rtl, jobs, seeds):
    run(directory, "yosys", "yosys", "-Q", "-p",
        "read_verilog -sv alu.sv regfile.sv core.sv soc.sv harness.sv; "
        "chparam -set STAGES 3 harness; synth_ice40 -top harness; "
        "check -assert; write_json mapped.json")
    mapped = json.loads((directory / "mapped.json").read_text())["modules"]["harness"]["cells"]
    counts = Counter(cell["type"] for cell in mapped.values())
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        frequencies = list(pool.map(lambda seed: route(directory, seed), range(1, seeds + 1)))
    rtl.update(
        lut4=counts["SB_LUT4"],
        flip_flops=sum(n for kind, n in counts.items() if kind.startswith("SB_DFF")),
        ram4k=sum(n for kind, n in counts.items() if kind.startswith("SB_RAM40_4K")),
        median_fmax_mhz=median(frequencies),
        fmax_mhz_seeds=frequencies,
        estimated_time_at_median_fmax_ns=rtl["cycles"] * 1000 / median(frequencies),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", default="veximc")
    parser.add_argument("--cc", default="gcc")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--route-seeds", type=int, default=3)
    parser.add_argument("--simulate-only", action="store_true")
    args = parser.parse_args()
    found = shutil.which(args.compiler)
    if not found or args.jobs < 1 or args.route_seeds < 1:
        parser.error("provide a Vexim compiler and positive job and seed counts")
    compiler = str(Path(found).absolute())
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    cpuinfo = Path("/proc/cpuinfo")
    match = re.search(r"^model name\s*:\s*(.+)$", cpuinfo.read_text(), re.MULTILINE) if cpuinfo.exists() else None
    report = {"native_cpu": match[1] if match else None, "workloads": {}}
    for name, expected in checksums().items():
        directory = output / name
        directory.mkdir(parents=True, exist_ok=True)
        source = prepare_firmware(directory, WORKLOADS[name])
        result = {"checksum": f"{expected:08x}"}
        result["native"] = native(directory, source, WORKLOADS[name], expected, args.cc)
        traces = {}
        activity = {}
        for mode in MODES:
            variant = directory / mode
            materialize(variant, compiler, mode)
            shutil.copyfile(directory / "firmware.hex", variant / "firmware.hex")
            result[mode], traces[mode], activity[mode] = simulate(variant, expected)
        baseline, candidate = (result[mode] for mode in MODES)
        if (baseline["cycles"], baseline["instructions"], traces["open"]) != (
                candidate["cycles"], candidate["instructions"], traces["isolated"]):
            raise RuntimeError(f"The candidate changed execution for {name}")
        counts, known = compare_activity(activity["open"], activity["isolated"])
        for mode in MODES:
            result[mode]["transitions"] = counts[mode]
            result[mode]["total_transitions"] = sum(counts[mode].values())
        result["activity_samples"] = baseline["cycles"] - 1
        result["comparable_bit_pairs_by_group"] = known
        result["possible_bit_pairs"] = result["activity_samples"] * (97 + 67 + 160 + 71)
        result["matched_trace_events"] = len(traces["open"])
        result["transition_reduction_percent"] = 100 * (
            1 - candidate["total_transitions"] / baseline["total_transitions"])
        report["workloads"][name] = result
    if not args.simulate_only:
        for name, result in report["workloads"].items():
            for mode in MODES:
                physical(output / name / mode, result[mode], args.jobs, args.route_seeds)
    rendered = json.dumps(report, indent=2) + "\n"
    (output / "results.json").write_text(rendered)
    print(rendered, end="")


if __name__ == "__main__":
    main()
