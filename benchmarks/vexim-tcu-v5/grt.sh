#!/usr/bin/env bash
# V5 architecture sweep through global routing and vectorless power.
set -euo pipefail
if (( $# < 2 || $# > 3 )); then
    echo 'Usage: grt.sh ORFS OUTPUT [PERIOD_PS]' >&2
    exit 2
fi
orfs=$(realpath "$1")
mkdir -p "$2"
out=$(realpath "$2")
bench=$(cd "$(dirname "$0")" && pwd)
physical=$(realpath "$bench/../vexim-tcu-v4/physical")
period=${3:-1350}
export TCU4_PNR_RSS_KIB=9961472
export TCU4_PNR_VIRTUAL_KIB=${TCU4_PNR_VIRTUAL_KIB:-33554432}
python3 "$physical/prepare.py" "$out/asap7" --orfs "$orfs" --v5 \
    --period-ps "$period" --cts-period-ps "$period"
tile="$out/asap7/tile"
"$physical/run.sh" "$orfs" "$tile/config.mk" cts |& tee "$out/tile-cts.log"

# The saved OpenDB holds the access points. Separate processes let FastRoute
# load that database without the memory retained by the pin-access engine.
checkpoint="$tile/pin-access"
cp "$bench/grt-pin-access.tcl" "$tile/"
"$physical/run.sh" "$orfs" "$tile/config.mk" run \
    RUN_SCRIPT="$tile/grt-pin-access.tcl" RUN_LOG_NAME_STEM=pin-access \
    VEXIM_GRT_PIN_CHECKPOINT="$checkpoint" |& tee "$out/tile-pin-access.log"
cp "$bench/grt-route.tcl" "$bench/grt-measure.tcl" "$physical/power.tcl" "$tile/"
ORFS_THREADS=1 "$physical/run.sh" "$orfs" "$tile/config.mk" run \
    FLOW_VARIANT=grt INPUT_RESULTS_DIR="$checkpoint" RUN_SCRIPT="$tile/grt-route.tcl" \
    RUN_LOG_NAME_STEM=global-route |& tee "$out/tile-grt.log"
# Timing and power reload the routed DB in a fresh process to release the
# FastRoute search state before allocating the STA timing graph.
ORFS_THREADS=2 "$physical/run.sh" "$orfs" "$tile/config.mk" run FLOW_VARIANT=grt \
    RUN_SCRIPT="$tile/grt-measure.tcl" OR_ARGS="-metrics $tile/grt-metrics.json" \
    RUN_LOG_NAME_STEM=power-grt TCU4_POWER_FROM_GRT=1 |& tee "$out/tile-power-grt.log"
