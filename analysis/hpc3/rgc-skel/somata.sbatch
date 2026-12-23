#!/bin/bash
# Somata over the whole field (tiled, one global threshold), one task per soma, then the array.
# Each tile worker peaks at ~10 GB (200 um tiles, level 1); keep SOMA_JOBS x 10 GB under --mem.
#SBATCH --job-name=rgcskel-somata
#SBATCH --partition=standard
#SBATCH --cpus-per-task=8
#SBATCH --mem=48G
#SBATCH --time=02:00:00
set -euo pipefail
source "$RGCSKEL_HPC/common.sh"
FIELD=$1
"$RGCSKEL" somata "$FIELD" -c "$FIELD/config.yaml" -j "${SOMA_JOBS:-4}"
"$RGCSKEL" tasks "$FIELD" -c "$FIELD/config.yaml"
bash "$RGCSKEL_HPC/launch_tasks.sh" "$FIELD"
