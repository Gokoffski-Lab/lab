# microsam-count: micro-SAM RGC counts on an HPC3 GPU

Runs the batch step of [`analysis/rbpms-count/microsam_count.ipynb`](../../rbpms-count/) on one GPU, with
[`microsam_batch.py run`](../../rbpms-count/scripts/microsam_batch.py). Same inputs, outputs and resume
behaviour as the notebook. Do the pilot tile and the results/QC sections in the notebook.

**In:** a folder of images, one sub-folder per retina (`<images>/1001L/*.tif`), on `/pub` or `/dfs*`.
**Out:** `<output>/counts/image_counts.csv`, per-tile `cells/`, `labels/`, `overlays/` (see the rbpms-count README).

## One-time setup (login node)
1. Miniforge in your home folder: `bash Miniforge3-Linux-x86_64.sh -b -p ~/miniforge3` (about 15 GB of the
   50 GB home quota with this environment). Installing it on `/pub` (BeeGFS) is not recommended: the installer's
   many small-file writes stalled there and overloaded the login node.
2. Clone this repo into `~/lab`.
3. Create the environment with the CUDA build of PyTorch. Login nodes have no GPU, so tell conda to pretend:
   copy `analysis/rbpms-count/environment-microsam.yml` to e.g. `~/setup/environment-microsam-gpu.yml`,
   uncomment its `pytorch=*=cuda*` and `cuda-version=12` lines, then
   ```bash
   CONDA_OVERRIDE_CUDA=12.4 ~/miniforge3/bin/mamba env create -f ~/setup/environment-microsam-gpu.yml
   ```
4. Download the model weights on the login node (GPU nodes have no internet); they go to `~/.cache/micro_sam`:
   ```bash
   cd ~/lab/analysis/rbpms-count
   ~/miniforge3/envs/rbpms-microsam/bin/python -c "import sys; sys.path.insert(0,'scripts'); \
     import microsam_batch as mb; [mb.load_segmenter(mb.Settings(model=m, device='cpu')) for m in ('hvit_t_cells','hvit_b_cells')]"
   ```

## Run
```bash
cd ~/lab
export LAB_GPU_ACCOUNT=<lab GPU account>     # `sbank balance statement -u $USER`; never commit it
sbatch -A "$LAB_GPU_ACCOUNT" analysis/hpc3/microsam-count/job.sbatch /pub/$USER/rbpms/data /pub/$USER/rbpms/output-microsam/hvit_b_cells_ais_fields
squeue -u $USER                               # watch it; the log is microsam-count-<jobid>.log
```
Keep images and output on `/pub`, not in home. `SAMPLING`, `FIELD_UM` (1000 = 1 mm² fields for pig, 382 for rat), `MODEL`, `ENGINE`, `TILE_PX`, `MIN_CONTRAST`, `REFINE`, `CHECKPOINT`, `CONDA` and `ENV` can be set in front of `sbatch` to override the defaults.
The default `SAMPLING=fields` counts only the 12 sampling fields of each retina (3 per petal; a few minutes per
retina). Clover marks made with `mark_clover.py` (`clover_marks.csv` in the images folder) are used by
themselves: copy that file to HPC3 with the images. For the full count, run `SAMPLING=grid sbatch ...` into another folder (about 15 minutes per retina on a V100).
If the job runs out of time, submit the same command again: finished tiles are skipped.
A new model or engine needs a new output folder.

Train a lab model on reviewed fields (after `finetune.py export`, see the rbpms-count README, section 5):
```bash
sbatch -A "$LAB_GPU_ACCOUNT" analysis/hpc3/microsam-count/finetune.sbatch <training folder> <model name>
```
Release it into the lab's shared models folder (`python analysis/rbpms-count/scripts/models.py release
<training folder>/checkpoints/<model name> --version <name>`; see `analysis/rbpms-count/MODELS.md`), then count with
it by name: `export RBPMS_MODELS=<models folder>` and `CHECKPOINT=<name> sbatch ... job.sbatch <images> <new output>`
(`CHECKPOINT=current` = the promoted one; the run records the version and the file's checksum). If the compute nodes
cannot read the CRSP share, copy the version's folder and `models.csv` to `/pub/$USER/models` and point
`RBPMS_MODELS` there. A file path also works: `CHECKPOINT=<training folder>/checkpoints/<model name>/best.pt`.

Doubtful outlines are redrawn one by one after the segmentation (`REFINE=1`, the default; see `scripts/refine.py`).
A run made without it can be refined afterwards: `microsam_batch.py run --labels-from <old run> --output <new folder>`.

Runs made before 2026-12-04 saved only the counted cells; run again into a new folder before review.

Make the review round on HPC3, where the images are (a login node is enough; it only reads images and copies tiles):
```bash
conda activate rbpms-microsam
# sampling-fields run: every field of whole retinas
python analysis/rbpms-count/scripts/review.py queue /pub/$USER/rbpms/output-microsam/hvit_b_cells_ais_fields --tiles 50
# whole-retina (SAMPLING=grid) run: random small fields of every profile
python analysis/rbpms-count/scripts/review.py fields /pub/$USER/rbpms/output-microsam/hvit_b_cells_ais --fields 40
```
Then copy the run to the laptop with `rsync -av hpc3:/pub/<user>/rbpms/output-microsam/ output-microsam/`
(or only its `review/` folder to a reviewer's computer) and review with `scripts/review_fiji.groovy` (points) or `scripts/review_napari.py` (outlines); see the
rbpms-count README. `microsam_count.ipynb` with `OUTPUT_FOLDER` pointing at the run shows results, QC and the
counts after review.
