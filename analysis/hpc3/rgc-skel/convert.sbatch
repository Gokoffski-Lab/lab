#!/bin/bash
# .ims -> <field>/field.zarr (one channel, one resolution level; see field: in the config).
# ~20 s per 16 GB file on a laptop SSD; reading from /dfs is slower.
#SBATCH --job-name=rgcskel-convert
#SBATCH --partition=standard
#SBATCH --cpus-per-task=2
#SBATCH --mem=8G
#SBATCH --time=01:00:00
set -euo pipefail
source "$RGCSKEL_HPC/common.sh"
"$RGCSKEL" convert "$1" "$2" -c "$2/config.yaml"
