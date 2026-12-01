"""Project a v4.2 board from RTL, tile STA and an isolated SRAM power probe."""
import argparse
import hashlib
import json
from pathlib import Path
import re

from measure import budget, digest, read_json

REGULATOR = 0.88
BOARD_W = 2.45
SYSTEM_STATIC_W = 0.85
LPDDR_W_PER_GB_S = 0.16
LPDDR_GB_S = 32
L2_BANK_BYTES = 256 * 32
L2_CONTROLLER_STATIC_W = 0.010
L2_CONTROLLER_DYNAMIC_AT_REFERENCE_W = 0.050
L2_PORT_EFFICIENCY = 0.75
HOST_W = 0.25
MEMORY_ACTIVE_W = 0.45
MEMORY_STANDBY_W = 0.17
GATABLE_IDLE_FRACTION = 0.75
NOC_STANDBY_W = 0.05
NOC_DYNAMIC_AT_REFERENCE_W = 0.10


def power_total(text):
    match = re.search(r"^Total\s+([eE.+\-\d]+)\s+([eE.+\-\d]+)\s+([eE.+\-\d]+)\s+([eE.+\-\d]+)", text, re.M)
    if not match:
        raise ValueError("OpenSTA power table is missing")
    return dict(zip(("internal_w", "switching_w", "leakage_w", "total_w"), map(float, match.groups())))


def physical(build, variant):
    tile = build / "asap7/tile"
    config = (tile / "config.mk").read_text()
    design = re.search(r"^export DESIGN_NICKNAME = (\w+)$", config, re.M).group(1)
    scope = Path("asap7") / design / variant
    orfs = tile / "orfs"
    logs, results = orfs / "logs" / scope, orfs / "results" / scope
    final = read_json(logs / "6_report.json")
    power_log = logs / "power.log"
    global_route_log = logs / "5_1_grt.log"
    if not global_route_log.is_file():
        global_route_log = logs.parent / "base/5_1_grt.log"
    overflows = []
    if global_route_log.is_file():
        overflows = re.findall(r"^Total\s+\d+\s+\d+\s+[.\d]+%\s+\d+\s*/\s*\d+\s*/\s*(\d+)",
                               global_route_log.read_text(), re.M)
    memory_peaks = {}
    for stage in ("grt", "finish", "repair"):
        stage_log = build / f"tile-{stage}.log"
        if stage_log.is_file():
            peaks = re.findall(r"TCU4 sampled aggregate RSS peak: (\d+) KiB", stage_log.read_text())
            if peaks:
                memory_peaks[stage] = max(map(int, peaks))
    power_by_activity = {}
    sweep = None
    if final and power_log.is_file() and (results / "6_final.spef").is_file():
        metrics, prefix, origin = final, "finish", "extracted SPEF and OpenSTA activity 0.10"
    else:
        metrics = read_json(logs / "5_1_grt.json")
        if not metrics:
            raise ValueError("Run global routing or the extracted tile audit before projecting its power")
        power_log = logs / "power-grt.log"
        prefix, origin = "globalroute", "estimated global-route parasitics and ORFS default power"
    if power_log.is_file():
        power_text = power_log.read_text()
        for activity, activity_text in re.findall(
            r"TCU_ACTIVITY activity=([.\d]+)(.*?)(?=TCU_ACTIVITY|\Z)", power_text, re.S
        ):
            power_by_activity[activity] = power_total(activity_text)
        power = power_by_activity["0.10"]
        period = float(re.search(r"TCU_OPERATING_POINT period_ps=([.\d]+)", power_text).group(1))
        if prefix == "globalroute":
            origin = "estimated global-route parasitics and OpenSTA activity 0.10"
        confirmed = re.search(r"^TCU_800 setup=([\-+.eE\d]+) hold=([\-+.eE\d]+) slew=(\d+)", power_text, re.M)
        if confirmed:
            setup, hold, slew = confirmed.groups()
            sweep = {"setup_slack_ps": float(setup), "hold_slack_ps": float(hold),
                     "max_transition_violations": int(slew)}
    else:
        power = {
            "internal_w": metrics["globalroute__power__internal__total"],
            "switching_w": metrics["globalroute__power__switching__total"],
            "leakage_w": metrics["globalroute__power__leakage__total"],
            "total_w": metrics["globalroute__power__total"],
        }
        sdc = (results / "5_1_grt.sdc").read_text()
        period = float(re.search(r"^create_clock -name clk -period ([.\d]+)", sdc, re.M).group(1))
    return {
        "variant": variant,
        "source": origin,
        "period_ps": period,
        "power": power,
        "power_by_activity": power_by_activity,
        "die_um2": metrics[f"{prefix}__design__die__area"],
        "standard_cells": metrics[f"{prefix}__design__instance__count__stdcell"],
        "macros": metrics[f"{prefix}__design__instance__count__macros"],
        "synthesis": read_json(logs / "1_synth.json") or read_json(logs.parent / "base/1_synth.json"),
        "setup_slack_ps": metrics[f"{prefix}__timing__setup__ws"],
        "hold_slack_ps": metrics[f"{prefix}__timing__hold__ws"],
        "fmax_hz": metrics[f"{prefix}__timing__fmax"],
        "setup_violations": metrics.get(f"{prefix}__timing__drv__setup_violation_count"),
        "hold_violations": metrics.get(f"{prefix}__timing__drv__hold_violation_count"),
        "max_transition_violations": metrics[f"{prefix}__timing__drv__max_slew"],
        "max_capacitance_violations": metrics[f"{prefix}__timing__drv__max_cap"],
        "timing_at_800_mhz": sweep,
        "global_route_overflow_tracks": int(overflows[-1]) if overflows else None,
        "memory_peaks_aggregate_rss_kib": memory_peaks,
        "route_violations": read_json(logs / "5_2_route.json").get("detailedroute__route__drc_errors"),
        "artifact_sha256": {name: digest(results / name) for name in ("6_final.gds", "6_final.def", "6_final.spef")},
        "mapped_rtl_source_sha256": hashlib.sha256((build / "asap7/tile/tile_v42.sv").read_bytes()).hexdigest(),
    }


def l2_cost(build, platform, slot_bytes):
    power = power_total((build / "l2-power.log").read_text())
    lef = platform / "lef/fakeram7_256x256.lef"
    sides = re.search(r"\bSIZE ([.\d]+) BY ([.\d]+)", lef.read_text()).groups()
    bank_area_um2 = float(sides[0]) * float(sides[1])
    per_slot = (slot_bytes + L2_BANK_BYTES - 1) // L2_BANK_BYTES
    banks = 2 * per_slot
    return {
        "organization": "two slots, one bank set reads and the other accepts LPDDR refill",
        "macro": "fakeram7_256x256",
        "bank_reference_mhz": 1000 / 1.35,
        "bank_power": power,
        "direct_lef_footprint_mm2": banks * bank_area_um2 / 1e6,
        "slots": 2, "banks": banks, "slot_bytes": slot_bytes,
        "read_bytes_per_clock": per_slot * 32 * L2_PORT_EFFICIENCY,
        "port_efficiency_assumption": L2_PORT_EFFICIENCY,
        "controller_static_allowance_w": L2_CONTROLLER_STATIC_W,
        "controller_dynamic_allowance_at_reference_w": L2_CONTROLLER_DYNAMIC_AT_REFERENCE_W,
        "static_w": power["leakage_w"] * banks + L2_CONTROLLER_STATIC_W,
        "dynamic_at_reference_w": (power["total_w"] - power["leakage_w"]) * banks + L2_CONTROLLER_DYNAMIC_AT_REFERENCE_W,
    }


def project(work, physical_tile, l2, count, gated=False):
    f0 = 1e12 / physical_tile["period_ps"]
    operations = work["logical_dense_ops"]
    external_bytes = work["lpddr_read_bytes"] + work["lpddr_write_bytes"]
    intensity = operations / external_bytes
    tile_static = count * physical_tile["power"]["leakage_w"]
    tile_dynamic = count * (physical_tile["power"]["total_w"] - physical_tile["power"]["leakage_w"])
    l2_dynamic = l2["dynamic_at_reference_w"] * f0 / (l2["bank_reference_mhz"] * 1e6)
    compute_tops = operations * f0 / work["cycles"] * (count / 4) / 1e12
    local_bytes = work["dma_read_bytes"] + work.get("l2_epilogue_bytes", 0)
    local_roof = l2["read_bytes_per_clock"] * f0 * operations / local_bytes / 1e12
    external_roof = LPDDR_GB_S * intensity / 1e3
    fed_tops = min(compute_tops, local_roof)
    ext_gb_s = fed_tops * 1e3 / intensity
    external_dynamic = ext_gb_s * LPDDR_W_PER_GB_S
    system_static = SYSTEM_STATIC_W
    memory_awake = noc_dynamic = 0.0
    if gated:
        memory_headroom = MEMORY_ACTIVE_W - MEMORY_STANDBY_W
        system_static = HOST_W + NOC_STANDBY_W + MEMORY_STANDBY_W + memory_headroom * (1 - GATABLE_IDLE_FRACTION)
        memory_awake = memory_headroom * GATABLE_IDLE_FRACTION * ext_gb_s / LPDDR_GB_S
        noc_dynamic = NOC_DYNAMIC_AT_REFERENCE_W * fed_tops / local_roof
    fixed = system_static + tile_static + l2["static_w"]
    clock_limits = {
        "reference": 1.0,
        "tile_timing": physical_tile["fmax_hz"] / f0,
        "lpddr_bandwidth": external_roof / fed_tops,
        "board_power": max(0, (BOARD_W * REGULATOR - fixed) /
                           (tile_dynamic + l2_dynamic + external_dynamic + memory_awake + noc_dynamic)),
    }
    limiting_clock_factor = min(clock_limits, key=clock_limits.__getitem__)
    fraction = clock_limits[limiting_clock_factor]
    rails = {"shared_system_static_w": system_static, "tile_leakage_w": tile_static,
             "tile_dynamic_w": tile_dynamic * fraction, "l2_static_w": l2["static_w"],
             "l2_dynamic_w": l2_dynamic * fraction, "lpddr_transfer_w": external_dynamic * fraction}
    if gated:
        rails.update(lpddr_phy_awake_above_base_w=memory_awake * fraction,
                     noc_dynamic_w=noc_dynamic * fraction)
    board_w = sum(rails.values()) / REGULATOR
    tops = fed_tops * fraction
    peak_ops_per_cycle = 2048 if work["mode"] == "mx4-2:4" else 1024
    return {
        "tiles": count,
        "tile_die_sum_mm2": count * physical_tile["die_um2"] / 1e6,
        "l2_macro_footprint_mm2": l2["direct_lef_footprint_mm2"],
        "external_ops_per_byte": intensity,
        "nominal_peak_tops": peak_ops_per_cycle * count * f0 / 1e12,
        "nominal_rtl_tops": compute_tops,
        "nominal_l2_roof_tops": local_roof,
        "lpddr_roof_tops": external_roof,
        "tile_clock_mhz": f0 * fraction / 1e6,
        "limiting_clock_factor": limiting_clock_factor,
        "lpddr_gb_s": ext_gb_s * fraction,
        "tops": tops, "board_w": board_w, "tops_per_w": tops / board_w,
        "power_rails_w": rails,
    }


def reserve_l2(l2, bytes_required):
    banks = (bytes_required + L2_BANK_BYTES - 1) // L2_BANK_BYTES
    area = l2["direct_lef_footprint_mm2"] / l2["banks"] * banks
    bank_power = l2["bank_power"]
    return dict(l2, banks=l2["banks"] + banks,
                direct_lef_footprint_mm2=l2["direct_lef_footprint_mm2"] + area,
                static_w=l2["static_w"] + bank_power["leakage_w"] * banks,
                dynamic_at_reference_w=l2["dynamic_at_reference_w"] +
                (bank_power["total_w"] - bank_power["leakage_w"]) * banks)


def edge_projections(work, edge, tile, l2):
    gemm = {mode: {str(n): project(stats, tile, l2, n, gated=True) for n in (32, 64)}
            for mode, stats in work.items()}
    ffn = {}
    for mode, schedules in edge["workloads"].items():
        ffn[mode] = {}
        for schedule, stats in schedules.items():
            workspace = reserve_l2(l2, stats["resident_bytes"])
            ffn[mode][schedule] = {str(n): {
                "fixed": project(stats, tile, workspace, n),
                "gated": project(stats, tile, workspace, n, gated=True),
            } for n in (32, 64)}
    return {
        "gating_assumptions": {"host_w": HOST_W, "lpddr_phy_active_w": MEMORY_ACTIVE_W,
                               "lpddr_phy_standby_w": MEMORY_STANDBY_W,
                               "gatable_idle_fraction": GATABLE_IDLE_FRACTION,
                               "noc_standby_w": NOC_STANDBY_W,
                               "noc_dynamic_at_reference_w": NOC_DYNAMIC_AT_REFERENCE_W},
        "gemm1024_gated": gemm,
        "fused_ffn_board": ffn,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--orfs", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True, help="v4.1 cycle breakdown JSON")
    parser.add_argument("--physical-build", type=Path, help="separate directory containing ASAP7 tile results")
    parser.add_argument("--edge-build", type=Path, help="include gated-board and fused FFN projections")
    parser.add_argument("--variant", default="base")
    args = parser.parse_args()
    bench = Path(__file__).resolve().parents[1]
    work = read_json(args.build / "simulation.json")["gemm1024"]
    tile = physical(args.physical_build or args.build, args.variant)
    l2 = l2_cost(args.build, args.orfs / "flow/platforms/asap7", work["dense"]["l2_slot_bytes"])
    old_work = read_json(args.baseline)["v41"]["sparse"]
    # Reproduce the v4.1 report's 128x128 external-reuse projection with the
    # original tile, original schedule, and original accounting of shared costs.
    reused = dict(old_work, dma_read_bytes=old_work["dma_read_bytes"] // 4, logical_dense_ops=2 * 1024**3)
    old_tile = read_json(bench / "evidence/v41-last-slew-physical.json")["tile"]
    old_power = old_tile["power_by_transition_per_clock_cycle"]["0.1"]
    baseline = {str(n): budget(reused, 1e12 / old_tile["period_ps"], old_power["total_w"],
                               old_power["leakage_w"], n, old_tile["die_um2"]) for n in (32, 64)}
    board = {mode: {str(n): project(counts, tile, l2, n) for n in (32, 64)} for mode, counts in work.items()}
    assumptions = {"budget_w": BOARD_W, "regulator_efficiency": REGULATOR,
                   "shared_system_static_w": SYSTEM_STATIC_W, "lpddr_gb_s": LPDDR_GB_S,
                   "lpddr_j_per_bit": LPDDR_W_PER_GB_S / 8e9}
    result = {"tile": tile, "l2": l2, "board_assumptions": assumptions,
              "board_v42": board, "board_v41_report": baseline}
    if args.edge_build:
        edge = read_json(args.edge_build / "simulation.json")["fused_ffn"]
        result["edge"] = edge_projections(work, edge, tile, l2)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
