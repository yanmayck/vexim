"""Collect physical evidence and project 32/64 INT4 tiles sharing LPDDR5."""
import argparse
import hashlib
import json
from pathlib import Path
import re


def read_json(file):
    return json.loads(file.read_text()) if file.is_file() else {}


def digest(file):
    if not file.is_file():
        return None
    with file.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


def budget(work, clock_hz, core_power, leakage, tile_count, tile_area_um2):
    # Board-rail power. Host allowance includes orchestration and host ops.
    # DRAM background is separate from its transfer energy. The transfer
    # energy includes both LPDDR5 data interfaces and DRAM dynamic energy.
    rails_fixed = {
        "compute_tiles": tile_count * core_power,
        "noc_and_dma_controller": 0.15,
        "embedded_host": 0.25,
        "phy_background": 0.25,
        "lpddr5_background": 0.20,
    }
    regulator_efficiency = 0.88
    energy_per_bit = 20e-12
    interface_bytes_per_sec = 32e9
    power_target = 2.45  # Reserve 50 mW below the board limit of 2.5 W.
    cycles = work["cycles"]
    operations = work["logical_dense_ops"]
    payload = work["dma_read_bytes"] + work["dma_write_bytes"]
    intensity = operations / payload
    # Scale the measured 2x2 groups while keeping one board memory channel.
    compute_seconds = cycles / (clock_hz * (tile_count // 4))
    # The measured submission schedule already includes local DMA cycles.
    # A slower external link can further stall the schedule.
    unconstrained_bw = min(interface_bytes_per_sec, payload / compute_seconds)
    fixed = sum(rails_fixed.values())
    feasible = fixed < power_target * regulator_efficiency
    max_bw = max(0, (power_target * regulator_efficiency - fixed) / (energy_per_bit * 8))
    bw = min(unconstrained_bw, max_bw)
    board_power = (fixed + bw * 8 * energy_per_bit) / regulator_efficiency
    tops = intensity * bw / 1e12
    # At fixed voltage, lower clock and switching together while retaining
    # every tile's modeled leakage and the shared endpoint power.
    at_zero_clock = fixed - tile_count * (core_power - leakage)
    full_rate_bytes = payload / compute_seconds
    variable_at_full_clock = tile_count * (core_power - leakage) + full_rate_bytes * 8 * energy_per_bit
    clock_fraction = min(1, interface_bytes_per_sec / full_rate_bytes,
                         max(0, (power_target * regulator_efficiency - at_zero_clock) / variable_at_full_clock))
    scaled_power = (at_zero_clock + variable_at_full_clock * clock_fraction) / regulator_efficiency
    scaled_tops = clock_fraction * operations / compute_seconds / 1e12
    return {
        "tiles": tile_count, "tile_die_sum_mm2": tile_count * tile_area_um2 * 1e-6,
        "fixed_rail_w": rails_fixed, "regulator_efficiency": regulator_efficiency,
        "transfer_energy_pj_per_bit": energy_per_bit * 1e12, "interface_gb_per_second": interface_bytes_per_sec / 1e9,
        "byte_boundary": "model GEMM ingress and INT32 egress including padding",
        "feasible_at_budget": feasible, "board_limit_w": 2.5, "board_target_w": power_target,
        "compute_only_dense_equivalent_tops": operations / compute_seconds / 1e12,
        "unthrottled_board_w": (fixed + unconstrained_bw * 8 * energy_per_bit) / regulator_efficiency,
        "budgeted_gb_per_second": bw / 1e9, "budgeted_board_w": board_power,
        "budgeted_dense_equivalent_tops": tops, "budgeted_dense_equivalent_tops_per_w": tops / board_power,
        "fixed_voltage_clock_scaling": {
            "feasible_at_budget": at_zero_clock < power_target * regulator_efficiency,
            "clock_mhz": clock_fraction * clock_hz / 1e6,
            "gb_per_second": clock_fraction * full_rate_bytes / 1e9,
            "board_w": scaled_power,
            "dense_equivalent_tops": scaled_tops,
            "dense_equivalent_tops_per_w": scaled_tops / scaled_power,
        },
    }


def performance(workloads, period_ps, tile_w, leakage, die_um2):
    clock = 1e12 / period_ps
    work_by_mode = {"split-int8": "gemm64_int8", "mx4": "gemm64_dense", "mx4-2:4": "gemm64_sparse"}
    data = {}
    for mode, ops_per_cycle in (("split-int8", None), ("mx4", 1024), ("mx4-2:4", 2048)):
        data[mode] = {}
        if ops_per_cycle:
            peak = ops_per_cycle * clock / 1e12
            data[mode].update(tile_peak_dense_equivalent_tops=peak,
                              tile_peak_dense_equivalent_tops_per_w=peak / tile_w,
                              tile_peak_dense_equivalent_tops_per_mm2=peak / (die_um2 * 1e-6))
        workload = work_by_mode[mode]
        if workload in workloads:
            work = workloads[workload]
            sustained = work["logical_dense_ops"] / work["cycles"] * clock / 4e12
            data[mode].update(tile_average_gemm_tops=sustained,
                              tile_average_gemm_tops_per_w=sustained / tile_w,
                              tile_average_gemm_tops_per_mm2=sustained / (die_um2 * 1e-6))
            data[mode]["board_model"] = {
                str(n): budget(work, clock, tile_w, leakage, n, die_um2) for n in (32, 64)
            }
    return data


def collect(output, variant):
    asap7 = output / "asap7"
    scope = Path("asap7/vexim_tcu_v4_tile") / variant
    tile = asap7 / "tile/orfs"
    logs, results = tile / "logs" / scope, tile / "results" / scope
    routing = read_json(logs / "5_2_route.json")
    timing = read_json(logs / "6_report.json")
    synthesis = read_json(logs / "1_synth.json")
    global_timing = read_json(logs / "5_1_grt.json")
    drc = logs / "6_drc.log"
    drc_text = drc.read_text() if drc.is_file() else ""
    independent = re.findall(r"Total violations:\s+(\d+)", drc_text)
    drc_checks = re.findall(r"TCU_DRC_CHECK (\S+) cumulative_items=(\d+)", drc_text)
    drc_hwm = re.search(r"Peak memory: (\d+)KB", drc_text)
    power_log = logs / "power.log"
    power_text = power_log.read_text() if power_log.is_file() else ""
    period = re.search(r"TCU_OPERATING_POINT period_ps=([.\d]+)", power_text)
    sweep_log = logs / "sta-800.log"
    sweep_text = sweep_log.read_text() if sweep_log.is_file() else ""
    sweep = re.search(r"^TCU_800 setup=([-.\d]+) hold=([-.\d]+) slew=(\d+)",
                      power_text + "\n" + sweep_text, re.M)
    power = {}
    for activity, body in re.findall(r"TCU_ACTIVITY activity=([.\d]+)(.*?)(?=TCU_ACTIVITY|\Z)", power_text, re.S):
        totals = re.search(r"^Total\s+([eE.+\-\d]+)\s+([eE.+\-\d]+)\s+([eE.+\-\d]+)\s+([eE.+\-\d]+)", body, re.M)
        if totals:
            totals_by_kind = zip(("internal_w", "switching_w", "leakage_w", "total_w"), map(float, totals.groups()))
            power[str(float(activity))] = dict(totals_by_kind)
    files = {name: digest(results / name) for name in ("6_final.gds", "6_final.def", "6_final.spef")}
    physical = {
        "variant": variant,
        "die_um2": timing.get("finish__design__die__area"),
        "standard_cells": timing.get("finish__design__instance__count__stdcell"),
        "sram_macros": timing.get("finish__design__instance__count__macros"),
        "sta_fmax_hz": timing.get("finish__timing__fmax"),
        "setup_slack_ps": timing.get("finish__timing__setup__ws"),
        "hold_slack_ps": timing.get("finish__timing__hold__ws"),
        "setup_violations": timing.get("finish__timing__drv__setup_violation_count"),
        "hold_violations": timing.get("finish__timing__drv__hold_violation_count"),
        "transition_violations": timing.get("finish__timing__drv__max_slew"),
        "router_violations": routing.get("detailedroute__route__drc_errors"),
        "klayout_drc_items": int(independent[-1]) if independent else None,
        "klayout_drc_check_progress": {"checks_logged": len(drc_checks), "last_check": drc_checks[-1][0],
                                       "items_so_far": int(drc_checks[-1][1])} if drc_checks else None,
        "klayout_process_hwm_kib": int(drc_hwm.group(1)) if drc_hwm else None,
        "period_ps": float(period.group(1)) if period else None,
        "timing_at_800_mhz": {"setup_slack_ps": float(sweep.group(1)), "hold_slack_ps": float(sweep.group(2)),
                              "transition_violations": int(sweep.group(3))} if sweep else None,
        "power_by_transition_per_clock_cycle": power,
        "predictive_sram_abstract": "fakeram_2048x128",
        "route_iteration_violations": routing.get("iteration_drc_errors"),
        "synthesis": {k.removeprefix("synth__design__instance__"): v for k, v in synthesis.items()
                      if k.startswith("synth__design__instance__")},
        "global_route_metrics": {k: v for k, v in global_timing.items() if "timing__" in k or "route__" in k},
        "artifact_sha256": files,
    }
    mesh = read_json(asap7 / "mesh/orfs/results/asap7/vexim_tcu_v4_mesh/base/mapped.json")
    workloads = read_json(output / "simulation.json").get("checks", {})
    model = {}
    if (physical["period_ps"] and "0.1" in power and physical["die_um2"] and
            files["6_final.spef"] and physical["setup_violations"] == physical["hold_violations"] == 0):
        model = performance(workloads, physical["period_ps"], power["0.1"]["total_w"],
                            power["0.1"]["leakage_w"], physical["die_um2"])

    # Keep estimates from global wires distinct from any results after RCX.
    grt_sdc = results / "5_1_grt.sdc"
    sdc_text = grt_sdc.read_text() if grt_sdc.is_file() else ""
    planned = re.search(r"^create_clock -name clk -period ([.\d]+)", sdc_text, re.M)
    grt_power = global_timing.get("globalroute__power__total")
    grt_area = global_timing.get("globalroute__design__die__area")
    estimate = {}
    if planned and grt_power and grt_area and global_timing.get("globalroute__timing__setup__ws", -1) >= 0:
        grt_period = float(planned.group(1))
        estimate = {"period_ps": grt_period, "tile_power_w": grt_power,
                    "power_annotation_nonconvergence_warnings": global_timing.get(
                        "globalroute__flow__warnings__count:STA-2402", 0),
                    "performance": performance(workloads, grt_period, grt_power, global_timing.get(
                        "globalroute__power__leakage__total", grt_power), grt_area)}
    route_memory_stops = {}
    for log in sorted(output.glob("route-window*-memory-limit.log")):
        window = re.fullmatch(r"route-window(\d+)-memory-limit\.log", log.name)
        stopped = re.search(r"memory guard stopped the job at (\d+) KiB aggregate RSS", log.read_text())
        if window and stopped:
            route_memory_stops[window.group(1)] = int(stopped.group(1))
    finish = output / ("tile-finish.log" if variant == "base" else f"tile-{variant}-finish.log")
    memory_peaks = re.findall(r"sampled aggregate RSS peak: (\d+) KiB", finish.read_text()) if finish.is_file() else []
    physical["finish_sampled_rss_peak_kib"] = max(map(int, memory_peaks), default=None)
    audit_prefix = "tile" if variant == "base" else f"tile-{variant}"
    physical["klayout_memory_stops_kib"] = {}
    for name in (f"{audit_prefix}-audit.log", f"{audit_prefix}-drc-highrss.log"):
        audit_log = output / name
        if audit_log.is_file():
            stopped = re.search(r"memory guard stopped the job at (\d+) KiB aggregate RSS", audit_log.read_text())
            if stopped:
                physical["klayout_memory_stops_kib"][name] = int(stopped.group(1))
    physical["detail_router"] = read_json(output / "drt-tool.json")
    route_log = logs / "5_2_route.log"
    if route_log.is_file():
        route_text = route_log.read_text()
        physical["route_iteration_violations"] = [int(count) for count in re.findall(
            r"Number of violations = (\d+)", route_text
        )] or physical["route_iteration_violations"]
        elapsed = re.search(r"Elapsed time: ([\d:.]+).*Peak memory: (\d+)KB", route_text)
        if elapsed:
            physical["route_elapsed"] = elapsed.group(1)
            physical["route_process_hwm_kib"] = int(elapsed.group(2))
    return {"tile": physical, "mesh": mesh, "performance": model, "global_route_estimates": estimate,
            "detailed_route_stop_rss_kib_by_window": route_memory_stops}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="benchmark build directory")
    parser.add_argument("--variant", default="base")
    parser.add_argument("--require-clean", action="store_true")
    args = parser.parse_args()
    data = collect(args.output, args.variant)
    print(json.dumps(data, indent=2))
    tile = data["tile"]
    if args.require_clean and (not all(tile["artifact_sha256"].values()) or any(
        tile[field] != 0 for field in ("setup_violations", "hold_violations", "transition_violations",
                                       "router_violations", "klayout_drc_items")
    )):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
