#!/usr/bin/env bash
# V5 architecture sweep through global routing and vectorless power.
set -euo pipefail
revision=--v5
period=1350
if [[ ${1:-} == --v51 ]]; then
    revision=--v51
    period=2700
    shift
fi
if (( $# < 2 || $# > 3 )); then
    echo 'Usage: grt.sh [--v51] ORFS OUTPUT [PERIOD_PS]' >&2
    exit 2
fi
orfs=$(realpath "$1")
mkdir -p "$2"
out=$(realpath "$2")
bench=$(cd "$(dirname "$0")" && pwd)
physical=$(realpath "$bench/../vexim-tcu-v4/physical")
period=${3:-$period}
export TCU4_PNR_RSS_KIB=9961472
export TCU4_PNR_VIRTUAL_KIB=${TCU4_PNR_VIRTUAL_KIB:-33554432}
python3 "$physical/prepare.py" "$out/asap7" --orfs "$orfs" "$revision" \
    --period-ps "$period" --cts-period-ps "$period"
tile="$out/asap7/tile"
"$physical/run.sh" "$orfs" "$tile/config.mk" cts |& tee "$out/tile-cts.log"
pin_input=()
power_activity=()
if [[ $revision == --v51 ]]; then
    cp "$bench/grt-repair-cts.tcl" "$tile/"
    ORFS_THREADS=2 "$physical/run.sh" "$orfs" "$tile/config.mk" run \
        RUN_SCRIPT="$tile/grt-repair-cts.tcl" RUN_LOG_NAME_STEM=repair-cts \
        VEXIM_GRT_CTS_CHECKPOINT="$tile/repaired-cts" |& tee "$out/tile-repair-cts.log"
    pin_input=("VEXIM_GRT_CTS_INPUT=$tile/repaired-cts")
    power_activity=(TCU4_POWER_ACTIVITY_LIST=0.10)
fi

# The saved OpenDB holds the access points. Separate processes let FastRoute
# load that database without the memory retained by the pin-access engine.
checkpoint="$tile/pin-access"
cp "$bench/grt-pin-access.tcl" "$tile/"
"$physical/run.sh" "$orfs" "$tile/config.mk" run \
    RUN_SCRIPT="$tile/grt-pin-access.tcl" RUN_LOG_NAME_STEM=pin-access \
    VEXIM_GRT_PIN_CHECKPOINT="$checkpoint" "${pin_input[@]}" |& tee "$out/tile-pin-access.log"
cp "$bench/grt-route.tcl" "$bench/grt-measure.tcl" "$physical/power.tcl" "$tile/"
ORFS_THREADS=1 "$physical/run.sh" "$orfs" "$tile/config.mk" run \
    FLOW_VARIANT=grt INPUT_RESULTS_DIR="$checkpoint" RUN_SCRIPT="$tile/grt-route.tcl" \
    RUN_LOG_NAME_STEM=global-route |& tee "$out/tile-grt.log"
# Timing and power reload the routed DB in a fresh process to release the
# FastRoute search state before allocating the STA timing graph.
ORFS_THREADS=2 "$physical/run.sh" "$orfs" "$tile/config.mk" run FLOW_VARIANT=grt \
    RUN_SCRIPT="$tile/grt-measure.tcl" OR_ARGS="-metrics $tile/grt-metrics.json" \
    RUN_LOG_NAME_STEM=power-grt TCU4_POWER_FROM_GRT=1 "${power_activity[@]}" |& tee "$out/tile-power-grt.log"
activity_simulation=${VEXIM_GRT_ACTIVITY_SIMULATION:-$out/simulation.json}
if [[ $revision == --v51 && -f $activity_simulation ]]; then
    cp "$bench/grt-workload-power.tcl" "$tile/"
    python3 "$bench/activity.py" "$activity_simulation" "$tile/workload-activity.tcl"
    ORFS_THREADS=1 "$physical/run.sh" "$orfs" "$tile/config.mk" run FLOW_VARIANT=grt \
        RUN_SCRIPT="$tile/grt-workload-power.tcl" RUN_LOG_NAME_STEM=workload-power \
        VEXIM_GRT_ACTIVITY_FILE="$tile/workload-activity.tcl" |& tee "$out/tile-workload-power.log"
fi
