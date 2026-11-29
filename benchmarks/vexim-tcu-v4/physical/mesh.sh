#!/usr/bin/env bash
# Map the four DMA links, then link four copies of the mapped tile.
set -euo pipefail
if (( $# < 2 || $# > 3 )); then
    echo 'Usage: mesh.sh ORFS ASAP7_OUTPUT [TILE_VARIANT]' >&2
    exit 2
fi
bin=$(realpath "$(dirname "$0")")
orfs=$(realpath "$1")
work=$(realpath "$2")/mesh
variant=${3:-base}
cp "$bin/mesh.tcl" "$work/link.tcl"
cp "$work/../tile/orfs/results/asap7/vexim_tcu_v4_tile/$variant/1_2_yosys.v" "$work/tile-mapped.v"
"$bin/run.sh" "$orfs" "$work/config.mk" "$work/orfs/results/asap7/vexim_tcu_v4_mesh/base/1_2_yosys.v"
"$bin/run.sh" "$orfs" "$work/config.mk" run RUN_SCRIPT="$work/link.tcl" RUN_LOG_NAME_STEM=link-mesh TCU_TILE_VARIANT="$variant"
