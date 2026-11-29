"""Report cycle-accurate INT8 throughput and available physical-flow metrics."""
import argparse
from collections import Counter
from functools import lru_cache
import json
from pathlib import Path
import re

H100 = {"int8_dense_tops": 1979, "hbm_tb_s": 3.35, "board_power_w": 700}
SHAPES = ("mlp", "qkv", "conv3x3")
PMU_FIELDS = ("cycles", "compute", "fill_drain", "stall", "read_bytes", "write_bytes",
              "dma_write_backpressure", "overlap_reads", "overlap_writes")
PE_OPS_PER_CLOCK = 2 * 16 * 16
ASAP_RAM = "fakeram_2048x128"
SKY_RAM = "sky130_sram_2kbyte_1rw1r_32x512_8"


def workloads(log):
    lines = log.read_text().splitlines()
    if not lines or lines[-1] != "PASS":
        raise ValueError(f"No successful simulation in {log}")
    cases = {}
    for line in lines:
        if not line.startswith("CASE "):
            continue
        _, name, m, n, k, *counts = line.split()
        m, n, k = map(int, (m, n, k))
        p = dict(zip(PMU_FIELDS, map(int, counts), strict=True))
        ops = 2 * m * n * k
        intensity = ops / (p["read_bytes"] + p["write_bytes"])
        p.update(shape=[m, n, k], operations=ops, useful_fraction=ops / (PE_OPS_PER_CLOCK * p["cycles"]),
                 operations_per_byte=intensity, shared_hbm_tops=intensity * H100["hbm_tb_s"])
        cases[name] = p
    return cases


def schematic_mos(masters, counts):
    """Count MOS devices as schematic instances, recursively, per DEF master."""
    definitions = {}
    block = None
    for line in masters.read_text().splitlines():
        line = line.lower().strip()
        if line.startswith(".subckt "):
            block = definitions.setdefault(line.split()[1], Counter())
        elif line.startswith(".ends"):
            block = None
        elif line and line[0] in "xm" and block is not None:
            tokens = line.split()
            if line[0] == "m":
                block["mos"] += 1
                continue
            subckt = [tok for tok in tokens if "=" not in tok][-1]
            block[subckt] += 1

    @lru_cache(None)
    def count(master):
        if master == "mos" or ("sky130_fd_pr__" in master and "fet" in master):
            return 1, set()
        if master not in definitions:
            return 0, {master}
        total, missing = 0, set()
        for child, instances in definitions[master].items():
            devices, unknown = count(child)
            total += instances * devices
            missing.update(unknown)
        return total, missing

    known, unknown = 0, set()
    for master, multiplicity in counts.items():
        devices, missing = count(master.lower())
        known += multiplicity * devices
        unknown.update(missing)
    return {"schematic_mos_instances": known, "unresolved_device_models": sorted(unknown)}


def cugr_overflow(logs):
    for filename in ("5_1_grt.log", "5_1_grt.tmp.log"):
        path = logs / filename
        if path.is_file():
            route = path.read_text()
            if match := re.search(r"^Total congestion:\s+([\d.]+)", route, re.M):
                return float(match[1])
    return None


def routed_antenna_checks(route_log):
    # Each antenna check starts from the completed detailed route before it.
    checks = re.split(r"\[INFO GRT-0012\] Found (\d+) antenna violations\.", route_log)
    results = []
    for route, antenna in zip(checks[::2], checks[1::2]):
        violations = re.findall(r"Number of violations = (\d+)", route)
        if violations:
            results.append({"router_violations": int(violations[-1]), "antenna_violations": int(antenna)})
    return results


def physical(folder, variant="base"):
    platform = folder.name
    prefix = f"{platform}/vexim_tcu_v2/{variant}"
    orfs = folder / "orfs"
    results = orfs / "results" / prefix
    logs = orfs / "logs" / prefix
    reports = orfs / "reports" / prefix
    final_gds = results / "6_final.gds"
    final_spef = results / "6_final.spef"
    definitions = results / "6_final.def"
    p = {
        "last_database": max((d.name for d in results.glob("*.odb")), default=None),
        "gds": str(final_gds) if final_gds.is_file() else None,
        "extracted_spef": str(final_spef) if final_spef.is_file() else None,
        "memory_view": "LEF/Liberty preditivos, SRAM sem geometria GDS" if platform == "asap7"
        else "OpenRAM com GDS, LEF, Liberty e CDL",
        "timing_corner": "células FF, SRAM preditiva típica" if platform == "asap7"
        else "TT a 1,8 V e 25 °C",
    }
    synth = logs / "1_synth.json"
    if synth.is_file():
        raw = json.loads(synth.read_text())
        p.update(mapped_instances=raw.get("synth__design__instance__count"),
                 mapped_macro_instances=raw.get("synth__design__instance__count__macros"),
                 mapped_area_um2=raw.get("synth__design__instance__area"))
    placement = logs / "3_3_place_gp.json"
    if placement.is_file():
        raw = json.loads(placement.read_text())
        if (wirelength := raw.get("globalplace__route__wirelength__estimated")) is not None:
            p["placement_wirelength_mm"] = wirelength / 1e3
    time_scale = 1e-3 if platform == "asap7" else 1
    for filename, metric in (("5_1_grt.json", "globalroute"), ("4_1_cts.json", "cts"),
                             ("3_3_place_gp.json", "globalplace")):
        path = logs / filename
        if path.is_file():
            raw = json.loads(path.read_text())
            timing = {"stage": metric}
            for key in ("setup", "hold"):
                if (slack := raw.get(f"{metric}__timing__{key}__ws")) is not None:
                    timing[f"{key}_slack_ns"] = slack * time_scale
            if (fmax := raw.get(f"{metric}__timing__fmax")) is not None:
                timing["same_edge_fmax_ghz"] = fmax / 1e9
            if (violations := raw.get(f"{metric}__antenna__violating__nets")) is not None:
                timing["antenna_violating_nets"] = violations
            p["pre_extraction_timing"] = timing
            break
    for filename in ("6_finish.rpt", "5_global_route.rpt", "4_cts_final.rpt", "3_global_place.rpt"):
        path = reports / filename
        if path.is_file():
            paths = re.findall(r"^Startpoint: ([^\n]+)\n(?:[ \t]+[^\n]+\n)*"
                               r"Endpoint: ([^\n]+)\n(?:[^\n]+\n)*?^Path Type: (min|max)$",
                               path.read_text(), re.M)
            if paths:
                critical = {"report": filename}
                for start, end, kind in paths:
                    critical.setdefault(kind, {"start": start, "end": end})
                p["timing_paths"] = critical
                break
    checkpoint = logs / "tcu-checkpoint.log"
    if checkpoint.is_file():
        audit = checkpoint.read_text()
        if match := re.search(r"^TCU_CHECKPOINT (\S+) (\S+)$", audit, re.M):
            counts = {master: int(n) for master, n in re.findall(r"^TCU_MASTER (\S+) (\d+)$", audit, re.M)}
            audit_result = {"stage": match[1], "die_um2": float(match[2]), "instances": sum(counts.values())}
            audit_result["instances_by_master_type"] = {
                kind: int(n) for kind, n in re.findall(r"^TCU_TYPE (\S+) (\d+)$", audit, re.M)}
            if (folder / "masters.cdl").is_file():
                audit_result.update(schematic_mos(folder / "masters.cdl", counts))
            p["checkpoint_audit"] = audit_result
    stage = logs / "6_report.json"
    if stage.is_file() and definitions.is_file():
        raw = json.loads(stage.read_text())
        p["raw_post_route_metrics"] = raw
        period = float(re.search(r"-period\s+([\d.]+)", (folder / "constraint.sdc").read_text())[1])
        slack = raw.get("finish__timing__setup__ws")
        hold = raw.get("finish__timing__hold__ws")
        p.update(target_period_ns=period * time_scale,
                 setup_slack_ns=None if slack is None else slack * time_scale,
                 hold_slack_ns=None if hold is None else hold * time_scale)
        # OpenSTA's same-edge clock metric omits half-cycle paths; the
        # separate period sweep includes those paths and the I/O margins.
        if (fmax := raw.get("finish__timing__fmax")) is not None:
            p["same_edge_fmax_ghz"] = fmax / 1e9
        if raw.get("finish__power__total") is not None:
            p["estimated_power_w"] = raw["finish__power__total"]
        die = raw.get("finish__design__die__area")
        if die is not None:
            p["die_um2"] = die
        area = raw.get("finish__design__instance__area")
        if area is not None:
            p["instance_area_um2"] = area
        p["placed_instances_by_class"] = {
            key.split(":", 1)[1]: count for key, count in raw.items()
            if key.startswith("finish__design__instance__count__class:")}
        p["max_slew_violations"] = raw.get("finish__timing__drv__max_slew")
        text = definitions.read_text()
        components = text.split("\nCOMPONENTS ", 1)[1].split("\nEND COMPONENTS", 1)[0]
        counts = Counter(re.findall(r"^\s*-\s+\S+\s+(\S+)", components, re.M))
        p.update(placed_instances=sum(counts.values()), macro_instances=counts.get(
            ASAP_RAM if platform == "asap7" else SKY_RAM, 0))
        if (folder / "masters.cdl").is_file():
            p.update(schematic_mos(folder / "masters.cdl", counts))
    sweep = logs / "tcu-sweep.log"
    if sweep.is_file():
        text = sweep.read_text()
        swept = re.search(r"TCU_SWEEP period_ns=([\d.e+-]+) setup_ns=([\d.e+-]+) "
                          r"hold_ns=([\d.e+-]+)", text)
        if swept:
            period, setup, hold = map(float, swept.groups())
            p.update(swept_setup_fmax_ghz=1 / period, swept_setup_slack_ns=setup,
                     swept_hold_slack_ns=hold)
        power_point = re.search(r"TCU_POWER_POINT period_ns=([\d.e+-]+) setup_ns=([\d.e+-]+) "
                                r"hold_ns=([\d.e+-]+)", text)
        total = re.search(r"^Total\s+(?:[\d.e+-]+\s+){3}([\d.e+-]+)", text, re.M)
        if power_point and total:
            period, setup, hold = map(float, power_point.groups())
            p.update(swept_power_w=float(total[1]), measured_power_period_ns=period,
                     measured_power_setup_slack_ns=setup, measured_power_hold_slack_ns=hold)
    dr = logs / "5_2_route.json"
    if dr.is_file():
        raw = json.loads(dr.read_text())
        p["router_violations"] = raw.get("detailedroute__route__drc_errors")
        p["router_antenna_violating_nets"] = raw.get("detailedroute__antenna__violating__nets")
        p["router_antenna_violating_pins"] = raw.get("detailedroute__antenna__violating__pins")
    active_route = logs / "5_2_route.tmp.log"
    if active_route.is_file():
        route = active_route.read_text()
        iterations = re.findall(r"\[INFO DRT-0195\] Start (\d+)(?:st|nd|rd|th) [^\n]+ iteration\.", route)
        counts = re.findall(r"Number of violations = (\d+)", route)
        if iterations:
            p["detailed_route_progress"] = {
                "last_started_iteration": int(iterations[-1]),
                "violations_last_completed_iteration": int(counts[-1]) if counts else None,
            }
        p["detailed_route_antenna_checks"] = routed_antenna_checks(route)
    oom_log = folder / "route-oom.log"
    if oom_log.is_file():
        progress = re.findall(r"Completing (\d+)% with (\d+) violations", oom_log.read_text())
        if progress:
            percent, violations = map(int, progress[-1])
            p["previous_route_interrupted"] = {"reason": "memory", "reported_percent": percent,
                                               "reported_violations": violations}
    previous_sky_route = folder / "flow-wide-detail.log"
    if platform == "sky130hd" and variant == "wide" and previous_sky_route.is_file():
        p["previous_completed_route_rounds"] = routed_antenna_checks(previous_sky_route.read_text())
    drc = reports / "6_drc_count.rpt"
    if drc.is_file():
        p["klayout_drc_report_values"] = int(drc.read_text().strip())
    drc_log = logs / "6_drc.log"
    if drc_log.is_file():
        if drc_total := re.search(r"Total violations:\s+(\d+)", drc_log.read_text()):
            p["klayout_drc_items"] = int(drc_total[1])
    bounded_drc = folder / "memory-bounded-drc/run.log"
    if platform == "asap7" and bounded_drc.is_file() and "std::bad_alloc" in bounded_drc.read_text():
        p["klayout_bounded_drc_log"] = str(bounded_drc)
    lvs = logs / "6_lvs.log"
    if lvs.is_file():
        log = lvs.read_text()
        p["klayout_lvs_last_lines"] = log.splitlines()[-10:]
        p["klayout_lvs_status"] = ("match" if "Netlists match" in log else
                                   "mismatch" if "Netlists don't match" in log else "incomplete")
    return p


def report(root):
    cases = workloads(root / "simulation.log")
    for platform in ("asap7", "sky130hd"):
        sim = root / platform / "simulation.log"
        if sim.is_file() and workloads(sim) != cases:
            raise ValueError(f"Macro-backed simulation differs for {platform}")
    platforms = {name: physical(root / name) for name in ("asap7", "sky130hd")
                 if (root / name / "config.mk").is_file()}
    wide = root / "sky130hd/orfs/results/sky130hd/vexim_tcu_v2/wide/2_2_floorplan_macro.odb"
    if wide.is_file():
        platforms["sky130hd-wide"] = physical(root / "sky130hd", "wide")
    sky_logs = root / "sky130hd/orfs/logs/sky130hd/vexim_tcu_v2"
    overflow = {variant: cugr_overflow(sky_logs / variant) for variant in ("cugr", "wide")}
    macro_path = root / "sky130hd/macro-verify/results.json"
    macro_check = json.loads(macro_path.read_text()) if macro_path.is_file() else None
    native_magic = macro_path.parent / "native/magic-sky130.log"
    if macro_check and native_magic.is_file():
        if match := re.search(r"Total DRC errors found: (\d+)", native_magic.read_text()):
            macro_check["magic_drc_full_count"] = int(match[1])
    markdown = [
        "# Vexim TCU v2 — INT8", "",
        "| Carga | Ciclos | MAC | Enchimento/drenagem | Espera DMA | Leitura + escrita (B) | OP/B | Teto HBM (TOPS) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name in SHAPES:
        p = cases[name]
        markdown.append(f"| {name} | {p['cycles']:,} | {p['useful_fraction']:.2%} | {p['fill_drain']:,} | "
                        f"{p['stall']:,} | {p['read_bytes']:,} + {p['write_bytes']:,} | "
                        f"{p['operations_per_byte']:.2f} | {p['shared_hbm_tops']:.2f} |")
    markdown.extend(["", "O teto de memória usa 3,35 TB/s de HBM3 compartilhada e os bytes observados "
                     "no DMA do tile. A H100 SXM tem pico denso de 1.979 TOPS e TDP de 700 W, "
                     "o que dá 2,827 TOPS/W ao dividir duas especificações de placa.", ""])
    if all(value is not None for value in overflow.values()):
        markdown.extend(["A primeira rota global do CUGR, antes dos ajustes incrementais, "
                         f"apontou {overflow['cugr']:,.2f} unidades de excesso no Sky130 compacto "
                         f"e {overflow['wide']:,.2f} no die de 10 × 8 mm. A tentativa CUGR compacta "
                         "foi interrompida após essa medição.", ""])
    if macro_check:
        items = macro_check["stock_klayout_drc_items"]
        supplier_drc = macro_check["supplier_reported_drc_errors"]
        rules = ", ".join(f"`{rule}` {count:,}" for rule, count in macro_check["drc_items_by_rule"].items())
        markdown.extend([f"O DRC independente de uma única macro `{macro_check['macro']}` acusou "
                         f"{items:,} ocorrências com o deck do ORFS. Contagens por regra — {rules}. "
                         f"O relatório da geração original da macro registra {supplier_drc} erros de DRC.",
                         f"Relatório da macro — `{macro_path.parent / 'ram.lyrdb'}`.", ""])
        if (magic_count := macro_check.get("magic_drc_full_count")) is not None:
            markdown.extend([f"O Magic com o estilo `drc(full)` do OpenPDKs sobre o mesmo "
                             f"GDS contou {magic_count:,} ocorrências de DRC.",
                             f"Log do Magic — `{native_magic}`.", ""])
        if macro_check.get("stock_klayout_lvs_status") == "mismatch":
            markdown.extend(["O LVS do ORFS na macro isolada retornou divergência. O comparador "
                             "listou os modelos especiais `SPECIAL_NFET_LATCH` e `SPECIAL_PFET_PASS` "
                             "da referência entre os subcircuitos sem par no layout extraído. "
                             f"A geração original reporta {macro_check['supplier_reported_lvs_errors']} "
                             "erros no LVS executado pelo fornecedor.",
                             f"Relatório LVS da macro — `{macro_path.parent / 'ram.lvsdb'}`.", ""])
    for platform, p in platforms.items():
        markdown.extend([f"## {platform}", "",
                         f"- Último banco físico gerado — {p['last_database'] or 'indisponível'}.",
                         f"- SRAM — {p['memory_view']}.",
                         f"- Condições da análise de timing — {p['timing_corner']}."])
        if "raw_post_route_metrics" not in p and (timing := p.get("pre_extraction_timing")):
            stage_name = {"cts": "síntese da árvore de clock", "globalroute": "roteamento global",
                          "globalplace": "placement global"}[timing["stage"]]
            markdown.append(f"- Timing preliminar após {stage_name}, antes da extração final de parasitas.")
            for key, unit in (("same_edge_fmax_ghz", "GHz"), ("setup_slack_ns", "ns"), ("hold_slack_ns", "ns")):
                if key in timing:
                    markdown.append(f"  - `{key}` — {timing[key]:.5g} {unit}.")
            if "antenna_violating_nets" in timing:
                markdown.append(f"  - Redes com violações de antena — {timing['antenna_violating_nets']:,}.")
        if paths := p.get("timing_paths"):
            for kind, name in (("max", "Setup"), ("min", "Hold")):
                if kind in paths:
                    critical = paths[kind]
                    markdown.append(f"- {name} em `{paths['report']}` — "
                                    f"`{critical['start']}` → `{critical['end']}`.")
        if "raw_post_route_metrics" not in p and (audit := p.get("checkpoint_audit")):
            markdown.append(f"- Checkpoint `{audit['stage']}` — {audit['instances']:,} instâncias em "
                            f"{audit['die_um2'] / 1e6:.3f} mm² de die.")
            physical_only = {kind: n for kind, n in audit["instances_by_master_type"].items()
                             if kind in {"CORE_WELLTAP", "CORE_SPACER", "CORE_ANTENNACELL", "ENDCAP"}}
            if physical_only:
                detail = ", ".join(f"`{kind}` {n:,}" for kind, n in physical_only.items())
                markdown.append(f"  - Tipos de instância física no total — {detail}.")
            if audit.get("unresolved_device_models") == []:
                markdown.append(f"  - {audit['schematic_mos_instances']:,} dispositivos MOS na descrição CDL "
                                "das instâncias desse checkpoint.")
        if progress := p.get("detailed_route_progress"):
            markdown.append(f"- Última iteração iniciada pelo TritonRoute — "
                            f"{progress['last_started_iteration']}.")
            if (remaining := progress["violations_last_completed_iteration"]) is not None:
                markdown.append(f"  - {remaining:,} violações ao final da última iteração concluída.")
        if checks := p.get("detailed_route_antenna_checks"):
            last = checks[-1]
            markdown.append(f"- Última checagem de antena da execução atual — "
                            f"{last['antenna_violations']:,} violações de antena com "
                            f"{last['router_violations']:,} violações geométricas do roteador.")
        if previous := p.get("previous_route_interrupted"):
            markdown.append(f"- Tentativa anterior interrompida por falta de memória. "
                            f"O último registro foi de {previous['reported_violations']:,} violações "
                            f"aos {previous['reported_percent']}% da rodada de correção.")
        if bounded := p.get("klayout_bounded_drc_log"):
            markdown.append("- O DRC independente com limite de 10 GiB encerrou por falha de alocação "
                            f"no teste de ângulos de FIN. Log — `{bounded}`.")
        if rounds := p.get("previous_completed_route_rounds"):
            last = rounds[-1]
            markdown.append(f"- Execução anterior do Sky130 — a última checagem completa registrou "
                            f"{last['router_violations']:,} violações do roteador e "
                            f"{last['antenna_violations']:,} violações de antena. A execução parou "
                            f"durante o reroteamento seguinte, antes de gravar `5_2_route.odb`.")
        for key, suffix in (("mapped_instances", ""), ("mapped_macro_instances", ""),
                            ("mapped_area_um2", " µm²"), ("placement_wirelength_mm", " mm"),
                            ("gds", ""), ("extracted_spef", ""), ("die_um2", " µm²"),
                            ("instance_area_um2", " µm²"), ("placed_instances", ""),
                            ("max_slew_violations", ""),
                            ("macro_instances", ""), ("schematic_mos_instances", ""),
                            ("unresolved_device_models", ""), ("setup_slack_ns", " ns"),
                            ("hold_slack_ns", " ns"), ("same_edge_fmax_ghz", " GHz"),
                            ("swept_setup_fmax_ghz", " GHz"), ("swept_hold_slack_ns", " ns"),
                            ("swept_power_w", " W"), ("measured_power_period_ns", " ns"),
                            ("estimated_power_w", " W"), ("router_violations", ""),
                            ("router_antenna_violating_nets", ""), ("router_antenna_violating_pins", ""),
                            ("klayout_drc_items", ""), ("klayout_lvs_status", ""), ("klayout_lvs_last_lines", "")):
            val = p.get(key)
            if val is not None:
                value = f"{val:.5g}" if isinstance(val, float) else val
                markdown.append(f"- `{key}` — {value}{suffix}.")
        if (classes := p.get("placed_instances_by_class")) and "fill_cell" in classes:
            markdown.append(f"- Das instâncias colocadas, {classes['fill_cell']:,} são fillers "
                            f"e {classes.get('tap_cell', 0):,} são tap cells.")
        power = p.get("estimated_power_w", 0)
        period = p.get("target_period_ns")
        setup = p.get("setup_slack_ns", -1)
        hold = p.get("hold_slack_ns", -1)
        if p.get("swept_power_w", 0) > 0:
            power = p["swept_power_w"]
            period = p["measured_power_period_ns"]
            setup = p["measured_power_setup_slack_ns"]
            hold = p["measured_power_hold_slack_ns"]
        # Compare power and throughput at the same timing constraint. A
        # negative setup or hold slack makes that point ineligible.
        if power > 0 and period and p.get("extracted_spef") and setup >= 0 and hold >= 0:
            peak = PE_OPS_PER_CLOCK / (period * 1000)
            p["power_clock_ghz"] = 1 / period
            p["peak_tops_at_power_clock"] = peak
            p["peak_tops_per_w_estimate"] = peak / power
            p["workload_at_power_clock"] = {
                name: {
                    "throughput_tops": peak * cases[name]["useful_fraction"],
                    "estimated_tops_per_w": peak * cases[name]["useful_fraction"] / power,
                    "latency_ms": cases[name]["cycles"] * period / 1e6,
                } for name in SHAPES}
            markdown.append(f"- Pico do tile a {1/period:.4g} GHz — {peak:.4g} TOPS e "
                            f"{peak/power:.4g} TOPS/W estimados usando potência vectorless.")
            markdown.append("- TOPS/W estimados por carga — " + ", ".join(
                f"{name} {peak*cases[name]['useful_fraction']/power:.4g}" for name in SHAPES) + ".")
        markdown.append("")
    results = {"h100": H100, "workloads": cases, "physical": platforms,
               "sky130_initial_cugr_overflow": overflow}
    if macro_check:
        results["sky130_sram_verification"] = macro_check
    (root / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    (root / "report.md").write_text("\n".join(markdown))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    report(parser.parse_args().output.resolve())
