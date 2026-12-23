# Sourced by every rgc-skel job. Override in front of submit.sh:
#   CONDA  Miniforge folder (default ~/miniforge3)    ENV  conda env with rgc-skel (default rgcskel)
CONDA=${CONDA:-$HOME/miniforge3}
ENV=${ENV:-rgcskel}
RGCSKEL="$CONDA/envs/$ENV/bin/rgcskel"
[ -x "$RGCSKEL" ] || { echo "No rgcskel at $RGCSKEL: set CONDA / ENV (see README)" >&2; exit 1; }
echo "host $(hostname)  job ${SLURM_JOB_ID:-local}${SLURM_ARRAY_TASK_ID:+_$SLURM_ARRAY_TASK_ID}  $(date -Is)"
