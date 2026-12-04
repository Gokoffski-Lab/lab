# RBPMS counting (automated RGC counts)

**Owner:** @winstonaluk · **Projects:** WET-Rat, WET-Pig, DOD (flatmount RBPMS) ·
**Code:** [`analysis/rbpms-count/`](https://github.com/Gokoffski-Lab/lab/tree/main/analysis/rbpms-count) ·
**Last verified:** 2026-12-04

## What it produces
Turns RBPMS-stained retinal flat mounts in `data/<retina>/` into per-image, per-retina and per-animal RGC counts
and densities. [micro-SAM](https://github.com/computational-cell-analytics/micro-sam) (Segment Anything for
Microscopy 2) outlines every cell tile by tile; a person corrects a sample of tiles in
[napari](https://napari.org); counts and agreement figures come from the automatic and corrected tiles.

```
images ─► micro-SAM, every tile (HPC3 GPU) ─► counted cells + objects to review (clusters, dim)
       ─► review queue (50 tiles a round) ─► napari review (laptop) ─► corrected label TIFs
       ─► counts with reviewed tiles + agreement per tile ─► (later) fine-tune micro-SAM on the corrected tiles
```

The Fiji pipeline (`rbpms_count.ipynb`: Simple RGC counts reviewed in Fiji) is **retired** as of 2026-12-04 and kept
in the folder so older counts can be reproduced; its steps are at the end of this page.

## Before you start
- The conda environment `environment-microsam.yml` (micro-SAM, PyTorch, napari, the micro-SAM napari plugin):
  `conda env create -f analysis/rbpms-count/environment-microsam.yml`. Reviewers need no GPU.
- Raw images stay on CRSP or local `data/<retina>/`. Never commit images, `output-microsam/`, `review/` folders or
  tracking logs; `.gitignore` excludes them.

## Steps
1. **Automatic count** (`microsam_count.ipynb` sections 1–7, or `python scripts/microsam_batch.py run`; on HPC3
   `analysis/hpc3/microsam-count/job.sbatch`). Each image is tiled with `tiling.py` (2048 px cores that cover the
   image once, plus a margin derived from `MAX_DIAMETER_UM`), contrast-stretched with per-image percentiles and
   segmented with micro-SAM. Every object is classified by the tile whose core holds its centroid:
   - `counted`: diameter within `MIN_DIAMETER_UM`–`MAX_DIAMETER_UM` and mean at least `MIN_CONTRAST` (2.5) times the
     local background (20th percentile of blocks about 3 cell diameters wide);
   - `review_cluster`: too large but bright, usually touching cells; `review_dim`: below the contrast rule;
   - `rejected_background`: too large *and* below the contrast rule (87% of the too-large objects on the first real
     retina: polygons over dim background); hidden in review, can be pulled back;
   - `rejected_small`: debris; `neighbour`: belongs to the next tile.

   `labels/<retina>/<tile>.tif` holds every object of the padded window, numbered as `cells/<retina>/<tile>.csv`.
   Tiles are appended to `counts/tiles.csv` as they finish, so a run resumes; changed settings need a new folder.
2. **Review queue** (notebook section 8, or `python scripts/review.py queue <run> --tiles 50`). Picks 50 tiles per
   round: an equal share per retina, at even steps from fewest to most review objects, plus 5% audit tiles with
   nothing flagged; at least a quarter tissue; never a tile from an earlier round. Shuffled, named `T0001`…, and
   copied (8-bit tile image, automatic labels, cells table) into `<run>/review/`, which alone is enough to review on
   another computer.
3. **Review in napari** (`python scripts/review_napari.py <run> --reviewer <initials>`). One tile per window, with
   micro-SAM's annotator (embeddings cached in `review/embeddings/`) and layers for counted cells (magenta),
   clusters (cyan), dim objects (yellow), neighbours and the counting area. Keys: Shift-A accept as one cell,
   Shift-W automatic split (watershed from brightness peaks at least half a cell apart; cell size from the tile's
   counted cells), Shift-X delete, Shift-N save and next; micro-SAM point prompts and napari's paint tools also
   work. Saving writes `review/corrected/<code>.tif` and `.csv` and a line in `review/log.csv` (reviewer, minutes,
   kept, removed, added, clusters split, undecided).
4. **Counts after review** (notebook section 9, or `python scripts/review.py count <run>`). Compares each corrected
   tile with micro-SAM's (cells matched at IoU ≥ 0.5, both restricted to cells the tile owns) in
   `review/reviewed_tiles.csv`, and writes `counts/image_counts_reviewed.csv`, where reviewed tiles replace the
   automatic counts. `python scripts/review.py stitch <run> <retina> <image>` builds one whole-retina label TIF.
5. **Fine-tuning** (planned): train micro-SAM on the corrected tiles on HPC3, holding out whole animals, and use the
   new model only if it beats the current one on them.

## Outputs

| Artifact | Location (in `output-microsam/<run>/`) | Purpose |
|---|---|---|
| Tile ledger, image counts | `counts/tiles.csv`, `counts/image_counts.csv` | resumable per-tile record; one row per image, with objects to review |
| Per-object table | `cells/<retina>/<tile>.csv` | every object: size, contrast, `status` |
| Labels and overlays | `labels/<retina>/<tile>.tif`, `overlays/<retina>/<tile>.jpg` | all objects of the padded tile; quick look |
| Review round | `review/queue.csv`, `review/images/`, `review/auto/` | what a reviewer needs, by tile code |
| Corrections | `review/corrected/<code>.tif`, `review/log.csv` | corrected labels (ground truth), who changed what |
| Agreement and counts after review | `review/reviewed_tiles.csv`, `counts/image_counts_reviewed.csv` | precision, recall, reviewed counts |
| Results | `results/` | per image, retina, animal; figures |

## QC and verification
- Before a batch, the notebook's pilot tile shows counted (magenta) and rejected (cyan) objects and histograms of
  diameter and contrast.
- `reviewed_tiles.csv` is the check on micro-SAM: precision, recall and count difference per reviewed tile.
- Tests use synthetic images and a stand-in segmenter (`python -m unittest discover -s analysis/rbpms-count/tests -v`):
  `test_microsam_batch.py` (tiling, border ownership, statuses, resuming) and `test_review.py` (queue, split, save,
  agreement, counts after review, stitching). The napari window was checked headless with napari 0.10; the first
  real review must be done on a lab computer.

## Tracking log
The per-animal log is **not** stored in git (the repo is public). Keep it in a shared folder on CRSP and point the
notebook at it with `RBPMS_TRACKING`.

## Retired: Fiji pipeline
`rbpms_count.ipynb` (environment `environment.yml`, Fiji with the `RBPMS-Count` update site):
1. **Inspect** (`python scripts/rbpms.py inspect`): Bio-Formats survey into `output/counts/images.csv`.
2. **Normalize, tile, count** (`python scripts/rbpms.py count --tile-px 2048`): single-channel TIFFs in
   `output/normalized/`, padded tiles, Simple RGC per tile with centroid-in-core ownership, folded into
   `output/counts/auto_counts.csv`.
3. **Manual review** in Fiji (**Plugins › RGC › Review Counts**) into `output/counts/manual_counts.csv`.
4. **Analysis**: counts per image, eye and animal in `output/results/`.

micro-SAM results can still be compared with these counts in notebook section 10.

## History
Moved from `Gokoffski-Lab/rbpms-count`, code only. Whole-image tiling and non-TIFF normalization were integrated on
`rbpms-count/segment-tifs`. micro-SAM batch counting added 2026-12-01; napari review workflow added and the Fiji
pipeline retired 2026-12-04.
