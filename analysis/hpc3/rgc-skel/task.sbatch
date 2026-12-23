#!/bin/bash
# One soma per array element: cut its box from field.zarr, trace, E-Cut, Sholl.
# Resumable: a task whose results/<name>/run.json exists is skipped.
#SBATCH --job-name=rgcskel-task
#SBATCH --partition=standard
#SBATCH --cpus-per-task=4
#SBATCH --mem=32G
#SBATCH --time=04:00:00
set -euo pipefail
source "$RGCSKEL_HPC/common.sh"
export TMPDIR=${TMPDIR:-/tmp}
"$RGCSKEL" run-task "$1" -c "$1/config.yaml" --task "$SLURM_ARRAY_TASK_ID" -j "$SLURM_CPUS_PER_TASK"
