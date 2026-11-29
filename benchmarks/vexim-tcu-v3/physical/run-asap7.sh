#!/usr/bin/env bash
set -euo pipefail
if (( $# < 2 || $# > 3 )); then
    echo 'Usage: run-asap7.sh ORFS_DIR V2_ASAP7_CONFIG [repair|guides|eco|route|finish|verify]' >&2
    exit 2
fi
here=$(cd "$(dirname "$0")" && pwd)
runner="$here/../../vexim-tcu-asic-v2/asic-flow/run-docker.sh"
config=$(realpath "$2")
output=$(dirname "$config")
variant=${TCU_ASAP_VARIANT:-postroute-clean}
results="$output/orfs/results/asap7/vexim_tcu_v2"
input_variant="$variant-input"

run_step() {
    local script=$1
    shift
    install -m 644 "$here/$script.tcl" "$output/$script.tcl"
    "$runner" "$orfs" "$config" run FLOW_VARIANT="$input_variant" \
        RUN_SCRIPT="$output/$script.tcl" RUN_LOG_NAME_STEM="$script" "$@"
}

finalize() {
    local routed="$results/$variant/5_route"
    test -s "$routed.odb"
    test -s "$routed.sdc"
    # The branch starts at detailed route. Its earlier stage prerequisites
    # are in the input variant and would otherwise trigger new synthesis.
    "$runner" "$orfs" "$config" -o "$routed.odb" -o "$routed.sdc" finish FLOW_VARIANT="$variant"
}

orfs=$(realpath "$1")
case "${3:-repair}" in
    repair)
        run_step asap7-repair
        run_step asap7-grt
        ;;
    guides)
        test -s "$results/$input_variant/4_cts.odb"
        run_step asap7-grt
        ;;
    eco)
        source_variant=${TCU_ASAP_SOURCE_VARIANT:-postroute-clean}
        if [[ $results/$source_variant == "$results/$variant" ]]; then
            echo 'Use a new TCU_ASAP_VARIANT for the ECO.' >&2
            exit 2
        fi
        run_step asap7-eco TCU_ASAP_SOURCE_VARIANT="$source_variant"
        ;;
    route)
        adjusted="$results/$input_variant/5_1_grt.odb"
        test -s "$adjusted"
        "$runner" "$orfs" "$config" route FLOW_VARIANT="$variant" FLOW_INPUT_VARIANT="$input_variant"
        finalize
        ;;
    finish)
        finalize
        ;;
    verify)
        gds="$results/$variant/6_final.gds"
        test -s "$gds"
        "$runner" "$orfs" "$config" -o "$gds" drc FLOW_VARIANT="$variant" \
            KLAYOUT_DRC_FILE="$(realpath "$(dirname "$runner")/klayout-low-memory.py")"
        python3 "$here/check-asap7.py" "$output" --variant "$variant" --require-clean
        ;;
    *) exit 2 ;;
esac
