#!/usr/bin/env bash
# Run one ORFS stage at a time. The RSS watchdog is conservative because
# it counts shared pages for every process inside the container.
set -euo pipefail
if (( $# < 3 )); then
    echo 'Usage: run.sh ORFS CONFIG MAKE_TARGET [MAKE_ARGUMENT ...]' >&2
    exit 2
fi
orfs=$(realpath "$1")
config=$(realpath "$2")
work=$(dirname "$config")
shift 2
name="tcu4-$BASHPID"
mounts=(-v "$orfs:$orfs:ro" -v "$work:$work")
if [[ -n ${ORFS_TOOLS:-} ]]; then
    mounts+=(-v "$(realpath "$ORFS_TOOLS"):/OpenROAD-flow-scripts/tools/install:ro")
fi
docker run --rm --name "$name" --user "$(id -u):$(id -g)" -e HOME=/tmp -e ORFS_THREADS="${ORFS_THREADS:-2}" -e QT_QPA_PLATFORM=offscreen \
    "${mounts[@]}" -w "$work" --entrypoint bash "${ORFS_IMAGE:-openroad/orfs:latest}" -c '
    set -e
    ulimit -v 9437184
    export PATH="/OpenROAD-flow-scripts/tools/install/OpenROAD/bin:/OpenROAD-flow-scripts/tools/install/yosys/bin:$PATH"
    orfs=$1
    config=$2
    shift 2
    exec make -f "$orfs/flow/Makefile" DESIGN_CONFIG="$config" WORK_HOME="$PWD/orfs" \
        NUM_CORES="$ORFS_THREADS" OPENROAD_EXE="$(command -v openroad)" YOSYS_EXE="$(command -v yosys)" "$@"
    ' run "$orfs" "$config" "$@" &
job=$!
while kill -0 "$job" 2>/dev/null; do
    rss=$(docker top "$name" -eo rss 2>/dev/null | awk 'NR>1 {s+=$1} END {print s+0}') || rss=0
    if (( rss > 10223616 )); then
        echo "TCU4 memory guard stopped $name at ${rss} KiB aggregate RSS" >&2
        docker stop "$name" >/dev/null
        wait "$job" || true
        exit 125
    fi
    sleep 1
done
wait "$job"
