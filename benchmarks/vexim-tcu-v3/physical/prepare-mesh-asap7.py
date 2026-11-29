"""Prepare the v3 mesh for technology mapping against ASAP7 macro abstracts."""
import argparse
from pathlib import Path
import shutil

BENCH = Path(__file__).resolve().parent.parent
NAME = "vexim_tcu_v3"
RAM = "fakeram_2048x128"


def prepare(generated, out, orfs):
    out.mkdir(parents=True, exist_ok=True)
    for source in (generated / f"{NAME}_mac.sv", generated / "gelu_q4.svh", BENCH / "mesh.sv"):
        shutil.copyfile(source, out / source.name)
    platform = orfs / "flow/platforms/asap7"
    lef = platform / "lef" / f"{RAM}.lef"
    liberty = platform / "lib/NLDM" / f"{RAM}.lib"
    abstract = platform / "verilog" / f"{RAM}.sv"
    for file in (lef, liberty, abstract):
        if not file.is_file():
            raise FileNotFoundError(file)
    sdc = out / "constraint.sdc"
    sdc.write_text("""create_clock -name clk -period 1600 [get_ports clk]
set_input_delay -clock clk 160 [lsearch -all -inline -not -exact [all_inputs] [get_ports clk]]
set_output_delay -clock clk 160 [all_outputs]
""")
    config = {
        "DESIGN_NICKNAME": NAME, "DESIGN_NAME": NAME, "PLATFORM": "asap7",
        "SYNTH_HDL_FRONTEND": "slang", "VERILOG_DEFINES": "-DTCU_ASAP7_SRAM",
        "VERILOG_FILES": " ".join(map(str, (out / f"{NAME}_mac.sv", out / "mesh.sv", abstract))),
        "VERILOG_INCLUDE_DIRS": out, "ADDITIONAL_LEFS": lef, "ADDITIONAL_LIBS": liberty,
        "SDC_FILE": sdc, "CORE_UTILIZATION": 35, "MACRO_PLACE_HALO": "5 5",
        "GDS_ALLOW_EMPTY": RAM,
    }
    (out / "config.mk").write_text("".join(f"export {key} = {value}\n" for key, value in config.items()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("generated", type=Path, help="directory with the compiled Vexim Mac and LUT")
    parser.add_argument("output", type=Path)
    parser.add_argument("--orfs", type=Path, required=True)
    opts = parser.parse_args()
    prepare(opts.generated.resolve(), opts.output.resolve(), opts.orfs.resolve())
