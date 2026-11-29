#!/usr/bin/env bash
# This script runs inside the container. Host docker top can be unavailable
# in runtimes without a Docker cgroup driver.
set -euo pipefail
# tcmalloc reserves 1 GiB aligned virtual ranges even when most pages are
# untouched. Limit address space separately from resident RAM below.
ulimit -v 16777216
export PATH="/OpenROAD-flow-scripts/tools/install/OpenROAD/bin:/OpenROAD-flow-scripts/tools/install/yosys/bin:$PATH"

orfs=$1
config=$2
shift 2
setsid make -f "$orfs/flow/Makefile" DESIGN_CONFIG="$config" WORK_HOME="$PWD/orfs" \
    NUM_CORES="$ORFS_THREADS" OPENROAD_EXE="$(command -v openroad)" YOSYS_EXE="$(command -v yosys)" "$@" &
job=$!
trap 'kill -TERM -- "-$job" 2>/dev/null || true' TERM INT

peak=0
while kill -0 "$job" 2>/dev/null; do
    rss=$(ps -e -o rss= | awk '{sum+=$1} END {print sum+0}')
    if (( rss > peak )); then
        peak=$rss
    fi
    if (( rss > 9961472 )); then
        echo "TCU4 memory guard stopped the job at ${rss} KiB aggregate RSS" >&2
        kill -TERM -- "-$job" 2>/dev/null || true
        sleep 1
        kill -KILL -- "-$job" 2>/dev/null || true
        wait "$job" || true
        exit 125
    fi
    sleep 0.25
done
echo "TCU4 sampled aggregate RSS peak: ${peak} KiB"
wait "$job"
