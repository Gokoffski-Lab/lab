#!/bin/bash
# Fine-tune micro-SAM on reviewed fields, on one HPC3 GPU. Calls analysis/rbpms-count/scripts/finetune.py.
# First run `finetune.py triage` and `finetune.py export` (no GPU needed) and copy the training folder to /pub.
#
#   sbatch -A "$LAB_GPU_ACCOUNT" analysis/hpc3/microsam-count/finetune.sbatch <training folder> <model name>
#
#SBATCH --job-name=microsam-finetune
#SBATCH --partition=gpu
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=8
#SBATCH --mem=48G
#SBATCH --time=12:00:00
#SBATCH --output=microsam-finetune-%j.log

set -euo pipefail

TRAINING=${1:?usage: sbatch -A <account> finetune.sbatch <training folder> <model name>}
NAME=${2:?usage: sbatch -A <account> finetune.sbatch <training folder> <model name>}
MODEL=${MODEL:-hvit_b_cells}           # the model to start from
EPOCHS=${EPOCHS:-50}                   # at most; stops after 10 epochs without improvement
BATCH=${BATCH:-1}
FREEZE=${FREEZE:-0}                    # 1 = keep the encoder as it is (for few training fields)
CONDA=${CONDA:-$HOME/miniforge3}
ENV=${ENV:-rbpms-microsam}

REPO=$(git -C "${SLURM_SUBMIT_DIR:-.}" rev-parse --show-toplevel)
PY="$CONDA/envs/$ENV/bin/python"
[ -x "$PY" ] || { echo "No python at $PY: set CONDA / ENV (see README)"; exit 1; }
export MICROSAM_CACHEDIR=${MICROSAM_CACHEDIR:-$HOME/.cache/micro_sam}   # GPU nodes have no internet

echo "host $(hostname)  gpu $(nvidia-smi --query-gpu=name --format=csv,noheader | head -1)"
echo "repo $(git -C "$REPO" rev-parse --short HEAD)  start $MODEL  name $NAME  epochs $EPOCHS  batch $BATCH  freeze $FREEZE"

"$PY" "$REPO/analysis/rbpms-count/scripts/finetune.py" train "$TRAINING" --name "$NAME" --model "$MODEL" \
    --epochs "$EPOCHS" --batch "$BATCH" --device cuda $([ "$FREEZE" = 1 ] && echo --freeze-encoder)
