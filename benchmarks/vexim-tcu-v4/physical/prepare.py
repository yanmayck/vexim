"""Configure bounded ASAP7 mapping for a v4 tile and mesh."""
import argparse
from pathlib import Path
import shutil


def clock_constraint(period_ps, io_delay_ps=None):
    delay = period_ps / 10 if io_delay_ps is None else io_delay_ps
    return f"""create_clock -name clk -period {period_ps} [get_ports clk]
set_input_delay -clock clk {delay:g} [lsearch -all -inline -not -exact [all_inputs] [get_ports clk]]
set_output_delay -clock clk {delay:g} [all_outputs]
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--orfs", type=Path, required=True)
    parser.add_argument("--period-ps", type=int, default=1350)
    parser.add_argument("--cts-period-ps", type=int, default=1350)
    parser.add_argument("--v42", action="store_true", help="map the pipelined v4.2 tile")
    parser.add_argument("--sram-drain", action="store_true", help="map the v4.2 SRAM result buffer")
    parser.add_argument("--registered-io", action="store_true", help="map the registered v4.2 tile interface")
    parser.add_argument("--v5", action="store_true", help="map the v5 32×32 tile")
    parser.add_argument("--v51", action="store_true", help="map the v5.1 clock-gated tile")
    args = parser.parse_args()
    args.v5 = args.v5 or args.v51
    if args.v5:
        args.v42 = args.sram_drain = args.registered_io = True
    if args.period_ps <= 0 or args.cts_period_ps <= 0:
        parser.error("clock periods must be positive")
    if args.sram_drain and not args.v42:
        parser.error("--sram-drain requires --v42")
    if args.registered_io and not args.v42:
        parser.error("--registered-io requires --v42")

    bench = Path(__file__).resolve().parents[1]
    platform = args.orfs.resolve() / "flow/platforms/asap7"
    macros = ["fakeram_512x128" if args.v42 else "fakeram_2048x128"]
    if args.sram_drain:
        macros.append("fakeram7_64x256")
    if args.v51:
        macros.append("fakeram_256x128")
    icg = "ICGx1_ASAP7_75t_R"
    sources = ("tile.sv", "tile_v42.sv") if args.v42 else ("tile.sv", "mesh.sv")
    if args.registered_io and not args.v5:
        sources += ("tile_v42_io.sv",)
    prefix = "vexim_tcu_v5" if args.v5 else "vexim_tcu_v42" if args.v42 else "vexim_tcu_v4"
    for top in (("tile",) if args.v42 else ("tile", "mesh")):
        output = args.output.resolve() / top
        output.mkdir(parents=True, exist_ok=True)
        for source in sources:
            shutil.copyfile(bench / source, output / source)
        icg_def = output / "icg.sv"
        icg_def.write_text(f"(* blackbox *) module {icg}(input CLK, ENA, SE, output GCLK); endmodule\n")
        sdc = output / "clock.sdc"
        io_delay = 135 if args.v51 else None
        sdc.write_text(clock_constraint(args.period_ps, io_delay))
        design = f"{prefix}_{top}"
        if args.registered_io and not args.v5:
            design += "_io"
        lefs = [platform / "lef" / f"{macro}.lef" for macro in macros]
        libs = [platform / "lib/NLDM" / f"{macro}.lib" for macro in macros]
        ram_defs = [platform / "verilog" / f"{macro}.sv" for macro in macros if macro != "fakeram_256x128"]
        if args.v51:
            scale_ram_def = output / "fakeram_256x128.sv"
            scale_ram_def.write_text("""(* blackbox *) module fakeram_256x128(
    input clk, ce_in, we_in, input [7:0] addr_in,
    input [127:0] wd_in, output [127:0] rd_out);
endmodule
""")
            ram_defs.append(scale_ram_def)
        for required in lefs + libs + ram_defs:
            if not required.is_file():
                raise FileNotFoundError(required)
        verilog_files = [output / source for source in sources] + [icg_def] + ram_defs
        if args.v5:
            wrapper = output / "v5_tile.sv"
            shutil.copyfile(bench.parent / "vexim-tcu-v5/tile.sv", wrapper)
            verilog_files.append(wrapper)
        if args.v51:
            pe = output / "pe_v51.sv"
            shutil.copyfile(bench.parent / "vexim-tcu-v5/pe_v51.sv", pe)
            verilog_files.append(pe)
            canonicalize = output / "share-pe.tcl"
            canonicalize.write_text(f"yosys read_verilog -sv -overwrite {{{pe}}}\n")
        config = {
            "DESIGN_NICKNAME": f"{design}_sram_drain" if args.sram_drain else design,
            "DESIGN_NAME": design, "PLATFORM": "asap7",
            "SYNTH_HDL_FRONTEND": "slang", "VERILOG_DEFINES": "-DTCU4_ASAP7",
            "SYNTH_BLACKBOXES": icg,
            "SYNTH_MEMORY_MAX_BITS": 8192,
            "ADDER_MAP_FILE": "",
            "VERILOG_FILES": " ".join(map(str, verilog_files)),
            "SDC_FILE": sdc, "GDS_ALLOW_EMPTY": "|".join(macros), "SLEW_MARGIN": 35,
            "HOLD_SLACK_MARGIN": 20, "MACRO_PLACE_HALO": "5 5",
            # IR analysis is separate from extraction and OpenSTA power.
            "PWR_NETS_VOLTAGES": "", "GND_NETS_VOLTAGES": "",
            "ADDITIONAL_LEFS": " ".join(map(str, lefs)),
            "ADDITIONAL_LIBS": " ".join(map(str, libs)),
        }
        if top == "tile":
            # Avoid retaining buffers inserted while macros and cells are
            # still far apart. Detailed resizing and GRT repair remain enabled.
            cts = output / "cts-clock.tcl"
            cts.write_text(clock_constraint(args.cts_period_ps, io_delay))
            config.update(DIE_AREA="0 0 400 370", CORE_AREA="5 5 395 365", PLACE_DENSITY="0.45",
                          GPL_TIMING_DRIVEN=0, PRE_CTS_TCL=cts)
            if args.v42:
                config.update(DIE_AREA="0 0 435 420", CORE_AREA="5 5 430 415")
            if args.sram_drain:
                config["VERILOG_DEFINES"] += " -DTCU4_SRAM_DRAIN"
            if args.registered_io:
                config.update(RTLMP_MIN_CHANNEL_SIZE=12, RTLMP_PIN_AWARE_CHANNELS=0)
            if args.v5:
                config.update(DIE_AREA="0 0 650 650", CORE_AREA="8 8 642 642", PLACE_DENSITY="0.62",
                              PLACE_PINS_ARGS="-min_distance 0.34", SYNTH_KEEP_MODULES="tcu4_pe", ENABLE_DPO=0,
                              SKIP_CTS_REPAIR_TIMING=1)
            if args.v51:
                config["VERILOG_DEFINES"] += " -DTCU5_V51"
                config.update(SYNTH_KEEP_MODULES="tcu51_pe", SYNTH_SLANG_ARGS="--blackboxed-module tcu51_pe",
                              SYNTH_CANONICALIZE_TCL=canonicalize, SLEW_MARGIN=15,
                              CTS_ARGS="-sink_clustering_enable -repair_clock_nets -balance_levels")
        else:
            # Map the NoC independently and link the actual mapped tile four times.
            config["SYNTH_BLACKBOXES"] = f"{icg} vexim_tcu_v4_tile"
        config_text = "".join(f"export {key} = {value}\n" for key, value in config.items())
        if args.registered_io:
            # Extend the platform exclusions with the cell whose own GDS fails GATE.ACTIVE.S.4.
            config_text += "override export DONT_USE_CELLS = *x1p*_ASAP7* *xp*_ASAP7* SDF* ICG* AO211x2_ASAP7*\n"
        (output / "config.mk").write_text(config_text)


if __name__ == "__main__":
    main()
