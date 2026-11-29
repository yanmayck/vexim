"""Read the separate timing, router and KLayout checks for an ASAP7 variant."""
import argparse
import json
from pathlib import Path
import re


def read_metrics(file):
    return json.loads(file.read_text()) if file.is_file() else {}


def check(root, variant):
    prefix = Path("asap7/vexim_tcu_v2") / variant
    log = root / "orfs/logs" / prefix
    layout = root / "orfs/results" / prefix / "6_final.gds"
    timing = read_metrics(log / "6_report.json")
    routing = read_metrics(log / "5_2_route.json")
    independent = log / "6_drc.log"
    matches = re.findall(r"Total violations:\s+(\d+)", independent.read_text()) if independent.is_file() else []
    result = {
        "variant": variant,
        "layout": str(layout) if layout.is_file() and layout.stat().st_size else None,
        "setup_slack_ps": timing.get("finish__timing__setup__ws"),
        "hold_slack_ps": timing.get("finish__timing__hold__ws"),
        "setup_violations": timing.get("finish__timing__drv__setup_violation_count"),
        "hold_violations": timing.get("finish__timing__drv__hold_violation_count"),
        "transition_violations": timing.get("finish__timing__drv__max_slew"),
        "router_violations": routing.get("detailedroute__route__drc_errors"),
        "klayout_drc_items": int(matches[-1]) if matches else None,
        "predictive_sram_abstracts": True,
    }
    result["meets_measured_checks"] = bool(result["layout"]) and all(
        result[field] == 0 for field in ("setup_violations", "hold_violations",
                                        "transition_violations", "router_violations",
                                        "klayout_drc_items"))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="the ASAP7 configuration directory")
    parser.add_argument("--variant", default="postroute-clean")
    parser.add_argument("--require-clean", action="store_true")
    args = parser.parse_args()
    result = check(args.output.resolve(), args.variant)
    print(json.dumps(result, indent=2))
    if args.require_clean and not result["meets_measured_checks"]:
        raise SystemExit(1)
