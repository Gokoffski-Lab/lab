# rgc-skel: whole-field RGC skeletons on HPC3

Runs [`analysis/sholl/rgc-skel`](../../sholl/rgc-skel/) on whole stitched Imaris files: one `.ims` in,
one skeleton (SWC), Sholl profile and morphometry row per labelled RGC out. CPU only.

**In:** one `.ims` per field of view, on `/pub` or `/dfs*`, plus a config YAML
(start from [`configs/field_rfp.yaml`](../../sholl/rgc-skel/configs/field_rfp.yaml)).
**Out:** a field folder (layout in [`rgcskel/field.py`](../../sholl/rgc-skel/rgcskel/field.py)); the results
are in `<field>/summary/`: `morphometry.csv`, `sholl.csv`, `cells/soma_<n>.swc` (field coordinates, um),
`status.csv`, `overview_cells.png`.

```
submit.sh ─► convert.sbatch   .ims -> field.zarr (one channel, one resolution level)
          ─► somata.sbatch    somata over the whole field -> somas.csv, tasks.csv, overview.png
               └► launch_tasks.sh ─► task.sbatch    array: one soma per element (box +-150 um around it)
                                 └► collect.sbatch  after the array, even if some elements failed
```

Each array element measures only its own soma; the other somata in its box still compete for
dendrites in E-Cut. Tasks are independent, so a failed or timed-out element is simply rerun.

## One-time setup (login node)
1. Miniforge in your home folder and this repo in `~/lab` (as in
   [microsam-count](../microsam-count/README.md#one-time-setup-login-node)).
2. The environment:
   ```bash
   ~/miniforge3/bin/mamba create -n rgcskel python=3.11 -y
   ~/miniforge3/envs/rgcskel/bin/pip install -e "$HOME/lab/analysis/sholl/rgc-skel[ims]"
   ```

## Run
```bash
cd ~/lab
export LAB_ACCOUNT=<lab CPU account>          # never commit it
analysis/hpc3/rgc-skel/submit.sh /pub/$USER/sholl/raw/f01.ims /pub/$USER/sholl/fields/f01 \
    analysis/sholl/rgc-skel/configs/field_rfp.yaml
squeue -u $USER                               # logs: <field>/logs/
```
- `DRY_RUN=1` prints the `sbatch` commands without submitting.
- The config is copied to `<field>/config.yaml`; every later step reads that copy.
- `field.zarr` is reused if it exists (`FORCE_CONVERT=1` to redo it).
- Retry failed or missing tasks: `analysis/hpc3/rgc-skel/launch_tasks.sh <field>`. Finished tasks are skipped.
  To redo a finished one, delete its `results/<field>_s<n>/` folder.
- `MAXPAR` (default 20) caps array elements running at once; `SOMA_JOBS` (default 4) sets parallel
  tiles in the soma step; `CONDA` / `ENV` point at another environment.
- If compute nodes cannot submit jobs, run `launch_tasks.sh <field>` from the login node after the
  soma job ends.

## Resources (one 16.6 GB field, level 1 = 0.30 x 0.30 x 0.14 um voxels, 14 somata)
Measured on a laptop (1 worker) on 2026-12-14:

| Step | Time | Peak RAM | Requested |
|---|---|---|---|
| convert | 21 s (0.7 GB Zarr) | < 2 GB | 2 CPU, 8 GB, 1 h |
| somata + tasks | 11 min, 25 tiles, one worker | 10.3 GB per worker | 8 CPU, 48 GB (4 workers), 2 h |
| task (one soma, densest box: 241 x 995 x 995 voxels, 10k E-Cut contacts) | 8.3 min with 8 threads | 6.7 GB | 4 CPU, 32 GB, 4 h |
| collect | seconds | small | 1 CPU, 8 GB, 30 min |

A whole field is about 15 min of wall time once the array starts (14 tasks in parallel).
