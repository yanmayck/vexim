#!/usr/bin/env bash
set -euo pipefail
if (( $# < 2 )); then
    echo "Usage: $0 ORFS_DIR CONFIG_MK [MAKE_TARGET ...]" >&2
    exit 2
fi
orfs=$(realpath "$1")
config=$(realpath "$2")
output=$(dirname "$config")
shift 2
if (( $# == 0 )); then set -- finish; fi

# Configurations use absolute paths. Bind just the input directories and
# make the work directory writable by the caller's numeric identity.
here=$(cd "$(dirname "$0")" && pwd)
mounts=(-v "$orfs:$orfs:ro" -v "$output:$output" -v "$here:$here:ro")
if [[ -n ${ORFS_TOOLS:-} ]]; then
    tools=$(realpath "$ORFS_TOOLS")
    mounts+=(-v "$tools:/OpenROAD-flow-scripts/tools/install:ro")
fi
while IFS= read -r path; do
    if [[ $path == /* && -f $path && $path != "$orfs/"* && $path != "$output/"* && $path != "$here/"* ]]; then
        dir=$(dirname "$path")
        mounts+=(-v "$dir:$dir:ro")
    fi
done < <(sed -n 's/^[^=]*= //p' "$config")

docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -e QT_QPA_PLATFORM=offscreen \
    --workdir "$output" "${mounts[@]}" --entrypoint bash \
    "${ORFS_IMAGE:-openroad/orfs:latest}" -lc '
        orfs=$1
        config=$2
        output=$3
        threads=$4
        shift 4
        # ORFS images publish the tool paths. Fall back to tools on PATH.
        openroad=$(command -v openroad || true)
        yosys=$(command -v yosys || true)
        openroad=${openroad:-/OpenROAD-flow-scripts/tools/install/OpenROAD/bin/openroad}
        yosys=${yosys:-/OpenROAD-flow-scripts/tools/install/yosys/bin/yosys}
        echo "OpenROAD: $("$openroad" -version)"
        echo "Yosys: $("$yosys" -V)"
        export PATH="$(dirname "$openroad"):$(dirname "$yosys"):$PATH"
        exec make -f "$orfs/flow/Makefile" DESIGN_CONFIG="$config" WORK_HOME="$output/orfs" \
            NUM_CORES="$threads" OPENROAD_EXE="$openroad" YOSYS_EXE="$yosys" "$@"
    ' run-orfs "$orfs" "$config" "$output" "${ORFS_THREADS:-4}" "$@"
