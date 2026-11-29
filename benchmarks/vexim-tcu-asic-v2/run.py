"""Compile the generated Vexim and execute the functional benchmark."""
import argparse
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--compiler", default="veximc")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--generate-only", action="store_true")
    parser.add_argument("--physical", choices=("asap7", "sky130hd"),
                        help="Simulate tcu-physical.sv in the configured output directory")
    parser.add_argument("--macro-source", type=Path, help="Verilog model supplied by OpenRAM")
    args = parser.parse_args()
    if args.physical == "sky130hd" and not args.macro_source:
        parser.error("sky130hd requires --macro-source")
    if args.generate_only and args.physical:
        parser.error("--generate-only and --physical are mutually exclusive")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    defines = []
    sources = ["vexim_tcu_v2.sv"]
    if args.physical:
        sources = ["tcu-physical.sv"]
        if args.physical == "asap7":
            sources.append(HERE / "asic-flow/fakeram_model.sv")
        else:
            defines = ["-DTCU_SKY_MODEL"]
            sources.append(args.macro_source.resolve())
    else:
        subprocess.run([sys.executable, HERE / "generate_v2.py", output], check=True)
        subprocess.run([args.compiler, "build", "vexim_tcu_v2.vex", "-o", "vexim_tcu_v2.sv"],
                       cwd=output, check=True)
    if args.generate_only:
        return
    with (output / "verilator-build.log").open("w") as log:
        subprocess.run(["verilator", "--cc", "--exe", "--build", "-j", str(args.jobs),
                        "-Wno-fatal", "--timing", "--timescale", "1ns/1ns",
                        "--top-module", "vexim_tcu_v2", *defines, *sources, HERE / "tb.cpp"],
                       cwd=output, stdout=log, stderr=subprocess.STDOUT, check=True)
    result = subprocess.run(["./obj_dir/Vvexim_tcu_v2"], cwd=output, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    (output / "simulation.log").write_text(result.stdout)
    print(result.stdout, end="")
    result.check_returncode()


if __name__ == "__main__":
    main()
