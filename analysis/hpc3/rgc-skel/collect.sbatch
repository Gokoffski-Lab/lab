#!/bin/bash
# Merge task results into <field>/summary/ (morphometry, Sholl, field-coordinate SWCs, status).
#SBATCH --job-name=rgcskel-collect
#SBATCH --partition=standard
#SBATCH --cpus-per-task=1
#SBATCH --mem=8G
#SBATCH --time=00:30:00
set -euo pipefail
source "$RGCSKEL_HPC/common.sh"
"$RGCSKEL" collect "$1"
