"""Build the ECP5 and explicitly hypothetical iso-transistor comparison."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
from statistics import median

H100_TRANSISTORS = 80_000_000_000
ISO_GHZ = 1.83
H100_INT8_TOPS = 1979
H100_HBM_TB_S = 3.35
OPS_PER_CYCLE = 512
SRAM_BYTES_PER_CYCLE = 32
SHAPES = {"edge": (16, 16, 32), "mlp": (128, 128, 128),
          "qkv": (512, 512, 64), "conv3x3": (1024, 64, 576)}


def resources(path, top):
    module = json.loads(path.read_text())["modules"][top]
    counts = Counter(cell["type"] for cell in module["cells"].values())
    return {key: counts[key] for key in ("LUT4", "TRELLIS_FF", "MULT18X18D", "DP16KD")}


def validated_runs(path):
    log = path.read_text()
    pattern = r"^CASE (\w+)((?: \d+){10})$"
    runs = {}
    for name, values in re.findall(pattern, log, re.MULTILINE):
        m, n, k, total, active, read, write, stalls, parallel_reads, parallel_writes = map(int, values.split())
        if (m, n, k) != SHAPES.get(name) or name in runs:
            raise ValueError(f"Unexpected simulation case: {name}")
        if not 0 < active <= total or not 0 < read or write != m * n:
            raise ValueError(f"Invalid PMU report: {name}")
        blocks = (m * n * k) // 16**3
        if active != blocks * 46 or read != blocks * 512:
            raise ValueError(f"PMU disagrees with the expected tile schedule: {name}")
        runs[name] = {"shape": [m, n, k], "cycles": total, "active_cycles": active,
                      "read_bytes": read, "write_bytes": write, "write_stalls": stalls,
                      "operations": 2 * m * n * k, "validated_values": m * n,
                      "read_beats_during_compute": parallel_reads,
                      "write_beats_during_compute": parallel_writes}
    if set(runs) != set(SHAPES) or log.splitlines()[-1] != "PASS":
        raise ValueError("The complete Verilator benchmark did not pass")
    return runs


def load_results(output):
    res = resources(output / "mapped.json", "vexim_tcu_top")
    harness = resources(output / "timing.json", "timing_top")
    runs = validated_runs(output / "simulation.log")
    frequencies = []
    critical = []
    modes = []
    reports = {int(path.stem.rsplit("-", 1)[1]): path
               for path in output.glob("tcu-seed-*.json")}
    seeds = sorted(reports)
    if len(seeds) != 5:
        raise ValueError("Five distinct legal route reports are required")
    for seed in seeds:
        timing = json.loads(reports[seed].read_text())
        mode = output / f"tcu-seed-{seed}.mode"
        modes.append(mode.read_text().strip() if mode.is_file() else "timing-driven")
        (name, clock), = timing["fmax"].items()
        frequencies.append(clock["achieved"])
        domain = f"posedge {name}"
        path = next(p["path"] for p in timing["critical_paths"]
                    if p["from"] == p["to"] == domain)
        critical.append({"seed": seed, "total_ns": sum(step["delay"] for step in path),
                         "routing_ns": sum(step["delay"] for step in path if step["type"] == "routing"),
                         "source": path[0]["to"]["cell"], "destination": path[-1]["to"]["cell"]})
    mhz = median(frequencies)
    transistor_proxy = (res["LUT4"] * 58 + res["TRELLIS_FF"] * 16 +
                        res["MULT18X18D"] * 5200 + res["DP16KD"] * 18432 * 6)
    tiles = H100_TRANSISTORS // transistor_proxy
    projection = tiles * OPS_PER_CYCLE * ISO_GHZ / 1000
    for run in runs.values():
        cycles = run["cycles"]
        byte_count = run["read_bytes"] + run["write_bytes"]
        used = run["operations"] / (OPS_PER_CYCLE * cycles)
        active = run["active_cycles"] / cycles
        intensity = run["operations"] / byte_count
        external = byte_count * mhz / (cycles * 1000)
        run.update(time_ms_estimate=cycles / (mhz * 1000),
                   dma_gb_s_estimate=external,
                   effective_reuse16_gb_s=external * 16,
                   active_cycle_fraction=active,
                   mac_slot_fraction=used,
                   intensity_ops_per_byte=intensity,
                   actual_gops=run["operations"] * mhz / (cycles * 1000),
                   fpga_roofline_gops=min(OPS_PER_CYCLE * mhz / 1000, intensity * external),
                   interface_roofline_gops=min(OPS_PER_CYCLE,
                       16 * run["operations"] / run["read_bytes"],
                       16 * run["operations"] / run["write_bytes"]) * mhz / 1000,
                   iso_active_cycle_tops=projection * active,
                   iso_occupied_slot_tops=projection * used,
                   iso_shared_hbm_roofline_tops=min(projection * used, intensity * H100_HBM_TB_S))
    return {
        "ecp5_resources": res, "routing_wrapper_resources": harness, "fmax_mhz": frequencies,
        "routing_modes": modes, "routing_seeds": seeds,
        "median_mhz": mhz, "target_mhz": 75, "seeds_at_target": sum(f >= 75 for f in frequencies),
        "critical_paths": critical,
        "internal_interface_peak_gb_s": SRAM_BYTES_PER_CYCLE * mhz / 1000,
        "fpga_peak_gops": OPS_PER_CYCLE * mhz / 1000,
        "transistor_proxy": transistor_proxy, "iso_proxy_tiles": tiles,
        "iso_peak_tops": projection, "iso_internal_sram_tb_s": tiles * SRAM_BYTES_PER_CYCLE * ISO_GHZ / 1000,
        "ops_per_cycle_per_million_proxy_transistors": OPS_PER_CYCLE * 1_000_000 / transistor_proxy,
        "scenarios": runs,
    }


def markdown(r):
    e = r["ecp5_resources"]
    o = r["routing_wrapper_resources"]
    median_seed = r["fmax_mhz"].index(r["median_mhz"])
    path = r["critical_paths"][median_seed]
    h100_efficiency = H100_INT8_TOPS * 1000 / (ISO_GHZ * (H100_TRANSISTORS / 1_000_000))
    rows = [
        "# Vexim-TCU v1 measurement and H100 scenario",
        "",
        "| ECP5-85F | Standalone synthesis | Routing wrapper synthesis |",
        "|---|---:|---:|",
        *(f"| {kind} | {e[kind]:,} | {o[kind]:,} |" for kind in e),
        "",
        "| Seed | Placement mode | Post-route Fmax (MHz) |",
        "|---:|---|---:|",
        *(f"| {seed} | {mode} | {f:.2f} |"
          for seed, mode, f in zip(r["routing_seeds"], r["routing_modes"], r["fmax_mhz"])),
        "",
        f"Median **{r['median_mhz']:.2f} MHz**, {r['seeds_at_target']}/5 seeds at 75 MHz.",
        f"The median seed's critical path took {path['total_ns']:.2f} ns including "
        f"{path['routing_ns']:.2f} ns of routing, from `{path['source']}` to `{path['destination']}`.",
        f"32 B/cycle combined bank interface peak **{r['internal_interface_peak_gb_s']:.3f} GB/s**. "
        f"Theoretical INT8 peak **{r['fpga_peak_gops']:.2f} GOP/s**.",
        "",
        "| Workload | Shape M×N×K | Checked results | Total cycles | Active cycles | Read bytes | Write bytes | Read beats during compute |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, w in r["scenarios"].items():
        if name == "edge":
            continue
        rows.append(f"| {name} | {'×'.join(map(str, w['shape']))} | {w['validated_values']:,} | "
                    f"{w['cycles']:,} | {w['active_cycles']:,} | {w['read_bytes']:,} | "
                    f"{w['write_bytes']:,} | {w['read_beats_during_compute']:,} |")
    rows.extend([
        "",
        "| Workload | Time (ms, est.) | DMA GB/s (est.) | Reuse ×16 GB/s (model) | Active cycles | Useful MAC slots | Ops/byte | Throughput GOP/s | Interface ceiling GOP/s |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for name, w in r["scenarios"].items():
        if name == "edge":
            continue
        rows.append(f"| {name} | {w['time_ms_estimate']:.3f} | {w['dma_gb_s_estimate']:.3f} | "
                    f"{w['effective_reuse16_gb_s']:.3f} | {w['active_cycle_fraction']:.2%} | "
                    f"{w['mac_slot_fraction']:.2%} | {w['intensity_ops_per_byte']:.2f} | "
                    f"{w['fpga_roofline_gops']:.2f} | {w['interface_roofline_gops']:.2f} |")
    rows.extend([
        "",
        "## Hypothetical iso-80B scenario at 1.83 GHz",
        "",
        "| Metric | Vexim idealized replication | NVIDIA H100 SXM reference |",
        "|---|---:|---:|",
        f"| Transistor equivalent of one TCU tile | {r['transistor_proxy']:,} (FPGA-primitive proxy) | — |",
        f"| Base budget divided by tile proxy | {r['iso_proxy_tiles']:,} copies | 80 billion chip transistors |",
        f"| Dense INT8 peak (TOPS) | {r['iso_peak_tops']:,.2f} | 1,979 |",
        f"| Aggregate internal SRAM peak (TB/s) | {r['iso_internal_sram_tb_s']:,.2f} | Unspecified |",
        f"| Peak ops/cycle per million transistors | {r['ops_per_cycle_per_million_proxy_transistors']:.2f} (proxy) | {h100_efficiency:.2f} |",
        "| External shared HBM scenario (TB/s) | 3.35 assumed | 3.35 HBM3 |",
        "",
        "| Vexim workload | Peak × active-cycle fraction (TOPS) | Peak × useful MAC slot fraction (TOPS) | With one shared 3.35 TB/s supply (TOPS) |",
        "|---|---:|---:|---:|",
    ])
    for name, w in r["scenarios"].items():
        if name != "edge":
            rows.append(f"| {name} | {w['iso_active_cycle_tops']:,.2f} | "
                        f"{w['iso_occupied_slot_tops']:,.2f} | {w['iso_shared_hbm_roofline_tops']:,.2f} |")
    rows.extend([
        "",
        "The FPGA interface ceiling uses 16 bytes per cycle per DMA direction and bounds "
        "throughput by the arithmetic peak. Throughput uses the accepted traffic in the "
        "memory model. H100 INT8 15–35% utilization is a user-supplied sensitivity scenario, "
        "equivalent to 296.85–692.65 TOPS at the dense peak. The H100 spec also quotes "
        "3,958 INT8 TOPS with structured sparsity.",
        "",
        "The FPGA transistor proxy excludes routing, I/O, controllers outside the DUT, clock "
        "distribution, and physical-design overhead. Replication assumes an independent workload "
        "for each tile. Batch=1 and shared memory can prevent that scaling. The figures express a "
        "mathematical scenario. A 4 nm implementation would require separate validation.",
        "",
        "[NVIDIA H100 reference](https://www.nvidia.com/en-us/data-center/h100/) · "
        "[NVIDIA Hopper architecture](https://developer.nvidia.com/blog/nvidia-hopper-architecture-in-depth/)",
        "",
    ])
    return "\n".join(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    report = load_results(args.output)
    content = markdown(report)
    (args.output / "results.json").write_text(json.dumps(report, indent=2) + "\n")
    (args.output / "report.md").write_text(content)
    print(content, end="")


if __name__ == "__main__":
    main()
