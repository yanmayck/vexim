#!/usr/bin/env bash
set -euo pipefail
if (( $# < 3 )); then
    echo 'Usage: run.sh ORFS CONFIG MAKE_TARGET [MAKE_ARGUMENT ...]' >&2
    exit 2
fi
orfs=$(realpath "$1")
config=$(realpath "$2")
work=$(dirname "$config")
runner=$(realpath "$(dirname "$0")")
shift 2
mounts=(-v "$orfs:$orfs:ro" -v "$work:$work" -v "$runner:/tcu4-runner:ro")
if [[ -n ${ORFS_TOOLS:-} ]]; then
    mounts+=(-v "$(realpath "$ORFS_TOOLS"):/OpenROAD-flow-scripts/tools/install:ro")
fi
if [[ -n ${ORFS_OPENROAD_BIN:-} ]]; then
    mounts+=(-v "$(realpath "$ORFS_OPENROAD_BIN"):/OpenROAD-flow-scripts/tools/install/OpenROAD/bin/openroad:ro")
fi
exec docker run --rm --name "tcu4-$BASHPID" --user "$(id -u):$(id -g)" \
    -e HOME=/tmp -e ORFS_THREADS="${ORFS_THREADS:-2}" -e QT_QPA_PLATFORM=offscreen \
    -e TCU4_PNR_RSS_KIB -e TCU4_PNR_VIRTUAL_KIB -e TCU4_KLAYOUT_RSS_KIB -e TCU4_KLAYOUT_VIRTUAL_KIB \
    "${mounts[@]}" -w "$work" --entrypoint bash "${ORFS_IMAGE:-openroad/orfs:latest}" \
    /tcu4-runner/guard.sh "$orfs" "$config" "$@"
