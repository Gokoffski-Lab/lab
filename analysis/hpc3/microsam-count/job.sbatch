#!/bin/bash
# micro-SAM RGC counting on one HPC3 GPU. Calls analysis/rbpms-count/scripts/microsam_batch.py.
#
# Submit from the repo root on an HPC3 login node:
#   export LAB_GPU_ACCOUNT=<your lab GPU account>     # see README; never commit it
#   sbatch -A "$LAB_GPU_ACCOUNT" analysis/hpc3/microsam-count/job.sbatch <images folder> <output folder>
#
# The run is resumable: tiles already in <output>/counts/tiles.csv are skipped, so if the job hits
# its time limit, submit the same command again.
#
#SBATCH --job-name=microsam-count
#SBATCH --partition=gpu
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=8
#SBATCH --mem=48G
#SBATCH --time=08:00:00
#SBATCH --output=microsam-count-%j.log

set -euo pipefail

DATA=${1:?usage: sbatch -A <account> job.sbatch <images folder> <output folder>}
OUTPUT=${2:?usage: sbatch -A <account> job.sbatch <images folder> <output folder>}
MODEL=${MODEL:-hvit_b_cells}          # override with: MODEL=hvit_l_cells sbatch ...
ENGINE=${ENGINE:-ais}
TILE_PX=${TILE_PX:-2048}
MIN_CONTRAST=${MIN_CONTRAST:-2.5}
SAMPLING=${SAMPLING:-fields}          # fields = 12 sampling fields per clover; grid = whole retina
FIELD_UM=${FIELD_UM:-1000}            # field side: 1000 um (1 mm²) for pig, 382 um for rat
REFINE=${REFINE:-1}                   # 0 keeps micro-SAM's first outlines (see scripts/refine.py)
CHECKPOINT=${CHECKPOINT:-}            # fine-tuned model: version name, "current" (needs RBPMS_MODELS) or file; new output folder
CONDA=${CONDA:-$HOME/miniforge3}       # where Miniforge is installed
ENV=${ENV:-rbpms-microsam}

REPO=$(git -C "${SLURM_SUBMIT_DIR:-.}" rev-parse --show-toplevel)
PY="$CONDA/envs/$ENV/bin/python"
[ -x "$PY" ] || { echo "No python at $PY: set CONDA / ENV (see README)"; exit 1; }

echo "host $(hostname)  gpu $(nvidia-smi --query-gpu=name --format=csv,noheader | head -1)"
echo "repo $(git -C "$REPO" rev-parse --short HEAD)  model $MODEL  engine $ENGINE  tile $TILE_PX  min_contrast $MIN_CONTRAST  sampling $SAMPLING  field $FIELD_UM um  refine $REFINE  checkpoint ${CHECKPOINT:-none}"

# GPU nodes have no internet: the model weights must already be in ~/.cache/micro_sam (see README).
export MICROSAM_CACHEDIR=${MICROSAM_CACHEDIR:-$HOME/.cache/micro_sam}

cd "$REPO/analysis/rbpms-count"
"$PY" scripts/microsam_batch.py run --data "$DATA" --output "$OUTPUT" \
    --model "$MODEL" --engine "$ENGINE" --tile-px "$TILE_PX" --min-contrast "$MIN_CONTRAST" \
    --sampling "$SAMPLING" --field-um "$FIELD_UM" --device cuda \
    $([ "$REFINE" = 1 ] || echo --no-refine) ${CHECKPOINT:+--checkpoint "$CHECKPOINT"}
