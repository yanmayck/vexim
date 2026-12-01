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
physical=$(realpath "$(dirname "$0")/../vexim-tcu-v4/physical")
period=${3:-1350}
export TCU4_PNR_RSS_KIB=9961472
export TCU4_PNR_VIRTUAL_KIB=${TCU4_PNR_VIRTUAL_KIB:-33554432}
python3 "$physical/prepare.py" "$out/asap7" --orfs "$orfs" --v5 \
    --period-ps "$period" --cts-period-ps "$period"
tile="$out/asap7/tile"
printf '%s\n' 'set_global_routing_layer_adjustment M2-M7 0.10' > "$tile/grt-capacity.tcl"
"$physical/run.sh" "$orfs" "$tile/config.mk" grt \
    PRE_GLOBAL_ROUTE_TCL="$tile/grt-capacity.tcl" |& tee "$out/tile-grt.log"
cp "$physical/power.tcl" "$tile/"
"$physical/run.sh" "$orfs" "$tile/config.mk" run RUN_SCRIPT="$tile/power.tcl" \
    RUN_LOG_NAME_STEM=power-grt TCU4_POWER_FROM_GRT=1 |& tee "$out/tile-power-grt.log"
