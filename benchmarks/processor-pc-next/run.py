"""Run identical firmware on RV64 CVA6 with the upstream and Vexim cache lookups."""
import argparse
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
from hashlib import sha256
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
BASE = HERE.parent / "rv32-pipeline"
HPD = HERE.parent / "hpdcache-mshr"
ARCHIVES = {
    "cva6": ("openhwgroup/cva6", "17e2ce1a1edbcf5f5d057b0cf108bdc19e998fbd",
             "7de31cb090ddaeba20045658588e136c2fd1e441acead9295d55617294b957ae"),
    "cvfpu": ("openhwgroup/cvfpu", "3eb6afeab2cb33f7d8689222955d0171aeb3a801",
              "77758277604baca1feac62014e2d2df3772025180b3a817a5b1a89c78b7710a5"),
    "hpdcache": ("openhwgroup/cv-hpdcache", "40d2897eda70644df2eb857efd9fa573eaacafab",
                 "732adbbf7b0e089ec4aad6eac0f99a25345ac971ea410638d5fa350a2ccaad56"),
    "mvp": ("pulp-platform/fpu_div_sqrt_mvp", "86e1f558b3c95e91577c41b2fc452c86b04e85ac",
            "2647be453d3dbb7315d7018235ab64b9178ed387c3ff0d2f48d106bac6ab2ece"),
}
TARGET = "profile_perf64_axi"


def load_module(name, path):
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(directory, label, command, env=None):
    log = directory / f"{label}.log"
    with log.open("w") as stream:
        result = subprocess.run(command, cwd=directory, stdout=stream, stderr=subprocess.STDOUT,
                                env=env)
    if result.returncode != 0:
        raise RuntimeError(f"{label} exited {result.returncode}. See {log}")
    return log.read_text()


def fetch_archives(downloads):
    downloads.mkdir(parents=True, exist_ok=True)
    for name, (repo, revision, digest) in ARCHIVES.items():
        path = downloads / f"{name}.tar.gz"
        if not path.exists():
            temp = path.with_suffix(".tmp")
            url = f"https://codeload.github.com/{repo}/tar.gz/{revision}"
            subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location", "--retry",
                            "2", "--output", str(temp), url], check=True)
            if sha256(temp.read_bytes()).hexdigest() != digest:
                raise ValueError(f"SHA-256 mismatch for {temp}")
            temp.replace(path)
        elif sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"SHA-256 mismatch for {path}")


def extract(downloads, key, output):
    path = downloads / f"{key}.tar.gz"
    if sha256(path.read_bytes()).hexdigest() != ARCHIVES[key][2]:
        raise ValueError(f"SHA-256 mismatch for {path}")
    output.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path) as archive:
        for member in archive:
            _, sep, relative = member.name.partition("/")
            if sep and relative:
                member.name = relative
                archive.extract(member, output, filter="data")


def make_integer_simulation_copy(cva6):
    # These fields were wired up in CVA6 before its HPDcache pin included them.
    # The AXI testbench ignores cache attributes, while wr_policy_hint still
    # selects write-through / write-back as in the source.
    adapter = cva6 / "core/cache_subsystem"
    unavailable = re.compile(r"^\s*(?:assign .*?(?:\.bufferable|\.mem_req_bufferable)\s*=|bufferable:)")
    changes = {"cva6_hpdcache_if_adapter.sv": 12,
               "cva6_hpicache_if_adapter.sv": 3,
               "cva6_hpdcache_subsystem_axi_arbiter.sv": 2}
    for name, expected in changes.items():
        path = adapter / name
        lines = path.read_text().splitlines(keepends=True)
        remaining = [line for line in lines if not unavailable.match(line)]
        if len(lines) - len(remaining) != expected:
            raise ValueError(f"Unexpected CVA6/HPDcache interface seams in {name}")
        path.write_text("".join(remaining))

    config = cva6 / f"config/target/{TARGET}/rtl_cfg_pkg.sv"
    integer_rtl, changed = re.subn(r"(\bRV[FD]: bit'\()1(\))", r"\g<1>0\2", config.read_text())
    if changed != 2:
        raise ValueError("Missing F/D profile flags")
    config.write_text(integer_rtl)


def build_simulation(directory, cva6, hpdcache, jobs, variant, sources=()):
    env = dict(os.environ, CVA6_REPO_DIR=str(cva6), HPDCACHE_DIR=str(hpdcache), TARGET_CFG=TARGET)
    obj = directory / f"obj-{variant}"
    run(directory, f"{variant}-build", [
        "verilator", "--binary", "--timing", "--assert", "-Wno-fatal", "--top-module", "tb",
        "-j", str(jobs), "--Mdir", str(obj), "-f", str(cva6 / "core/Flist.cva6"),
        str(HERE / "tb.sv"), *map(str, sources),
    ], env=env)
    return obj / "Vtb"


def expected_mix64(seed):
    mask = (1 << 64) - 1
    table = []
    state = (seed << 32) | 0xB97F4A7C
    for _ in range(2048):
        state ^= (state << 13) & mask
        state ^= state >> 7
        state ^= (state << 17) & mask
        table.append(state)
    total = mixed = 0
    for i in range(4096):
        a = table[(i * 6151 + 1709) % 2048]
        b = table[(i * 5147 + 1201) % 2048]
        total = (total + a * 0x9E3779B97F4A7C15) & mask
        mixed ^= ((b << (i % 64)) | (b >> ((-i) % 64))) & mask
    mixed ^= total
    return (mixed ^ (mixed >> 32)) & 0xFFFFFFFF


def firmware(directory, source, selection):
    run(directory, "firmware", [
        "riscv64-linux-gnu-gcc", "-O2", "-march=rv64imac_zicsr", "-mabi=lp64", "-mcmodel=medany",
        "-ffreestanding", "-nostdlib", "-static", "-fno-pie", "-msmall-data-limit=0",
        f"-Wl,--build-id=none,--no-relax,-T,{HERE / 'firmware.ld'}", f"-DWORKLOAD={selection}",
        str(HERE / "start.S"), str(source), "-o", "firmware.elf",
    ])
    run(directory, "objcopy", ["riscv64-linux-gnu-objcopy", "-O", "binary", "firmware.elf", "firmware.bin"])
    data = (directory / "firmware.bin").read_bytes()
    image = struct.iter_unpack("<Q", data + bytes(-len(data) % 8))
    path = directory / "firmware.hex"
    path.write_text("".join(f"{word:016x}\n" for word, in image))
    return path


def native(directory, source, selection, expected):
    run(directory, "native-build", ["gcc", "-O2", f"-DWORKLOAD={selection}", str(source),
                                    str(BASE / "native.c"), "-o", "native"])
    log = run(directory, "native", ["./native"])
    checksum = re.search(r"^CHECKSUM ([0-9a-f]{8})$", log, re.MULTILINE)
    samples = [float(x) for x in re.findall(r"^NS_PER_RUN (\d+\.\d+)$", log, re.MULTILINE)]
    if checksum is None or int(checksum[1], 16) != expected or len(samples) != 5:
        raise RuntimeError(f"Native checksum or timing invalid in {directory}")
    return {"median_ns": median(samples), "samples_ns": samples}


def simulate(directory, executable, variant, image, latency, expected):
    log = run(directory, f"{variant}-{latency}",
              [str(executable), f"+firmware={image}", f"+latency={latency}", "+axi_trace"])
    result = re.search(r"^RESULT ([0-9a-f]{8}) (\d+) (\d+) (\d+) (\d+)$", log, re.MULTILINE)
    events = [line for line in log.splitlines() if line.startswith("AXI ")]
    if result is None or int(result[1], 16) != expected or not events:
        raise RuntimeError(f"Wrong {variant} RTL checksum or missing AXI trace in {directory}")
    metrics = dict(zip(("cycles", "retired", "axi_reads", "peak_queued_reads"),
                       map(int, result.groups()[1:])))
    return metrics, events


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--downloads", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fetch", action="store_true")
    mode.add_argument("--output", type=Path)
    parser.add_argument("--compiler", default="veximc")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--stock-only", action="store_true")
    args = parser.parse_args()
    downloads = args.downloads.resolve()
    if args.fetch:
        fetch_archives(downloads)
        return
    compiler = shutil.which(args.compiler)
    if args.output is None or args.jobs < 1:
        parser.error("provide an output directory and positive job count")
    if not args.stock_only and compiler is None:
        parser.error("the Vexim variant requires veximc")

    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    rv32 = load_module("rv32_workloads", BASE / "run.py")
    checksums = rv32.expected_checksums()
    checksums["mix64"] = expected_mix64(rv32.SEED)
    workloads = [(name, BASE / "workload.c", index) for name, index in rv32.WORKLOADS.items()]
    workloads.append(("mix64", HERE / "mix64.c", 0))
    cpuinfo = Path("/proc/cpuinfo")
    cpu = re.search(r"^model name\s*:\s*(.+)$", cpuinfo.read_text(), re.MULTILINE) if cpuinfo.exists() else None
    results = {"profile": TARGET, "isa": "rv64imac_zicsr", "native_cpu": cpu[1] if cpu else None,
               "source_revisions": {name: revision for name, (_, revision, _) in ARCHIVES.items()},
               "workloads": {}}

    images = {}
    for name, source, selection in workloads:
        directory = output / name
        directory.mkdir(parents=True, exist_ok=True)
        expected = checksums[name]
        images[name] = firmware(directory, source, selection)
        results["workloads"][name] = {"checksum": f"{expected:08x}",
                                     "native": native(directory, source, selection, expected)}

    cva6 = output / "cva6"
    extract(downloads, "cva6", cva6)
    extract(downloads, "cvfpu", cva6 / "core/cvfpu")
    extract(downloads, "mvp", cva6 / "core/cvfpu/src/fpu_div_sqrt_mvp")
    make_integer_simulation_copy(cva6)
    hpd = output / "hpdcache"
    extract(downloads, "hpdcache", hpd)
    stock = build_simulation(output, cva6, hpd, args.jobs, "stock")
    candidate = None
    if not args.stock_only:
        patch = load_module("mshr_integration", HPD / "run.py")
        patched = output / "probe"
        patched.mkdir(exist_ok=True)
        patch.prepare(patched, downloads / "hpdcache.tar.gz", str(Path(compiler).absolute()))
        hpd_vexim = output / "hpdcache-vexim"
        extract(downloads, "hpdcache", hpd_vexim)
        shutil.copyfile(patched / "hpdcache_mshr_patched.sv", hpd_vexim / "rtl/src/hpdcache_mshr.sv")
        candidate = build_simulation(output, cva6, hpd_vexim, args.jobs, "vexim", (patched / "probe.sv",))
    for name, image in images.items():
        directory = output / name
        case = results["workloads"][name]
        for latency in (8, 32):
            metrics, stock_events = simulate(directory, stock, "stock", image, latency, checksums[name])
            entry = case.setdefault("axi_latency_cycles", {}).setdefault(str(latency), {})
            entry["stock"] = metrics
            if candidate is not None:
                modified, vexim_events = simulate(directory, candidate, "vexim", image, latency, checksums[name])
                entry["vexim"] = modified
                if metrics != modified or stock_events != vexim_events:
                    raise RuntimeError(f"Stock and modified CVA6 diverged in {name} at latency {latency}")
                entry["matched_axi_events"] = len(stock_events)
    rendered = json.dumps(results, indent=2) + "\n"
    (output / "results.json").write_text(rendered)
    print(rendered, end="")


if __name__ == "__main__":
    main()
