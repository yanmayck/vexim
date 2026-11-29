#!/usr/bin/env bash
# Qualify the exact same-name Sky130 SRAM before replacing a flow input.
set -euo pipefail
if (( $# < 3 || $# > 4 )); then
    echo 'Usage: qualify-sky130.sh ORFS_DIR MACRO_DIR OUTPUT_DIR [drc|lvs|both]' >&2
    exit 2
fi
mode=${4:-both}
case "$mode" in drc|lvs|both) ;; *) exit 2 ;; esac
orfs=$(realpath "$1")
candidate=$(realpath "$2")
mkdir -p "$3"
out=$(realpath "$3")
here=$(cd "$(dirname "$0")" && pwd)
decks=$(realpath "$here/../../vexim-tcu-asic-v2/asic-flow")
cell=sky130_sram_2kbyte_1rw1r_32x512_8
views=("$cell.gds" "$cell.lef" "$cell.lvs.sp" "${cell}_TT_1p8V_25C.lib")
(cd "$candidate" && sha256sum "${views[@]}") > "$out/SHA256SUMS"
container=(docker run --rm --user "$(id -u):$(id -g)" -e PLATFORM=sky130hd
    -e PLATFORM_DIR=/orfs/flow/platforms/sky130hd -e PYTHONUNBUFFERED=1 -e QT_QPA_PLATFORM=offscreen
    -v "$orfs:/orfs:ro" -v "$candidate:/candidate:ro" -v "$out:/out"
    -v "$decks:/decks:ro" --entrypoint nice "${ORFS_IMAGE:-openroad/orfs:latest}"
    -n 10 /opt/orfs-python/bin/python3)
drc=skipped
lvs=skipped
if [[ $mode != lvs ]]; then
    drc=failed
    if "${container[@]}" /orfs/flow/util/klayout_drc.py --deck=/decks/klayout-low-memory.py \
        --in-gds="/candidate/$cell.gds" --report-file=/out/sram.lyrdb > "$out/drc.log" 2>&1 &&
        rg -q 'Total violations: 0$' "$out/drc.log"; then drc=passed; fi
fi
if [[ $mode != drc ]]; then
    lvs=failed
    if "${container[@]}" /orfs/flow/util/klayout_lvs.py --deck=/decks/klayout-low-memory.py \
        --in-gds="/candidate/$cell.gds" --cdl-file="/candidate/$cell.lvs.sp" \
        --top-cell="$cell" --report-file=/out/sram.lvsdb > "$out/lvs.log" 2>&1 &&
        rg -q 'Netlists match\.$' "$out/lvs.log"; then lvs=passed; fi
fi
if [[ $drc == failed || $lvs == failed ]]; then
    printf 'Sky130 SRAM qualification failed. DRC=%s LVS=%s. Logs in %s\n' "$drc" "$lvs" "$out" >&2
    exit 1
fi
printf 'Sky130 SRAM verification (%s) passed. Logs in %s\n' "$mode" "$out"
