#!/usr/bin/env bash
# Record power under explicit activity and run independent GDS DRC.
set -euo pipefail
if (( $# < 2 || $# > 3 )); then
    echo 'Usage: audit.sh ORFS ASAP7_TILE_CONFIG [VARIANT]' >&2
    exit 2
fi
bin=$(realpath "$(dirname "$0")")
orfs=$(realpath "$1")
config=$(realpath "$2")
work=$(dirname "$config")
variant=${3:-base}
gds="$work/orfs/results/asap7/vexim_tcu_v4_tile/$variant/6_final.gds"
test -s "$gds"
cp "$bin/power.tcl" "$work/"
cp "$bin/../../vexim-tcu-asic-v2/asic-flow/klayout-low-memory.py" "$work/klayout-drc-bounded.py"
"$bin/run.sh" "$orfs" "$config" run FLOW_VARIANT="$variant" \
    RUN_SCRIPT="$work/power.tcl" RUN_LOG_NAME_STEM=power
"$bin/run.sh" "$orfs" "$config" -o "$gds" drc FLOW_VARIANT="$variant" \
    KLAYOUT_DRC_FILE="$work/klayout-drc-bounded.py"
