# RBPMS counting (automated RGC counts)

**Owner:** @winstonaluk · **Projects:** WET-Rat, WET-Pig, DOD (flatmount RBPMS) ·
**Code:** [`analysis/rbpms-count/`](https://github.com/Gokoffski-Lab/lab/tree/main/analysis/rbpms-count) ·
**Last verified:** 2026-12-01

## What it produces
Turns retinal flat-mount images (`.czi`, `.lif`, `.nd2`, `.tif`, and other Bio-Formats containers) in `data/<retina>/` into per-image and per-animal RGC counts, densities, and QC figures in `output/results/`. Non-TIFF inputs are normalized into single-channel 2D `.tif` files, large images are tiled into smaller `.tif` segments with non-overlapping cores, each tile is counted with the Simple RGC method, and tile results fold back into one unified record per original image.

## Before you start
- **Fiji** with the `RBPMS-Count` update site (`https://sites.imagej.net/Gokoffski-Lab/`) or `python scripts/rbpms.py install-review-tool`.
- **JupyterLab Desktop** (or conda: `conda env create -f analysis/rbpms-count/environment.yml`).
- Raw images stay on CRSP or local `data/<retina>/`; never commit images, `output/`, or `tracking/` logs.

## Steps
1. **Inspect inputs** (`rbpms.inspect` or `python scripts/rbpms.py inspect`): scans `data/` with Bio-Formats without loading pixels, writes `output/counts/images.csv` with detected format, series, dimensions, pixel size (`um_per_px`), planned tile count, and any unreadable-file errors.
2. **Normalize, tile, and count** (`rbpms.count` or `python scripts/rbpms.py count --tile-px 2048`):
   - Normalizes each readable image series (selected channel, `t=0`, Z max-projected) into `output/normalized/<retina>/<image>.tif` plus a `.json` provenance sidecar without modifying `data/`.
   - Splits images larger than `tile_px` into overlapping `.tif` tiles under `output/tiles/<retina>/<image>/` using a derived margin (`derive_margin_px`) so boundary cells are segmented intact.
   - Runs Simple RGC on each tile individually, keeping only detections whose centroid falls inside that tile's half-open core, crops `output/counted/<retina>/<tile>.tif` to the core, writes per-cell local and parent coordinates to `output/rois/<retina>/<tile>_rois.csv`, and writes a downsampled parent overview `.jpg` for tiled images.
   - Folds `output/counts/tiles.csv` into one row per original image in `output/counts/auto_counts.csv` with exact summed counts, total `core_px`, `area_mm2`, and `cells_per_mm2`.
3. **Manual review** (Fiji: **Plugins › RGC › Review Counts**): opens core-cropped `.tif` fields under `output/counted/<retina>/`, writes `output/counts/tile_manual_counts.csv`, and updates each `.tif` overlay. `rbpms.counts()` and `rbpms.review_status()` fold completed tile reviews into `output/counts/manual_counts.csv`.
4. **Analysis** (notebook Step 3): calls `rbpms.counts(OUTPUT_FOLDER)` and writes `counts_per_image.csv`, `counts_per_eye.csv`, `counts_per_animal.csv`, and `results/figures/`.

## Outputs

| Artifact | Location | Purpose |
|---|---|---|
| Normalized TIFF + sidecar | `output/normalized/<retina>/<image>.tif` | Single-channel 2D calibrated copy of source |
| Padded tiles | `output/tiles/<retina>/<image>/<tile>.tif` | Smaller `.tif` segments with `TileSpec` metadata |
| Review TIFFs and JPEGs | `output/counted/<retina>/<tile>.tif` | Core-cropped overlays (plus `<image>.jpg` parent overview) |
| Per-cell ROIs | `output/rois/<retina>/<tile>_rois.csv` | Local and parent-image cell coordinates and contrast |
| Tile and image ledgers | `output/counts/tiles.csv`, `auto_counts.csv` | Per-tile rows folded to one unified row per image |
| Analysis tables and plots | `output/results/` | Final counts, densities, and figures |

## QC and verification
- In Step 1, check `output/counts/images.csv` for non-empty `problem` rows and check the overview `.jpg` (magenta outlines are counted, cyan outlines were rejected for low contrast).
- Automated tests use synthetic images only (`python -m unittest discover -s analysis/rbpms-count/tests -v` runs unit and ledger checks anywhere, and exercises full normalize, tile, count, resume, and simulated review in headless Fiji when Fiji is installed).
- Real `.czi`, `.lif`, and `.nd2` datasets on CRSP are validated separately against lab images because proprietary microscope binaries are not synthesized in CI.

## micro-SAM batch counting (experimental)
`microsam_count.ipynb` counts the same `data/<retina>/` images with [micro-SAM](https://github.com/computational-cell-analytics/micro-sam) (Segment Anything for Microscopy 2) instead of Fiji. It runs in its own conda environment (`environment-microsam.yml`, PyTorch included) and has no manual review step.

1. **Images** (`microsam_batch.survey`): reads TIFF headers with `tifffile` (other formats with `bioio`, or use the Fiji pipeline's `output/normalized/` TIFFs), and lists size, channels, `um_per_px` and planned tiles.
2. **Pilot tile** (`microsam_batch.pilot`): counts the tile with the most stain in one image and shows it, to tune `MIN_DIAMETER_UM` / `MAX_DIAMETER_UM`, `ENGINE` and `DOWNSAMPLE` before the batch.
3. **Batch** (`microsam_batch.run`, or `python scripts/microsam_batch.py run` on HPC3): tiles each image with the same `tiling.py` geometry as the Fiji pipeline (cores cover the image once; margin derived from `MAX_DIAMETER_UM`), contrast-stretches with per-image percentiles, segments each padded window with micro-SAM, and counts objects whose centroid is in the core, whose diameter is within the limits, and whose mean is at least `MIN_CONTRAST` times the local background (20th percentile of blocks ~3 cell diameters wide), which drops background speckle in dim regions. Each tile is appended to `counts/tiles.csv` as it finishes, so a run resumes where it stopped; changed settings require a new output folder.
4. **Results and QC**: one row per image in `counts/image_counts.csv` (density per tissue area and per image frame, only for calibrated images), per-retina and per-animal tables, an object-diameter histogram, flagged tiles (failures, counted cells touching the margin) and a tile gallery.
5. **Compare**: joins with the Fiji pipeline's `auto_counts.csv` and `manual_counts.csv` by retina and image, and plots micro-SAM against Simple RGC and reviewed counts.

| Artifact | Location | Purpose |
|---|---|---|
| Tile ledger, image counts | `output-microsam/<model>_<engine>/counts/tiles.csv`, `image_counts.csv` | resumable per-tile record, one row per image |
| Per-object table | `output-microsam/<model>_<engine>/cells/<retina>/<tile>.csv` | every segmented object, size, and why it was or was not counted |
| Labels and overlays | `labels/<retina>/<tile>.tif`, `overlays/<retina>/<tile>.jpg` | counted cells (core-cropped) for napari / Fiji, quick look |
| Results | `output-microsam/<model>_<engine>/results/` | per image, retina, animal; comparison with Fiji counts; figures |

Tests (`tests/test_microsam_batch.py`) use a stand-in segmenter on synthetic images, so CI needs numpy and tifffile only.

## Tracking log
The per-animal log is **not** stored in git (the repo is public). Keep it in a shared folder on CRSP and point the notebook at it with `RBPMS_TRACKING`. `update_log` compares whole counted images against source image series, never tile counts.

## History
Moved from `Gokoffski-Lab/rbpms-count`, code only. Whole-image tiling and non-TIFF normalization were integrated into the main pipeline on `rbpms-count/segment-tifs`.
