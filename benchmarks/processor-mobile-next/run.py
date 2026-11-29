"""Benchmark a Vexim sensor accelerator fed by a CPU-priority SRAM DMA."""
import argparse
import json
import re
import runpy
import shutil
import struct
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
PIPELINE = HERE.parent / "rv32-pipeline"
MOBILE = runpy.run_path(str(HERE.parent / "processor-mobile" / "run.py"))
run = MOBILE["run"]
route = MOBILE["route"]
MASK = (1 << 32) - 1
WORKLOADS = {"filter": 0, "overlap": 1}
VARIANTS = {"cpu": 0, "offload": 1}


def expected_workloads():
    state = MOBILE["SEED"]
    samples = []
    report = 0
    aux = 0
    for i in range(256):
        state = MOBILE["xorshift"](state)
        samples.append((state >> 22) - 512)
        window = sum(samples[max(0, i - 31):i + 1])
        if abs(window) > 512:
            report = ((report << 1) ^ window) & MASK
        aux = (((aux << 3) | (aux >> 29)) ^ samples[-1]) & MASK
    digest = report ^ (window & MASK)
    return {"filter": digest, "overlap": digest ^ aux}, [value & MASK for value in samples]


def native(directory, overlap, expected, cc):
    run(directory, "native-build", cc, "-O2", "-march=native", "-DNATIVE=1", "-DOFFLOAD=0",
        f"-DOVERLAP={overlap}", str(HERE / "sensor.c"), str(HERE / "native.c"), "-o", "native")
    log = run(directory, "native", "./native")
    check = re.search(r"^CHECKSUM ([0-9a-f]{8})$", log, re.MULTILINE)
    times = [float(value) for value in re.findall(r"^NS_PER_RUN (\d+\.\d+)$", log, re.MULTILINE)]
    if not check or int(check[1], 16) != expected or len(times) != 5:
        raise RuntimeError(f"Native result mismatch in {directory}")
    return {"samples_ns": times, "median_ns": median(times)}


def reference_rtl(directory, compiler):
    for source, label, target, flags in (
        (HERE.parent / "processor-mobile" / "alu.vxm", "alu", "alu.sv", ["--param", "ISOLATE=1"]),
        (PIPELINE / "regfile.vxm", "regfile", "regfile.sv", []),
        (HERE / "sensor_window.vxm", "window", "window.sv", []),
    ):
        run(directory, label, compiler, "build", str(source), *flags, "-o", target)
    (directory / "core.sv").write_text(MOBILE["execution_core"]())


def prepare(directory, rtl_directory, workload, offload):
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("core.sv", "alu.sv", "regfile.sv", "window.sv"):
        shutil.copyfile(rtl_directory / name, directory / name)
    for name in ("soc.sv", "sensor_dma.sv", "harness.sv", "tb.sv"):
        shutil.copyfile(HERE / name, directory / name)
    shutil.copyfile(PIPELINE / "timing.pcf", directory / "timing.pcf")
    run(directory, "firmware", "riscv64-linux-gnu-gcc", "-O2", "-march=rv32i", "-mabi=ilp32",
        "-ffreestanding", "-nostdlib", "-static", "-fno-pie", "-msmall-data-limit=0",
        "-Wl,--build-id=none,--no-relax", f"-Wl,-T,{PIPELINE / 'firmware.ld'}",
        f"-DOVERLAP={workload}", f"-DOFFLOAD={offload}", "-DNATIVE=0",
        str(HERE / "start.S"), str(HERE / "sensor.c"), "-o", "firmware.elf")
    run(directory, "objcopy", "riscv64-linux-gnu-objcopy", "-O", "binary", "-j", ".text",
        "firmware.elf", "firmware.bin")
    firmware = (directory / "firmware.bin").read_bytes()
    rom = struct.unpack("<512I", firmware.ljust(2048, b"\0"))
    (directory / "firmware.hex").write_text("".join(f"{word:08x}\n" for word in rom))


def simulate(directory, expected, samples, offload, overlap):
    run(directory, "iverilog", "iverilog", "-g2012", "-s", "sensor_soc_tb",
        f"-Psensor_soc_tb.OFFLOAD={offload}", "-o", "tb.sim",
        "alu.sv", "regfile.sv", "core.sv", "window.sv", "sensor_dma.sv", "soc.sv", "tb.sv")
    log = run(directory, "simulation", "vvp", "tb.sim")
    result = re.search(r"^RESULT ([0-9a-f]{8}) ((?:\d+ ){5}\d+)$", log, re.MULTILINE)
    if not result or expected != int(result[1], 16):
        raise RuntimeError(f"RTL digest mismatch in {directory}")
    cycles, retired, conflicts, stalls, invalid, startup_cycles = map(int, result[2].split())
    captured = [int(n, 16) for n in re.findall(r"^SAMPLE ([0-9a-f]{8})$", log, re.MULTILINE)]
    reads = [int(n, 16) for n in re.findall(r"^READ ([0-9a-f]{3})$", log, re.MULTILINE)]
    if offload:
        if captured != samples or len(reads) != len(samples) or reads != list(range(reads[0], reads[0] + 256)):
            raise RuntimeError(f"DMA dropped, duplicated or altered a sample in {directory}")
        if invalid != 3 or stalls != conflicts or (overlap and not conflicts):
            raise RuntimeError(f"DMA arbitration or invalid-frame coverage missing in {directory}")
    elif captured or reads or conflicts or stalls or invalid:
        raise RuntimeError("CPU-only control unexpectedly issued DMA commands")
    return {
        "cycles": cycles, "cpu_retirements": retired, "startup_cycles_excluded": startup_cycles,
        "dma_samples_verified": len(captured), "dma_cpu_conflicts": conflicts,
        "invalid_frames_rejected": invalid,
    }


def physical(directory, metrics, offload, jobs, seeds):
    run(directory, "yosys", "yosys", "-Q", "-p",
        "read_verilog -sv alu.sv regfile.sv core.sv window.sv sensor_dma.sv soc.sv harness.sv; "
        f"chparam -set OFFLOAD {offload} harness; synth_ice40 -top harness; "
        "check -assert; write_json mapped.json")
    mapped = json.loads((directory / "mapped.json").read_text())["modules"]["harness"]["cells"]
    counts = Counter(instance["type"] for instance in mapped.values())
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        frequencies = list(pool.map(lambda seed: route(directory, seed), range(1, seeds + 1)))
    fmax = median(frequencies)
    metrics.update(
        lut4=counts["SB_LUT4"],
        flip_flops=sum(n for kind, n in counts.items() if kind.startswith("SB_DFF")),
        ram4k=sum(n for kind, n in counts.items() if kind.startswith("SB_RAM40_4K")),
        median_fmax_mhz=fmax, fmax_mhz_seeds=frequencies,
        estimated_ns_at_12mhz=metrics["cycles"] * 1000 / 12,
        estimated_ns_at_median_fmax=metrics["cycles"] * 1000 / fmax,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", default="veximc")
    parser.add_argument("--cc", default="gcc")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--simulate-only", action="store_true")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--route-seeds", type=int, default=3)
    args = parser.parse_args()
    compiler = shutil.which(args.compiler)
    if not compiler or args.jobs < 1 or args.route_seeds < 1:
        parser.error("provide a Vexim compiler and positive job and seed counts")
    directory = args.output.resolve()
    rtl_directory = directory / "shared-rtl"
    rtl_directory.mkdir(parents=True, exist_ok=True)
    reference_rtl(rtl_directory, str(Path(compiler).absolute()))
    run(rtl_directory, "window-test-build", "iverilog", "-g2012", "-s", "window_tb",
        "-o", "window-test.sim", "window.sv", str(HERE / "window_tb.sv"))
    if not run(rtl_directory, "window-test", "vvp", "window-test.sim").startswith("PASS: "):
        raise RuntimeError("Streaming window unit test did not complete")

    cpuinfo = Path("/proc/cpuinfo")
    model = re.search(r"^model name\s*:\s*(.+)$", cpuinfo.read_text(), re.MULTILINE) if cpuinfo.exists() else None
    result = {"native_cpu": model[1] if model else None, "workloads": {}}
    expected, samples = expected_workloads()
    for workload, overlap in WORKLOADS.items():
        work = directory / workload
        work.mkdir(parents=True, exist_ok=True)
        metrics = {"checksum": f"{expected[workload]:08x}"}
        metrics["native"] = native(work, overlap, expected[workload], args.cc)
        for name, offload in VARIANTS.items():
            variant = work / name
            prepare(variant, rtl_directory, overlap, offload)
            metrics[name] = simulate(variant, expected[workload], samples, offload, overlap)
        metrics["cycle_speedup"] = metrics["cpu"]["cycles"] / metrics["offload"]["cycles"]
        result["workloads"][workload] = metrics
    if not args.simulate_only:
        for workload, metrics in result["workloads"].items():
            for name, offload in VARIANTS.items():
                physical(directory / workload / name, metrics[name], offload, args.jobs, args.route_seeds)
    rendered = json.dumps(result, indent=2) + "\n"
    (directory / "results.json").write_text(rendered)
    print(rendered, end="")


if __name__ == "__main__":
    main()
