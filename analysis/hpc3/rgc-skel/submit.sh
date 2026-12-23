#!/bin/bash
# Whole-field rgc-skel on HPC3: one .ims file -> per-cell SWC, Sholl and morphometry.
#
#   export LAB_ACCOUNT=<lab CPU account>        # never commit it
#   analysis/hpc3/rgc-skel/submit.sh <file.ims> <field folder> <config.yaml>
#
# Chain (each step starts only if the one before succeeded):
#   convert.sbatch   .ims -> <field>/field.zarr                       (skipped if it exists)
#   somata.sbatch    somata.csv + tasks.csv, then launch_tasks.sh submits
#     task.sbatch    an array, one element per soma (rgcskel run-task)
#     collect.sbatch after the array ends, even if some tasks failed: <field>/summary/
#
# DRY_RUN=1 prints the sbatch commands only; FORCE_CONVERT=1 redoes the Zarr;
# MAXPAR caps array elements running at once (default 20).
# Retry failed or missing tasks later (finished ones are skipped):
#   analysis/hpc3/rgc-skel/launch_tasks.sh <field folder>
set -euo pipefail
usage="usage: submit.sh <file.ims> <field folder> <config.yaml>"
IMS=$(realpath "${1:?$usage}")
FIELD=$(realpath -m "${2:?$usage}")
CFG=$(realpath "${3:?$usage}")
: "${LAB_ACCOUNT:?export LAB_ACCOUNT=<lab CPU account> first}"
HERE=$(dirname "$(realpath "$0")")
export RGCSKEL_HPC=$HERE CONDA=${CONDA:-$HOME/miniforge3} ENV=${ENV:-rgcskel}

mkdir -p "$FIELD/logs"
[ "$CFG" = "$FIELD/config.yaml" ] || cp "$CFG" "$FIELD/config.yaml"   # the config used stays with the results
sb() { if [ "${DRY_RUN:-0}" = 1 ]; then echo "sbatch $*" >&2; echo "DRY$RANDOM"; else sbatch --parsable -A "$LAB_ACCOUNT" "$@"; fi; }

DEP=()
if [ -d "$FIELD/field.zarr" ] && [ "${FORCE_CONVERT:-0}" != 1 ]; then
  echo "field.zarr exists; skipping conversion (FORCE_CONVERT=1 to redo)"
else
  J=$(sb --output="$FIELD/logs/%x-%j.log" "$HERE/convert.sbatch" "$IMS" "$FIELD")
  echo "convert: $J"
  DEP=(--dependency=afterok:"$J")
fi
J=$(sb "${DEP[@]}" --output="$FIELD/logs/%x-%j.log" "$HERE/somata.sbatch" "$FIELD")
echo "somata:  $J  (submits the per-soma array and collect when it finishes)"
echo "watch:   squeue -u \$USER ; logs in $FIELD/logs/"
