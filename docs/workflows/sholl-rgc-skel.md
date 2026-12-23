# RGC skeletons and Sholl, automatic (rgc-skel)

**Owner:** @winstonaluk · **Projects:** GCR (Glaucoma) ·
**Code:** [`analysis/sholl/rgc-skel/`](https://github.com/Gokoffski-Lab/lab/tree/main/analysis/sholl/rgc-skel),
[`analysis/hpc3/rgc-skel/`](https://github.com/Gokoffski-Lab/lab/tree/main/analysis/hpc3/rgc-skel) ·
**Last verified:** 2026-12-14 (one field, laptop; HPC3 chain not yet run)

!!! warning "In development"
    Tracing settings are tuned on one 241 µm crop and scored without hand tracings. Faint distal dendrites
    and cell ownership of overlapping arbors are not yet reliable. Do not report per-cell numbers until
    the hand-traced check in *QC* passes. The manual SNT workflow ([Sholl analysis (SNT)](sholl-snt.md))
    stays the reference.

## What it produces
From one stitched, deconvolved Imaris file (sparse-labelled RGCs, RFP channel): one 3D skeleton (SWC),
Sholl profile and morphometry row (cable length, branch points, tips, field area, …) per labelled RGC,
with no manual tracing. All tracing is in 3D; max projections are only used for QC pictures.

```
.ims ─► field.zarr ─► somata (whole field, tiled) ─► one box per soma (±150 µm)
     ─► per box: foreground mask ─► kimimaro 3D skeleton ─► E-Cut splits shared arbors ─► Sholl
     ─► summary/: morphometry.csv, sholl.csv, cells/*.swc (field coordinates)
```

## Before you start
- Python environment with `pip install -e "analysis/sholl/rgc-skel[ims]"` (Python ≥ 3.11).
- For whole fields: an HPC3 account, the UCI VPN off campus, and the `.ims` files on `/pub` or `/dfs*`.
  A laptop with 16 GB+ RAM handles single crops and a single soma task.
- Never commit images, `data/`, `runs/` or field folders.

## Steps
1. **Config.** Copy `configs/field_rfp.yaml`. `field:` sets the channel (RFP = 2), the Imaris resolution level
   (1 = XY halved, 0.30 × 0.30 × 0.14 µm on our 40× stitches) and the box radius (largest dendritic field radius).
2. **Whole field on HPC3** (one command per `.ims`; details in the
   [HPC3 README](https://github.com/Gokoffski-Lab/lab/tree/main/analysis/hpc3/rgc-skel)):
   ```bash
   export LAB_ACCOUNT=<lab CPU account>
   analysis/hpc3/rgc-skel/submit.sh <file.ims> <field folder> <config.yaml>
   ```
   The same steps run locally one by one:
   ```bash
   rgcskel convert <file.ims> <field> -c cfg.yaml   # .ims -> <field>/field.zarr, padding planes flagged
   rgcskel somata <field> -c cfg.yaml -j 2          # somas.csv, field.zarr/somas
   rgcskel tasks <field> -c cfg.yaml                # tasks.csv, overview.png
   rgcskel run-task <field> -c cfg.yaml --task 0    # one soma; resumable
   rgcskel collect <field>                          # summary/
   ```
3. **Check `overview.png`** (somata found, numbered) before trusting the array, and
   `summary/overview_cells.png` + `summary/status.csv` after.

## How it works (and why)
- **Zarr conversion.** Jobs read only their own box instead of the 16 GB file. Stitched, deconvolved files
  carry dark padding planes at both z ends; they are recorded (`z_valid`) and left out of every step, because
  they break background estimates.
- **Somata** (`rgcskel/somadetect.py`, no Cellpose): smooth, box opening wider than dendrites, one global
  threshold for the whole field, set from the noise of the opened image (background + 8 robust SD, measured
  over all tiles in a first pass), watershed split, 150–6000 µm³, mean at least 15 robust SD above background.
  A threshold set from the brightest voxels instead (as on single crops) fails on whole fields: somata are too
  small a share of the voxels, and the threshold fell to background (2505 false somata). Of two blobs whose XY
  footprints mostly overlap, the dimmer is dropped: deconvolution repeats a bright soma as dimmer copies
  ~8 µm above and below it. Labels are then grown 4 µm (XY) / 10 µm (Z) into the soma's own glow,
  so the glow cannot sprout false branches.
- **One task per soma.** A box of ±150 µm around the soma, full valid z. Only that soma is measured; every
  other soma in the box competes for dendrites in E-Cut. Neighbouring arbors are traced more than once, but
  tasks are independent and need no stitching.
- **Tracing settings** (`configs/field_rfp.yaml`) are tuning run 4 of 5 on a test crop: smoothing 0.8 µm,
  background flattening 3 µm, threshold background + 4 robust SD, closing 1 µm, spurs < 8 µm pruned.

## Outputs
| File | Where | Content |
|---|---|---|
| `morphometry.csv` | `<field>/summary/` | one row per soma, with soma position, `box_clipped`, `touches_xy_border` |
| `sholl.csv` | `<field>/summary/` | radius_um, intersections, soma |
| `cells/soma_<n>.swc` | `<field>/summary/` | 3D skeleton, µm, field coordinates |
| `status.csv` | `<field>/summary/` | ok / failed / missing / no_cell per task, with flags |
| `results/<field>_s<n>/` | `<field>/` | full per-task output (`qc.png`, `run.json`, unsplit clusters) |

## QC: how to tell it worked
- Every bright soma in `overview.png` has a number; no numbers on empty background or directly above/below
  another soma.
- `status.csv`: all `ok`. Exclude cells with `box_clipped` or `touches_xy_border` from Sholl comparisons.
- Before reporting: hand-trace 2–3 cells in SNT and score them with `tests/evaluate.py` (recall, purity, Sholl
  error). This check has not been done yet.

## Troubleshooting
| Symptom | Fix |
|---|---|
| Warning "soma(s) reach a tile edge" | raise `field.halo_um` |
| Somata missing in dim cells | lower `field.soma.thr_k_mad` (8 → 6) or `min_contrast_k_mad`; check `overview.png` |
| Ghost somata above/below bright ones | lower `field.soma.ghost_overlap` |
| Task out of memory | lower `field.box_radius_um`, or request more `--mem` in `task.sbatch` |
| Task out of time (dense arbors, E-Cut) | rerun `launch_tasks.sh`; raise `--time` in `task.sbatch` |
