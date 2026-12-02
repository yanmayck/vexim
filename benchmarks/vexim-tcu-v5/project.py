"""Project the 2.45 W board from single-tile RTL receipts and ASAP7 GRT.

The clocks share a frequency ratio at constant voltage. Tiles partition the
same workload and share its L2 allocation. The model estimates steady-state
throughput from the single-tile receipts. Ops are dense-equivalent in 2:4 mode.
"""

import argparse
import importlib.util
import json
from pathlib import Path
import re
import sys


V4 = Path(__file__).resolve().parents[1] / "vexim-tcu-v4"
sys.path.insert(0, str(V4 / "physical"))
spec = importlib.util.spec_from_file_location("vexim_v4_projection", V4 / "physical/project-v42.py")
v4 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v4)

TILE_COUNTS = (8, 16)
BOARD_FIXED_W = 0.54
GRT_ACTIVITY = 0.10
TARGET_TOPS = 10.0
PHY_VARIABLE_W = (v4.MEMORY_ACTIVE_W - v4.MEMORY_STANDBY_W) * v4.GATABLE_IDLE_FRACTION
PHY_W_PER_GB_S = PHY_VARIABLE_W / v4.LPDDR_GB_S
MEMORY_W_PER_GB_S = v4.LPDDR_W_PER_GB_S + PHY_W_PER_GB_S
GRT_RSS_LIMIT_KIB = int(9.5 * 2**20)
REFERENCE_PERIOD_PS = 1350
STREAM_EPILOGUE_W_PER_TILE = 0.050


def read_grt(build, variant):
    tile = build / "asap7/tile"
    config = (tile / "config.mk").read_text()
    design = re.search(r"^export DESIGN_NICKNAME\s*=\s*(\w+)", config, re.M)
    if not design:
        raise ValueError(f"missing DESIGN_NICKNAME in {tile / 'config.mk'}")
    logs = tile / "orfs/logs/asap7" / design[1] / variant
    metrics_path = tile / "grt-metrics.json" if variant == "grt" else logs / "5_1_grt.json"
    metrics = json.loads(metrics_path.read_text())
    synth_path = logs / "1_synth.json"
    if not synth_path.is_file():
        synth_path = logs.parent / "base/1_synth.json"
    route_log = "global-route.log" if variant == "grt" else "5_1_grt.log"
    routed = (logs / route_log).read_text()
    power_text = (logs / "power-grt.log").read_text()
    activity_sections = re.findall(
        r"^TCU_ACTIVITY activity=([.\d]+)\s+duty=([.\d]+)(.*?)(?=^TCU_ACTIVITY|\Z)", power_text, re.M | re.S
    )
    operating = re.search(r"^TCU_OPERATING_POINT period_ps=([.\d]+)", power_text, re.M)
    chosen = next((row for row in activity_sections if float(row[0]) == GRT_ACTIVITY), None)
    if not operating or not chosen:
        raise ValueError("run OpenSTA power-grt with explicitly annotated 0.10 activity")
    overflow = re.findall(r"^Total\s+\d+\s+\d+\s+[.\d]+%\s+\d+\s*/\s*\d+\s*/\s*(\d+)", routed, re.M)
    wirelength = re.search(r"Total wirelength: (\d+) um", routed)
    routed_nets = re.search(r"Routed nets: (\d+)", routed)
    stage_rss = {}
    for stage in ("synth", "cts", "repair-cts", "pin-access", "grt", "power-grt", "workload-power"):
        log = build / f"tile-{stage}.log"
        if log.is_file():
            peak = re.search(r"TCU4 sampled aggregate RSS peak: (\d+) KiB", log.read_text())
            if peak:
                stage_rss[stage] = int(peak[1])
    aggregate_kib = max(stage_rss.values(), default=None)
    return {
        "design": design[1],
        "variant": variant,
        "source": "ASAP7 global-route parasitics and OpenSTA vectorless power",
        "period_ps": float(operating[1]),
        "fmax_hz": metrics["globalroute__timing__fmax"],
        "setup_slack_ps": metrics["globalroute__timing__setup__ws"],
        "hold_slack_ps": metrics["globalroute__timing__hold__ws"],
        "setup_violations": metrics["globalroute__timing__drv__setup_violation_count"],
        "hold_violations": metrics["globalroute__timing__drv__hold_violation_count"],
        "die_mm2": metrics["globalroute__design__die__area"] / 1e6,
        "cell_and_macro_area_mm2": metrics["globalroute__design__instance__area"] / 1e6,
        "standard_cells": metrics["globalroute__design__instance__count__stdcell"],
        "macros": metrics["globalroute__design__instance__count__macros"],
        "synthesis": json.loads(synth_path.read_text()) if synth_path.is_file() else None,
        "max_transition_violations": metrics.get("globalroute__timing__drv__max_slew"),
        "max_capacitance_violations": metrics.get("globalroute__timing__drv__max_cap"),
        "global_route_overflow_tracks": int(overflow[-1]) if overflow else None,
        "global_route_wirelength_um": int(wirelength[1]) if wirelength else None,
        "global_routed_nets": int(routed_nets[1]) if routed_nets else None,
        "rss_limit_kib": GRT_RSS_LIMIT_KIB,
        "sampled_stage_peak_rss_kib": stage_rss,
        "sampled_aggregate_peak_rss_kib": aggregate_kib,
        "sampled_peak_within_limit": aggregate_kib <= GRT_RSS_LIMIT_KIB if aggregate_kib is not None else None,
        "activity_transitions_per_cycle": GRT_ACTIVITY,
        "activity_duty": float(chosen[1]),
        "power": v4.power_total(chosen[2]),
    }


def traffic(work):
    read = work["lpddr_read_bytes"]
    write = work["lpddr_write_bytes"]
    # Each transfer crosses a shared L2 bank port. An external refill writes
    # the L2 and a drain reads it, separately from tile operand/output traffic.
    return {
        "lpddr_read_bytes": read,
        "lpddr_write_bytes": write,
        "external_bytes": read + write,
        "l2_read_write_bytes": (read + write + work["dma_read_bytes"]
                                + work.get("l2_tile_write_bytes", work["dma_write_bytes"])
                                + work.get("l2_epilogue_bytes", 0)),
    }


def memory_limit(intensity, target_tops):
    rails = v4.BOARD_W * v4.REGULATOR - BOARD_FIXED_W
    target_gb_s = target_tops * 1000 / intensity
    transfer_w = target_gb_s * v4.LPDDR_W_PER_GB_S
    phy_w = target_gb_s * PHY_W_PER_GB_S
    return {
        "target_tops": target_tops,
        "target_lpddr_gb_s": target_gb_s,
        "target_lpddr_transfer_w": transfer_w,
        "target_phy_activity_w": phy_w,
        "rails_left_for_tiles_and_l2_at_target_w": rails - transfer_w - phy_w,
        "minimum_ops_per_byte_for_target_transfer_alone": target_tops * 1000 * v4.LPDDR_W_PER_GB_S / rails,
        "minimum_ops_per_byte_for_target_memory_and_phy": max(
            target_tops * 1000 * MEMORY_W_PER_GB_S / rails, target_tops * 1000 / v4.LPDDR_GB_S),
        "tops_ceiling_with_memory_and_fixed_board_only": min(v4.LPDDR_GB_S, rails / MEMORY_W_PER_GB_S)
        * intensity / 1000,
    }


def project(work, tile, l2, count, all_l2_banks_active=False):
    f0 = 1e12 / tile["period_ps"]
    operations = work["logical_dense_ops"]
    counts = traffic(work)
    if work["cycles"] <= 0 or operations <= 0 or counts["external_bytes"] <= 0:
        raise ValueError("workload needs positive cycle, operation and external byte counts")
    intensity = operations / counts["external_bytes"]
    local_intensity = operations / counts["l2_read_write_bytes"]
    # v5 RTL receipts come from a single physical 32x32 tile.
    simulated_tops = operations / work["cycles"] * f0 * count / 1e12
    shared_ports_bytes_per_clock = l2["read_bytes_per_clock"]
    local_roof = shared_ports_bytes_per_clock * f0 * local_intensity / 1e12
    fed_tops = min(simulated_tops, local_roof)
    lpddr_roof = v4.LPDDR_GB_S * intensity / 1000
    external_gb_s = 1000 * fed_tops / intensity
    port_busy = fed_tops / local_roof

    # Reserved FFN banks increase footprint and leakage. In the clock-enabled
    # scenario one port group is serviceable per cycle and banks with no
    # transaction are idle. The all-banks scenario exposes that assumption.
    active_banks = l2["banks"] if all_l2_banks_active else (
        shared_ports_bytes_per_clock / l2["port_efficiency_assumption"] / 32 * port_busy
    )
    bank_power = l2["bank_power"]
    frequency_ratio = f0 / (l2["bank_reference_mhz"] * 1e6)
    l2_dynamic = (active_banks * (bank_power["total_w"] - bank_power["leakage_w"])
                  + l2["controller_dynamic_allowance_at_reference_w"]) * frequency_ratio
    tile_static = tile["power"]["leakage_w"] * count
    tile_dynamic = (tile["power"]["total_w"] - tile["power"]["leakage_w"]) * count
    fabric_dynamic = v4.NOC_DYNAMIC_AT_REFERENCE_W * port_busy
    fixed = {
        "shared_system_static_w": BOARD_FIXED_W,
        "tile_leakage_w": tile_static,
        "l2_static_w": l2["static_w"],
    }
    dynamic = {
        "tile_dynamic_w": tile_dynamic,
        "l2_dynamic_w": l2_dynamic,
        "lpddr_transfer_w": external_gb_s * v4.LPDDR_W_PER_GB_S,
        "lpddr_phy_awake_above_base_w": external_gb_s * PHY_W_PER_GB_S,
        "noc_dynamic_w": fabric_dynamic,
    }
    if "modeled_stream_fifo_bytes" in work:
        dynamic["stream_epilogue_w"] = (count * STREAM_EPILOGUE_W_PER_TILE
                                        * work["epilogue_cycles"] / work["rtl_cycles"])
    available_w = v4.BOARD_W * v4.REGULATOR - sum(fixed.values())
    factors = {
        "power_reference_clock": 1.0,
        "grt_tile_timing": tile["fmax_hz"] / f0,
        "lpddr_bandwidth": lpddr_roof / fed_tops,
        "board_power": max(0.0, available_w / sum(dynamic.values())),
    }
    limiter = min(factors, key=factors.get)
    fraction = factors[limiter]
    rails = {**fixed, **{key: watts * fraction for key, watts in dynamic.items()}}
    board_w = sum(rails.values()) / v4.REGULATOR
    tops = fed_tops * fraction
    sparse = work["mode"] == "mx4-2:4"

    def target(tops_goal):
        target_fraction = tops_goal / fed_tops
        fabric_and_l2 = l2_dynamic + fabric_dynamic + dynamic.get("stream_epilogue_w", 0.0)
        target_w = (sum(fixed.values()) + sum(dynamic.values()) * target_fraction) / v4.REGULATOR
        memory_headroom = available_w - (tile_dynamic + fabric_and_l2) * target_fraction
        target_memory = memory_limit(intensity, tops_goal)
        target_tile_dynamic_budget = (available_w - fabric_and_l2 * target_fraction
                                      - target_memory["target_lpddr_transfer_w"]
                                      - target_memory["target_phy_activity_w"])
        return {
            **target_memory,
            "minimum_clock_mhz_at_current_schedule": f0 * target_fraction / 1e6,
            "power_w_at_target_if_clock_and_bandwidth_were_available": target_w,
            "rail_w_left_for_memory_at_target_after_tile_and_l2": memory_headroom,
            "maximum_tile_dynamic_w_per_tile_at_reference_clock": max(0.0, target_tile_dynamic_budget)
            / (count * target_fraction),
            "minimum_ops_per_byte_at_current_non_memory_energy": max(
                tops_goal * 1000 * MEMORY_W_PER_GB_S / memory_headroom, tops_goal * 1000 / v4.LPDDR_GB_S,
            ) if memory_headroom > 0 else None,
            "achieved_in_projection": tops >= tops_goal,
        }

    result = {
        "tiles": count,
        "tile_die_sum_mm2": count * tile["die_mm2"],
        "l2_macro_footprint_mm2": l2["direct_lef_footprint_mm2"],
        "l2_physical_banks": l2["banks"],
        "l2_effective_active_banks": active_banks,
        "l2_port_busy_fraction": port_busy,
        "l2_shared_read_write_bytes_per_cycle": shared_ports_bytes_per_clock,
        "traffic": counts,
        "array_utilization": work.get("array_utilization"),
        "single_tile_schedule_cycles": work["cycles"],
        "external_ops_per_byte": intensity,
        "nominal_peak_tops": (8192 if sparse else 4096) * count * f0 / 1e12,
        "nominal_rtl_tops": simulated_tops,
        "nominal_l2_roof_tops": local_roof,
        "lpddr_roof_tops": lpddr_roof,
        "compute_or_l2_limit": "l2_ports" if local_roof < simulated_tops else "tile_schedule",
        "limiting_clock_factor": limiter,
        "clock_fraction_limits": factors,
        "tile_clock_mhz": f0 * fraction / 1e6,
        "lpddr_gb_s": external_gb_s * fraction,
        "board_w": board_w,
        "fits_power_budget": available_w >= 0,
        "tops": tops,
        "nonzero_weight_tops": tops / (2 if sparse else 1),
        "tops_per_w": tops / board_w,
        "power_rails_w": rails,
        "target_10_tops": target(TARGET_TOPS),
    }
    if "modeled_stream_fifo_bytes" in work:
        result.update(target_12_tops=target(12), target_13_tops=target(13))
    return result


def projections(work, tile, l2):
    return {str(n): {"clock_enabled_banks": project(work, tile, l2, n),
                     "all_banks_at_probe_activity": project(work, tile, l2, n, all_l2_banks_active=True)}
            for n in TILE_COUNTS}


def compare(simulation, tile, l2):
    gemm = {mode: projections(work, tile, l2) for mode, work in simulation["gemm1024"].items()}
    fused = {}
    for mode, schedules in simulation.get("fused_ffn", {}).get("workloads", {}).items():
        fused[mode] = {}
        for schedule, work in schedules.items():
            reservation = work["resident_bytes"]
            workspace = v4.reserve_l2(l2, reservation)
            fused[mode][schedule] = {
                "reserved_l2_bytes": reservation,
                "allocated_l2_bytes": workspace["banks"] * v4.L2_BANK_BYTES,
                "board": projections(work, tile, workspace),
            }
    return {"gemm1024": gemm, "fused_ffn": fused}


def normalize_power(tile, power=None):
    """Use a common 740.74 MHz reference at the same voltage and activity."""
    power = tile["power"] if power is None else power
    ratio = tile["period_ps"] / REFERENCE_PERIOD_PS
    p = {key: power[key] * ratio for key in ("internal_w", "switching_w")}
    p["leakage_w"] = power["leakage_w"]
    p["total_w"] = sum(p.values())
    return dict(tile, period_ps=REFERENCE_PERIOD_PS, power=p)


def workload_power(build):
    path = build / "tile-workload-power.log"
    if not path.is_file():
        return None
    log = path.read_text()
    match = re.search(r"TCU51_ACTIVITY tokens=(\d+) gates=(\d+) expected=(\d+) payload_ports=(\d+) "
                      r"payload_transitions=([.\deE+-]+)", log)
    if not match or "TCU4 sampled aggregate RSS peak:" not in log:
        raise ValueError(f"no completed annotated power run in {path}")
    tokens, annotated, expected, payload_ports = map(int, match.groups()[:4])
    unannotated = re.search(r"^unannotated\s+(\d+)$", log, re.M)
    return {"origin": "Verilator clock-enable pulses and input payload transitions",
            "tokens": tokens,
            "annotated_icg_outputs": annotated, "expected_icg_outputs": expected,
            "payload_ports": payload_ports, "payload_transitions_per_bit_cycle": float(match[5]),
            "other_pins_without_direct_annotation": int(unannotated[1]) if unannotated else None,
            "activity_propagation_converged": "did not converge" not in log,
            "power": v4.power_total(log)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path, help="directory with the v5 simulation.json")
    parser.add_argument("--orfs", type=Path, required=True)
    parser.add_argument("--physical-build", type=Path, help="directory with the v5 ASAP7 GRT results")
    parser.add_argument("--l2-build", type=Path, help="directory with the measured l2-power.log, defaults to build")
    parser.add_argument("--v51", action="store_true", help="include common-clock power and v5 attribution")
    parser.add_argument("--v5-schedule-on-v51", type=Path, help="simulate the v5 schedule on the gated tile for attribution")
    parser.add_argument("--variant", default="grt")
    args = parser.parse_args()
    simulation = json.loads((args.build / "simulation.json").read_text())
    physical_build = args.physical_build or args.build
    tile = read_grt(physical_build, args.variant)
    l2 = v4.l2_cost(args.l2_build or args.build, args.orfs / "flow/platforms/asap7",
                    simulation["gemm1024"]["dense"]["l2_slot_bytes"])
    l2 = dict(l2, allocated_bytes=l2["banks"] * v4.L2_BANK_BYTES)
    output = {
        "tile": tile,
        "l2_probe": l2,
        "assumptions": {
            "board_budget_w": v4.BOARD_W,
            "regulator_efficiency": v4.REGULATOR,
            "shared_system_static_w": BOARD_FIXED_W,
            "lpddr_peak_gb_s": v4.LPDDR_GB_S,
            "lpddr_transfer_pj_per_bit": v4.LPDDR_W_PER_GB_S * 1e12 / 8e9,
            "lpddr_phy_activity_w_per_gb_s": PHY_W_PER_GB_S,
            "noc_dynamic_w_at_reference_clock_full_port": v4.NOC_DYNAMIC_AT_REFERENCE_W,
            "l2_port_assumption": "A common port group services tile, epilogue and LPDDR reads/writes. "
                                  "FFN reservation adds storage and leakage at the same shared port bandwidth.",
            "tile_scaling_assumption": "Tiles partition work within one shared workload and L2 allocation. "
                                       "The model assumes ideal scheduling before shared-port throttling.",
            "limits": "GRT timing and vectorless power are estimates. L2, NoC, LPDDR and epilogue timing "
                      "use the simulator receipts and analytic models. Static scheduling and local data "
                      "residency make the simulated tile sequence predictable. Board contention and "
                      "latency tails remain unmeasured.",
        },
        **compare(simulation, normalize_power(tile) if args.v51 else tile, l2),
    }
    if args.v51:
        normalized = normalize_power(tile)
        baseline = json.loads((Path(__file__).parent / "evidence/projection.json").read_text())["tile"]
        baseline = normalize_power(baseline)
        baseline_dynamic = baseline["power"]["total_w"] - baseline["power"]["leakage_w"]
        current_dynamic = normalized["power"]["total_w"] - normalized["power"]["leakage_w"]
        output.update(reference_period_ps=REFERENCE_PERIOD_PS, normalized_fixed_power=normalized["power"],
                      v5_dynamic_power_w=baseline_dynamic,
                      fixed_dynamic_reduction_fraction=1 - current_dynamic / baseline_dynamic,
                      counterfactual_v51_schedule_with_v5_tile=compare(simulation, baseline, l2))
        if args.v5_schedule_on_v51:
            reference_simulation = json.loads(args.v5_schedule_on_v51.read_text())
            output["counterfactual_v5_schedule_on_v51_rtl_with_v5_power"] = compare(reference_simulation, baseline, l2)
        output["assumptions"]["stream_epilogue_active_power_w_per_tile_at_reference"] = STREAM_EPILOGUE_W_PER_TILE
        measured = workload_power(physical_build)
        if measured:
            measured_tile = normalize_power(tile, measured["power"])
            output["workload_power"] = dict(measured, normalized=measured_tile["power"])
            ffn = simulation.get("fused_ffn", {})
            if ffn.get("plan", {}).get("shape", [0])[0] == measured["tokens"]:
                sparse = ffn["workloads"]["mx4-2:4"]["resident"]
                workspace = v4.reserve_l2(l2, sparse["resident_bytes"])
                output["workload_power"]["ffn_sparse_resident_projection"] = projections(sparse, measured_tile, workspace)
    print(json.dumps(output, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
