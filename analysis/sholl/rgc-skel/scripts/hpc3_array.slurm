#!/bin/bash
# UCI HPC3: one field of view per array task (CPU only; E-Cut + kimimaro need no GPU).
# Usage: N=$(ls data/*.tif | grep -v -e _somas -e _probmap | wc -l)
#        sbatch --array=0-$((N-1)) scripts/hpc3_array.slurm data/ my.yaml results/
#SBATCH --job-name=rgcskel
#SBATCH --partition=standard
#SBATCH --account=CHANGE_ME          # lab account
#SBATCH --cpus-per-task=4
#SBATCH --mem=32G
#SBATCH --time=02:00:00
#SBATCH --output=logs/%x_%A_%a.out

set -euo pipefail
DATA=${1:?data folder}; CFG=${2:?config yaml}; OUT=${3:?output folder}
module load anaconda/2024.06 2>/dev/null || true
source activate rgcskel
mkdir -p logs "$OUT"
rgcskel run "$DATA" -c "$CFG" -o "$OUT" --index "$SLURM_ARRAY_TASK_ID" -j "$SLURM_CPUS_PER_TASK"
