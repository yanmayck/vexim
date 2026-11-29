#!/usr/bin/env bash
# Resizer and timing ECO with extracted RC, followed by a fresh route.
set -euo pipefail
if (( $# < 2 || $# > 4 )); then
    echo 'Usage: eco.sh ORFS ASAP7_TILE_CONFIG [BASE_VARIANT [NEW_VARIANT]]' >&2
    exit 2
fi
bin=$(realpath "$(dirname "$0")")
orfs=$(realpath "$1")
config=$(realpath "$2")
work=$(dirname "$config")
base=${3:-base}
variant=${4:-eco}
input="$variant-input"
test "$base" != "$variant"
results="$work/orfs/results/asap7/vexim_tcu_v4_tile"
test -s "$results/$base/6_final.spef"
cp "$bin/../../vexim-tcu-v3/physical/asap7-eco.tcl" "$work/asap7-eco.tcl"
"$bin/run.sh" "$orfs" "$config" run FLOW_VARIANT="$input" \
    RUN_SCRIPT="$work/asap7-eco.tcl" RUN_LOG_NAME_STEM=asap7-eco TCU_ASAP_SOURCE_VARIANT="$base"
"$bin/run.sh" "$orfs" "$config" route FLOW_VARIANT="$variant" FLOW_INPUT_VARIANT="$input"
routed="$results/$variant/5_route"
"$bin/run.sh" "$orfs" "$config" -o "$routed.odb" -o "$routed.sdc" finish FLOW_VARIANT="$variant"
