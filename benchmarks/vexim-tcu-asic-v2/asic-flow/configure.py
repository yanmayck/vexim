"""Prepare a reproducible ORFS configuration for the full-size TCU."""
import argparse
from pathlib import Path

from bind_sram import ASAP, SKY, bind

HERE = Path(__file__).resolve().parent


def configure(platform, rtl, output, orfs, openram, period_ns):
    asap = platform == "asap7"
    output.mkdir(parents=True, exist_ok=True)
    sv = output / "tcu-physical.sv"
    sv.write_text(bind(rtl.read_text(), platform))
    period = period_ns if period_ns is not None else (1.2 if asap else 50.0)
    if period <= 0:
        raise ValueError("Clock period must be positive")
    units = period * (1000 if asap else 1)
    sdc = output / "constraint.sdc"
    sdc.write_text(f"""create_clock -name clk -period {units:g} [get_ports clk]
set_input_delay -clock clk {units * .1:g} [lsearch -all -inline -not -exact [all_inputs] [get_ports clk]]
set_output_delay -clock clk {units * .1:g} [all_outputs]
""")
    if asap:
        base = orfs / "flow/platforms/asap7"
        files = {
            "ADDITIONAL_LEFS": base / "lef" / f"{ASAP}.lef",
            "ADDITIONAL_LIBS": base / "lib/NLDM" / f"{ASAP}.lib",
        }
        macro_gds = base / "gds" / f"{ASAP}.gds"
        if macro_gds.is_file():
            files["ADDITIONAL_GDS"] = macro_gds
    else:
        if openram is None:
            raise ValueError("Specify --openram with the sky130_sram_macros checkout")
        base = openram / SKY
        files = {
            "ADDITIONAL_LEFS": base / f"{SKY}.lef",
            "ADDITIONAL_LIBS": base / f"{SKY}_TT_1p8V_25C.lib",
            "ADDITIONAL_GDS": base / f"{SKY}.gds",
            "PDN_TCL": HERE / "sky130-pdn.tcl",
        }
    for path in files.values():
        if not path.is_file():
            raise FileNotFoundError(path)
    vars_ = {
        "DESIGN_NICKNAME": "vexim_tcu_v2",
        "DESIGN_NAME": "vexim_tcu_v2",
        "PLATFORM": platform,
        "VERILOG_FILES": sv,
        "SDC_FILE": sdc,
        "DIE_AREA": "0 0 550 460" if asap else "0 0 8400 6300",
        "CORE_AREA": "5 5 545 455" if asap else "25 25 8375 6275",
        "PLACE_DENSITY": "0.35",
        "RTLMP_MIN_CHANNEL_SIZE": "20 20" if asap else "32 32",
        **files,
    }
    if asap and "ADDITIONAL_GDS" not in files:
        # Abstract SRAM has no foundry stream view. ORFS emits the routed
        # top and leaves these cells empty.
        vars_["GDS_ALLOW_EMPTY"] = ASAP
    if not asap:
        vars_["GLOBAL_ROUTE_USE_CUGR"] = 0
        cdl = output / "masters.cdl"
        std_cdl = orfs / "flow/platforms/sky130hd/cdl/sky130hd.cdl"
        cdl.write_text(std_cdl.read_text() + "\n" + (base / f"{SKY}.lvs.sp").read_text())
        vars_["CDL_FILE"] = cdl
    (output / "config.mk").write_text(
        "".join(f"{'override ' if key == 'CDL_FILE' else ''}export {key} = {value}\n" for key, value in vars_.items()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform", choices=("asap7", "sky130hd"))
    parser.add_argument("rtl", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--orfs", required=True, type=Path)
    parser.add_argument("--openram", type=Path)
    parser.add_argument("--period-ns", type=float)
    args = parser.parse_args()
    configure(args.platform, args.rtl.resolve(), args.output.resolve(), args.orfs.resolve(),
              args.openram.resolve() if args.openram else None, args.period_ns)
