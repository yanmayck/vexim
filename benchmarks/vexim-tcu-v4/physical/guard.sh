#!/usr/bin/env bash
# This script runs inside the container. Host docker top can be unavailable
# in runtimes without a Docker cgroup driver.
set -euo pipefail
export PATH="/OpenROAD-flow-scripts/tools/install/OpenROAD/bin:/OpenROAD-flow-scripts/tools/install/yosys/bin:$PATH"

orfs=$1
config=$2
shift 2
rss_limit=${TCU4_PNR_RSS_KIB:-9961472}
virtual_limit=${TCU4_PNR_VIRTUAL_KIB:-16777216}
for arg in "$@"; do
    if [[ $arg == drc ]]; then
        rss_limit=${TCU4_KLAYOUT_RSS_KIB:-$rss_limit}
        virtual_limit=${TCU4_KLAYOUT_VIRTUAL_KIB:-$virtual_limit}
    fi
done
[[ $rss_limit =~ ^[1-9][0-9]*$ && $virtual_limit =~ ^[1-9][0-9]*$ ]]
# tcmalloc can reserve virtual ranges without committing resident pages.
ulimit -v "$virtual_limit"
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
    if (( rss > rss_limit )); then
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
