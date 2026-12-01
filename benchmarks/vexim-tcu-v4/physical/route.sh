#!/usr/bin/env bash
# Route the placed tile with bounded worker windows, then run final RCX/STA/GDS.
set -euo pipefail
if (( $# < 2 || $# > 4 )); then
    echo 'Usage: route.sh ORFS ASAP7_TILE_CONFIG [VARIANT [INPUT_VARIANT]]' >&2
    exit 2
fi
bin=$(realpath "$(dirname "$0")")
orfs=$(realpath "$1")
config=$(realpath "$2")
work=$(dirname "$config")
design=$(awk '$2 == "DESIGN_NICKNAME" {print $4}' "$config")
variant=${3:-base}
input=${4:-$variant}
r="$work/orfs/results/asap7/$design/$variant"
cp "$bin/detail.tcl" "$work/detail.tcl"
cp "$bin/pin_access.tcl" "$work/pin_access.tcl"
grt="$work/orfs/results/asap7/$design/$input/5_1_grt"
access="$r/5_1_grt_access"
if [[ ! -s "$access.odb" || ! -s "$access.sdc" ||
      "$grt.odb" -nt "$access.odb" || "$grt.sdc" -nt "$access.sdc" ]]; then
    ORFS_THREADS="${TCU4_ACCESS_THREADS:-4}" "$bin/run.sh" "$orfs" "$config" run \
        FLOW_VARIANT="$variant" FLOW_INPUT_VARIANT="$input" \
        RUN_SCRIPT="$work/pin_access.tcl" RUN_LOG_NAME_STEM=5_1_pin_access
fi
ORFS_THREADS="${TCU4_DRT_THREADS:-2}" "$bin/run.sh" "$orfs" "$config" run \
    FLOW_VARIANT="$variant" FLOW_INPUT_VARIANT="$input" RUN_SCRIPT="$work/detail.tcl" \
    RUN_LOG_NAME_STEM=5_2_route TCU4_ROUTE_WINDOW="${TCU4_ROUTE_WINDOW:-2}" \
    TCU4_DRT_STOCK="${TCU4_DRT_STOCK:-0}" TCU4_DRT_END_ITER="${TCU4_DRT_END_ITER:-}"
# The checkpoint was produced by the same router with smaller work windows.
args=(-o "$r/5_2_route.odb" -o "$r/5_2_route.sdc")
if [[ $variant != "$input" ]]; then
    args+=(-o "$r/5_route.odb" -o "$r/5_route.sdc")
    "$bin/run.sh" "$orfs" "$config" route FLOW_VARIANT="$variant" FLOW_INPUT_VARIANT="$input" \
        -o "$r/5_2_route.odb" -o "$r/5_2_route.sdc"
fi
"$bin/run.sh" "$orfs" "$config" "${args[@]}" finish FLOW_VARIANT="$variant"
