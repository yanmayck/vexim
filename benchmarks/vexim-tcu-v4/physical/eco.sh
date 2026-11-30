#!/usr/bin/env bash
# Resizer and timing ECO with extracted RC, followed by a fresh route.
set -euo pipefail
if (( $# < 2 || $# > 5 )); then
    echo 'Usage: eco.sh ORFS ASAP7_TILE_CONFIG [BASE_VARIANT [NEW_VARIANT [automatic|directed]]]' >&2
    exit 2
fi
bin=$(realpath "$(dirname "$0")")
orfs=$(realpath "$1")
config=$(realpath "$2")
work=$(dirname "$config")
design=$(awk '$2 == "DESIGN_NICKNAME" {print $4}' "$config")
base=${3:-base}
variant=${4:-eco}
input="$variant-input"
test "$base" != "$variant"
results="$work/orfs/results/asap7/$design"
test -s "$results/$base/6_final.spef"
cp "$bin/../../vexim-tcu-v3/physical/asap7-eco.tcl" "$work/asap7-eco.tcl"
script="$work/asap7-eco.tcl"
case ${5:-automatic} in
    automatic) ;;
    directed)
        script="$work/directed-eco.tcl"
        cp "$bin/directed-eco.tcl" "$script"
        ;;
    *) echo 'Specify automatic or directed for the ECO strategy.' >&2; exit 2 ;;
esac
"$bin/run.sh" "$orfs" "$config" run FLOW_VARIANT="$input" \
    RUN_SCRIPT="$script" RUN_LOG_NAME_STEM=asap7-eco TCU_ASAP_SOURCE_VARIANT="$base"
"$bin/route.sh" "$orfs" "$config" "$variant" "$input"
