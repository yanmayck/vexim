"""Compare an upstream HPDcache MSHR with a Vexim-generated lookup."""
import argparse
import hashlib
import json
import re
import shlex
import shutil
import subprocess
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REVISION = "40d2897eda70644df2eb857efd9fa573eaacafab"
ARCHIVE_SHA256 = "732adbbf7b0e089ec4aad6eac0f99a25345ac971ea410638d5fa350a2ccaad56"
PROFILES = [(1, 1), (1, 4), (8, 2)]


def run(directory, label, *args):
    log = directory / f"{label}.log"
    with log.open("w") as stream:
        result = subprocess.run(args, cwd=directory, stdout=stream, stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError(f"{label} exited {result.returncode}. See {log}")
    return log.read_text()


def prepare(directory, archive, compiler):
    if hashlib.sha256(archive.read_bytes()).hexdigest() != ARCHIVE_SHA256:
        raise ValueError("HPDcache source archive SHA-256 mismatch")
    with tarfile.open(archive) as data:
        data.extractall(directory, filter="data")
    source = directory / f"cv-hpdcache-{REVISION}" / "rtl" / "src"
    original = (source / "hpdcache_mshr.sv").read_text()
    match = re.search(r"(?m)^    always_comb\s*\n    begin : hit_comb\b.*?^    end\n",
                      original, re.DOTALL)
    if not match or original.count("module hpdcache_mshr\n") != 1:
        raise ValueError("Unexpected upstream MSHR lookup structure")
    patched = original[:match.start()] + (HERE / "probe_block.svh").read_text() + original[match.end():]
    (directory / "hpdcache_mshr_patched.sv").write_text(patched)
    renamed = patched.replace("module hpdcache_mshr\n", "module hpdcache_mshr_vexim\n", 1)
    (directory / "hpdcache_mshr_vexim.sv").write_text(renamed)
    run(directory, "vexim", compiler, "build", str(HERE / "probe.vxm"), "-o", "probe.sv")
    return source


def compare_probe(directory):
    shutil.copyfile(HERE / "probe_compare.sv", directory / "probe_compare.sv")
    read = "read_verilog -sv probe.sv probe_compare.sv; "
    run(directory, "probe-proof", "yosys", "-Q", "-p",
        read + "prep -top prove_probe -flatten; sat -verify -prove equivalent 1")
    counts = {}
    for top in ("baseline_probe", "vexim_probe"):
        run(directory, top, "yosys", "-Q", "-p",
            read + f"synth_ice40 -top {top}; check -assert; write_json {top}.json")
        cells = json.loads((directory / f"{top}.json").read_text())["modules"][top]["cells"]
        counts[top] = sum(cell["type"] == "SB_LUT4" for cell in cells.values())
    return counts


def elaborate_cache(directory, source):
    root = source.parent.parent
    tb = root / "rtl" / "tb"
    build_plan = run(directory, "upstream-build-plan", "make", "-C", str(tb), "-n",
                     "verilate", "SYSTEMC_LIBDIR=/usr/lib")
    recipe, = (line for line in build_plan.replace("\\\n", " ").splitlines()
               if line.startswith("verilator --sc "))
    defines = [flag for flag in shlex.split(recipe) if flag.startswith("-DCONF_")]
    rtl_files = (root / "rtl" / "hpdcache.Flist").read_text().replace(
        "${HPDCACHE_DIR}/rtl/src/hpdcache_mshr.sv", str(directory / "hpdcache_mshr_patched.sv"))
    (directory / "patched.f").write_text(rtl_files.replace("${HPDCACHE_DIR}", str(root)))
    files = (tb / "hpdcache.vlt.Flist").read_text().replace(
        "-F ${HPDCACHE_DIR}/rtl/hpdcache.Flist", "-f patched.f")
    files = files.replace("${HPDCACHE_DIR}", str(root)).replace(
        "\nhpdcache_wrapper.sv\n", f"\n{tb / 'hpdcache_wrapper.sv'}\n")
    (directory / "cache.f").write_text(files)
    run(directory, "cache-elaboration", "verilator", "--lint-only", "--timing", "-Wno-fatal",
        "--top-module", "hpdcache_wrapper", *defines, "-f", "cache.f", "probe.sv")


def simulate(directory, source, sets, ways, jobs):
    label = f"{sets}x{ways}"
    common = source / "common"
    models = common / "macros" / "behav"
    run(directory, f"{label}-build", "verilator", "--binary", "--timing", "--assert", "-Wno-fatal",
        "--top-module", "tb", "-j", str(jobs), "-GSETS=" + str(sets), "-GWAYS=" + str(ways),
        "--Mdir", f"obj-{label}", str(source / "hpdcache_pkg.sv"),
        str(common / "hpdcache_regbank_wbyteenable_1rw.sv"),
        str(common / "hpdcache_sram_wbyteenable.sv"),
        str(models / "hpdcache_sram_wbyteenable_1rw.sv"),
        str(source / "hpdcache_mshr.sv"), "hpdcache_mshr_vexim.sv", "probe.sv", str(HERE / "tb.sv"))
    log = run(directory, label, f"./obj-{label}/Vtb")
    workloads = {}
    for name, cycles, misses, peak in re.findall(r"^WORKLOAD (\w+) (\d+) (\d+) (\d+)$", log, re.MULTILINE):
        workloads[name] = {"cycles": int(cycles), "misses": int(misses), "peak_pending": int(peak)}
    if set(workloads) != {"dependent", "independent", "bank_conflict"} or "PASS" not in log.splitlines():
        raise RuntimeError(f"Incomplete workload suite for {label}")
    return workloads


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--compiler", default="veximc")
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args()
    compiler_path = shutil.which(args.compiler)
    if compiler_path is None or args.jobs <= 0:
        parser.error("provide a valid Vexim compiler and a positive job count")
    directory = args.output.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    source = prepare(directory, args.archive.resolve(), str(Path(compiler_path).absolute()))
    elaborate_cache(directory, source)
    results = {"hpdcache_revision": REVISION, "probe_lut4": compare_probe(directory), "profiles": {}}
    for sets, ways in PROFILES:
        workloads = simulate(directory, source, sets, ways, args.jobs)
        results["profiles"][f"{sets}x{ways}"] = workloads
    rendered = json.dumps(results, indent=2) + "\n"
    (directory / "results.json").write_text(rendered)
    print(rendered, end="")


if __name__ == "__main__":
    main()
