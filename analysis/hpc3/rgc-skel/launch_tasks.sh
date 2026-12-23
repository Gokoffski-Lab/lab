#!/bin/bash
# Submit the per-soma array and the collect job for a field that already has tasks.csv.
# somata.sbatch calls this; run it by hand to retry (tasks with results/<name>/run.json are skipped).
#   analysis/hpc3/rgc-skel/launch_tasks.sh <field folder>
set -euo pipefail
FIELD=$(realpath "${1:?usage: launch_tasks.sh <field folder>}")
: "${LAB_ACCOUNT:?export LAB_ACCOUNT=<lab CPU account> first}"
HERE=${RGCSKEL_HPC:-$(dirname "$(realpath "$0")")}
export RGCSKEL_HPC=$HERE
N=$(( $(wc -l < "$FIELD/tasks.csv") - 1 ))
[ "$N" -gt 0 ] || { echo "no tasks in $FIELD/tasks.csv" >&2; exit 1; }
sb() { if [ "${DRY_RUN:-0}" = 1 ]; then echo "sbatch $*" >&2; echo "DRY$RANDOM"; else sbatch --parsable -A "$LAB_ACCOUNT" "$@"; fi; }
A=$(sb --array=0-$((N - 1))%"${MAXPAR:-20}" --output="$FIELD/logs/%x-%A_%a.log" "$HERE/task.sbatch" "$FIELD")
A=${A%%;*}
C=$(sb --dependency=afterany:"$A" --output="$FIELD/logs/%x-%j.log" "$HERE/collect.sbatch" "$FIELD")
echo "tasks: array $A ($N somata); collect: $C"
