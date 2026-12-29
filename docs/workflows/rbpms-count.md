# RBPMS counting (automated RGC counts)

**Owner:** @winstonaluk · **Projects:** WET-Rat, WET-Pig, DOD (flatmount RBPMS) ·
**Code:** [`analysis/rbpms-count/`](https://github.com/Gokoffski-Lab/lab/tree/main/analysis/rbpms-count) ·
**Last verified:** 2026-12-07

## What it produces
Turns RBPMS-stained retinal flat mounts in `data/<retina>/` into per-image, per-retina and per-animal RGC counts
and densities. [micro-SAM](https://github.com/computational-cell-analytics/micro-sam) (Segment Anything for
Microscopy 2) outlines every cell; a person corrects the result with points in Fiji or outlines in
[napari](https://napari.org); counts and agreement figures come from the automatic and corrected results.

By default (since 2026-12-07) each retina is counted on **12 sampling fields**, 3 per petal of the clover from the
optic nerve head to the edge (central, mid, peripheral): 1 mm² fields for pig, 0.146 mm² (one 20x field of the
earlier counts) for rat. Every field is reviewed. The full count (every 2048 px tile) is the same pipeline with `sampling = grid`.

```
images ─► find clover centre + petals ─► 12 fields per retina ─► micro-SAM on the fields (HPC3 GPU or laptop)
       ─► review queue (all fields, whole retinas, arrow to the ONH) ─► Fiji points or napari outlines
       ─► reviewed counts per field, region (central/mid/peripheral) and retina
(later) the same on every tile (sampling = grid) for the full count; fine-tune micro-SAM on corrected tiles
```

The Fiji pipeline (`rbpms_count.ipynb`: Simple RGC counts reviewed in Fiji) is **retired** as of 2026-12-04 and kept
in the folder so older counts can be reproduced; its steps are at the end of this page.

## Before you start
- Reviewers: [install Pixi](../setup/pixi.md) and run `pixi run review <review folder> --reviewer <initials>` from
  the repo folder. Reviewers need no GPU.
- Or the conda environment `environment-microsam.yml` (micro-SAM, PyTorch, napari, the micro-SAM napari plugin):
  `conda env create -f analysis/rbpms-count/environment-microsam.yml`.
- Raw images stay on CRSP or local `data/<retina>/`. Never commit images, `output-microsam/`, `review/` folders or
  tracking logs; `.gitignore` excludes them.

## Steps
0. **Mark the clovers** (`python scripts/mark_clover.py <data> --field-um 1000 --who <initials>`, napari). Per
   image, all channels combined: a circle dragged onto the ONH (centre and radius) and one point per petal tip,
   with a live preview of the fields; Shift-S saves to `<data>/clover_marks.csv`, which the batch uses by itself.
   Fields then run from the ONH rim to each tip and never reach into the disc. Unmarked retinas get the
   automatic layout below.
   **Sampling fields** (`scripts/clover.py`, run inside step 1 when `sampling = fields`). On a shrunk copy of each
   image: tissue = all channels combined (each scaled to its 99.5th percentile, brightest wins); in a stitched scan, inside the non-padding area, above the lower 3-level Otsu threshold of log intensity (slide / dim / bright tissue), otherwise above Otsu's threshold, after 40 µm smoothing, largest piece, holes filled; centre = centre of mass of the
   tissue (taken as the ONH); cuts = the 4 directions from the centre with the least tissue between 30% and 85% of
   the typical radius, at least 40° apart; petal axis = half way between two cuts (if the cuts are shallower than
   0.2, petals 90° apart where the tissue reaches furthest, layout `sectors`). Petals are lettered a–d clockwise
   from the one nearest 12 o'clock. Each petal's reach (centre to edge, median over ±10°) is split into thirds;
   fields 1–3 sit in the middle of each third, at least one field width from the centre, and slide within their
   third to reach 90% tissue without overlapping another field. Written to `counts/clover_layout.csv`,
   `counts/fields.csv` and `fields/<retina>/<image>.jpg`. A hand-made layout CSV (`--layout`) overrides the
   centre, ONH radius, petal angles or petal tips (fields then run from the ONH rim to each tip); only changed retinas are re-placed and recounted.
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

   Before this, outlines that are dented (solidity below 0.945) or too large are redrawn one by one with
   click prompts (`scripts/refine.py`, on by default): merged cells split, ragged outlines redrawn, smooth filled
   cells up to 42 µm counted, unresolved shapes with solidity below 0.85 set to `rejected_background`, other
   unresolved ones flagged in the `check` column. `--labels-from <run>` adds this to a finished run.
   `scripts/compare_imaris.py` matches a run with Imaris Spots.

   `labels/<retina>/<tile>.tif` holds every object of the padded window, numbered as `cells/<retina>/<tile>.csv`.
   Tiles are appended to `counts/tiles.csv` as they finish, so a run resumes; changed settings need a new folder.
   In a fields run each field is a tile whose core is the field (plus the usual margin), and
   `counts/field_counts.csv` gives cells and cells/mm² per field.
2. **Review queue**. Sampling-fields run (notebook section 8, or `python scripts/review.py queue <run> --tiles 50`):
   every field of whole retinas, up to 50 per round, with the clover centre recorded per field (`onh_x`, `onh_y`).
   Whole-retina (grid) run: `python scripts/review.py fields <run> --fields 40` takes random 0.6 mm fields, grouped
   by retina and profile (density, share of doubtful outlines, much background): one per group, then more where
   most cells are. The group sizes are kept, so `count` can correct whole retinas with a 95% range
   (`counts/image_counts_estimated.csv`). Or whole tiles with `queue`: 50 per
   round, an equal share per retina, at even steps from fewest to most review objects, plus 5% audit tiles with
   nothing flagged; at least a quarter tissue; never a tile from an earlier round. Shuffled, named `T0001`…, and
   copied (8-bit tile image, automatic labels, cells table) into `<run>/review/`, which alone is enough to review on
   another computer.
3. **Review in Fiji** (`scripts/review_fiji.groovy`, points): yellow points on the counted cells, cyan crosses on
   the unsure objects, white box = the field, yellow arrow and distance to the ONH. Add, remove or move points;
   saving writes `review/points/<code>.csv` and a line in `review/fiji_log.csv`. Only points inside the box count.
   **Or review in napari** (`python scripts/review_napari.py <run> --reviewer <initials>`). One tile per window. The
   `cells` layer starts with the counted cells plus the bright objects over the size limit; outlines that are large,
   ragged (solidity below 0.85) or have two brightness peaks are cyan. Dim objects and background are hidden. Keys:
   Shift-F next cyan outline, Shift-R redraw the cell under the mouse with micro-SAM (on a 640 px patch centred on
   it; neighbours in the same outline are given as negative points), Shift-D draw by hand, Shift-W watershed split,
   Shift-X delete, Shift-A take a hidden object, Shift-Z undo, Shift-N save and go on. Saving writes
   `review/corrected/<code>.tif` and `.csv` and a line in `review/log.csv`. Then 15 random cells per tile are traced
   by hand without showing their outline (`review/area_check.csv`); `--repeat-check` traces 30 of them again.
   **Where it stands**: `python scripts/review.py status <run> [<run> ...] [--training <folder>]` (read only) gives
   queued, reviewed, skipped and open tiles per round and image, and flags saves too quick for the tile (under
   0.1 s per cell, from 50 cells) or with objects left undecided, images under a quarter of the run's median density
   (staining or channel), and with `--training` tiles not triaged and odd outlines without a decision. Run it when a
   folder is handed over, when it comes back and before training.
   **Skipping**: `python scripts/review.py skip <run> <codes> | --images <name> --why "<reason>" [--undo]` writes
   `review/skip.csv`. A skipped tile is not offered in napari or Fiji, not counted and never trained on; `merge`
   brings skips back from reviewers' copies.
4. **Counts after review** (notebook section 9, or `python scripts/review.py count <run>`). Compares each corrected
   tile with micro-SAM's (cells matched at IoU ≥ 0.5, both restricted to cells the tile owns; for Fiji points,
   automatic points left in place) in
   `review/reviewed_tiles.csv`, and writes `counts/image_counts_reviewed.csv`, where reviewed tiles replace the
   automatic counts; in a fields run `counts/field_counts.csv` gets the reviewed count per field. `python scripts/review.py stitch <run> <retina> <image>` builds one whole-retina label TIF. Also
   writes `review/cell_areas.csv` (area of every reviewed cell) and `review/area_agreement.csv` and `.png` (outlines
   against hand traces, Bland-Altman).
5. **Fine-tuning** (`scripts/finetune.py`): triage the new outlines, export 512 px crops in which every cell is
   outlined, train both parts of micro-SAM together on HPC3 (`finetune.sbatch`), and score on a retina the model never
   saw. Use the new model only if it beats the current one there. Only napari corrections train (Fiji saves points,
   not outlines). Versions, sharing and promotion: `analysis/rbpms-count/MODELS.md`.

## Outputs

| Artifact | Location (in `output-microsam/<run>/`) | Purpose |
|---|---|---|
| Run summary | `RUN.md` | settings, counts, review state |
| Tile ledger, image counts | `counts/tiles.csv`, `counts/image_counts.csv` | resumable per-tile record; one row per image, with objects to review |
| Per-object table | `cells/<retina>/<tile>.csv` | every object: size, contrast, `status` |
| Labels and overlays | `labels/<retina>/<tile>.tif`, `overlays/<retina>/<tile>.jpg` | all objects of the padded tile; quick look |
| Clover layout and fields | `counts/clover_layout.csv`, `counts/fields.csv`, `fields/<retina>/<image>.jpg` | fields runs: where the centre, petals and fields are |
| Field counts | `counts/field_counts.csv` | fields runs: automatic and reviewed cells and density per field |
| Review round | `review/queue.csv`, `review/images/`, `review/auto/` | what a reviewer needs, by tile code |
| Skipped tiles | `review/skip.csv` | tiles out of the round, who skipped them and why |
| Corrections | `review/points/<code>.csv` + `review/fiji_log.csv` (Fiji); `review/corrected/<code>.tif` + `review/log.csv` (napari) | corrected points or labels, who changed what |
| Agreement and counts after review | `review/reviewed_tiles.csv`, `counts/image_counts_reviewed.csv` | precision, recall, reviewed counts |
| Results | `results/` | per image, retina, animal; figures |

## QC and verification
- In a fields run, check every retina's `fields/<retina>/<image>.jpg` (notebook section 5b) before review.
- Before a batch, the notebook's pilot tile shows counted (magenta) and rejected (cyan) objects and histograms of
  diameter and contrast.
- `reviewed_tiles.csv` is the check on micro-SAM: precision, recall and count difference per reviewed tile.
- Tests use synthetic images and a stand-in segmenter (`python -m unittest discover -s analysis/rbpms-count/tests -v`):
  `test_microsam_batch.py` (tiling, border ownership, statuses, resuming), `test_clover.py` (cuts, petals, field
  placement on synthetic clovers, tears, hand layouts, fields runs, Fiji points) and `test_review.py` (queue, split, save,
  agreement, counts after review, stitching, skipping, status). The napari window was checked headless with napari 0.10; the first
  real review must be done on a lab computer.

## Tracking log
The per-animal log is **not** stored in git (the repo is public). Keep it in a shared folder on CRSP and point the
notebook at it with `RBPMS_TRACKING`.

`python scripts/rbpms.py log --runs <runs folder>` adds micro-SAM runs to it: each retina gets its stage from its run
(images counted, review tiles queued and reviewed, `review.py count` run), with the run with the most reviewed tiles
shown when a retina is in several. Without `--runs` it reads `output/`, `output-microsam/` and `RBPMS_MICROSAM_RUNS`.
Per-run detail stays in `RUN.md`; `run_card.py <runs> --index RUNS.md` lists all runs.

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
pipeline retired 2026-12-04. Sampling fields (3 per clover petal) and Fiji point review added 2026-12-07. `review.py status` and `review.py skip`
added 2026-12-23.
