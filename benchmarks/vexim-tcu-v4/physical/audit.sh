#!/usr/bin/env bash
# Record power under explicit activity and run independent GDS DRC.
set -euo pipefail
if (( $# < 2 || $# > 4 )); then
    echo 'Usage: audit.sh ORFS ASAP7_TILE_CONFIG [VARIANT [all|power|drc]]' >&2
    exit 2
fi
bin=$(realpath "$(dirname "$0")")
orfs=$(realpath "$1")
config=$(realpath "$2")
work=$(dirname "$config")
design=$(awk '$2 == "DESIGN_NICKNAME" {print $4}' "$config")
variant=${3:-base}
check=${4:-all}
gds="$work/orfs/results/asap7/$design/$variant/6_final.gds"
test -s "$gds"
case $check in
    all|power|drc) ;;
    *) echo 'Specify all, power, or drc for the audit.' >&2; exit 2 ;;
esac
if [[ $check == all || $check == power ]]; then
    cp "$bin/power.tcl" "$work/"
    "$bin/run.sh" "$orfs" "$config" run FLOW_VARIANT="$variant" \
        RUN_SCRIPT="$work/power.tcl" RUN_LOG_NAME_STEM=power
fi
if [[ $check == all || $check == drc ]]; then
    cp "$bin/klayout-drc.py" "$work/klayout-drc-bounded.py"
    "$bin/run.sh" "$orfs" "$config" -o "$gds" drc FLOW_VARIANT="$variant" \
        KLAYOUT_DRC_FILE="$work/klayout-drc-bounded.py"
fi
