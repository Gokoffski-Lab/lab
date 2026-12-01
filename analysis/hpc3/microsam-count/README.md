# microsam-count: micro-SAM RGC counts on an HPC3 GPU

Runs the batch step of [`analysis/rbpms-count/microsam_count.ipynb`](../../rbpms-count/) on one GPU, with
[`microsam_batch.py run`](../../rbpms-count/scripts/microsam_batch.py). Same inputs, outputs and resume
behaviour as the notebook. Do the pilot tile and the results/QC sections in the notebook.

**In:** a folder of images, one sub-folder per retina (`<images>/1001L/*.tif`), on `/pub` or `/dfs*`.
**Out:** `<output>/counts/image_counts.csv`, per-tile `cells/`, `labels/`, `overlays/` (see the rbpms-count README).

## One-time setup (login node)
1. Miniforge in `/pub/$USER/miniforge3` (`bash Miniforge3-Linux-x86_64.sh -b -p /pub/$USER/miniforge3`).
2. Clone this repo into `/pub/$USER/lab`.
3. Create the environment with the CUDA build of PyTorch (login nodes have no GPU, hence the override):
   ```bash
   cd /pub/$USER/lab/analysis/rbpms-count
   CONDA_OVERRIDE_CUDA=12.4 /pub/$USER/miniforge3/bin/mamba env create -f environment-microsam.yml "pytorch=*=cuda*"
   ```
4. Download the model weights on the login node (GPU nodes have no internet):
   ```bash
   /pub/$USER/miniforge3/envs/rbpms-microsam/bin/python -c "import sys; sys.path.insert(0,'scripts'); \
     import microsam_batch as mb; [mb.load_segmenter(mb.Settings(model=m, device='cpu')) for m in ('hvit_t_cells','hvit_b_cells')]"
   ```

## Run
```bash
cd /pub/$USER/lab
export LAB_GPU_ACCOUNT=<lab GPU account>     # `sbank balance statement -u $USER`; never commit it
sbatch -A "$LAB_GPU_ACCOUNT" analysis/hpc3/microsam-count/job.sbatch /pub/$USER/rbpms/data /pub/$USER/rbpms/output-microsam/hvit_b_cells_ais
squeue -u $USER                               # watch it; the log is microsam-count-<jobid>.log
```
`MODEL`, `ENGINE`, `TILE_PX`, `CONDA` and `ENV` can be set in front of `sbatch` to override the defaults.
If the job runs out of time, submit the same command again: finished tiles are skipped.
A new model or engine needs a new output folder.

Copy results back with `rsync -av hpc3:/pub/<user>/rbpms/output-microsam/ output-microsam/` from the laptop,
then open `microsam_count.ipynb` with `OUTPUT_FOLDER` pointing at it for results, QC and the Fiji comparison.
