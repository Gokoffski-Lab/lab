# rbpms-count: automated RGC counting

> **Status:** ✅ active · **Owner:** @winstonaluk · **Language:** Python (micro-SAM, napari); retired Fiji pipeline ·
> **Runs on:** HPC3 (GPU) for counting; lab Macs and Windows PCs for review · **Docs:** [RBPMS counting](https://gokoffski-lab.github.io/lab/workflows/rbpms-count/)
>
> Part of the public lab monorepo (`analysis/rbpms-count/`). Moved from `Gokoffski-Lab/rbpms-count` (code only).
> That repo stays private because its history holds count data. **Images, results, review files and the tracking
> log are never uploaded** (see `.gitignore`).

Count retinal ganglion cells (RGCs) in RBPMS-stained retinal flat mounts with
[micro-SAM](https://github.com/computational-cell-analytics/micro-sam) (Segment Anything for Microscopy 2), and
correct its mistakes by hand, with points in Fiji or outlines in [napari](https://napari.org).

**Sampling first, full count later.** By default each retina is counted on **12 sampling fields**: 3 along each
petal of the clover, from the optic nerve head to the edge (central, mid, peripheral). Field size is a setting:
1 mm² (`FIELD_UM = 1000`) for pig retinas, 0.146 mm² (382 µm, one 20x field of the earlier counts) for rat. That is quick to count and quick to review, and gives a
density per retina and per region. The whole retina can be counted later with the same tools (`SAMPLING = "grid"`).

| Step | What happens | Where |
|---|---|---|
| **0. Mark the clovers** (sampling-fields runs) | on each image, drag a circle onto the optic nerve head and click each petal tip; the fields are previewed as you go | `scripts/mark_clover.py` |
| **1. Automatic count** | micro-SAM outlines every cell, either in the 12 sampling fields of each clover (`sampling = "fields"`, quick) or over the whole retina tile by tile (`"grid"`, 2048 px tiles: for final counts, and for retinas without a usable clover layout). Doubtful outlines are then redrawn one cell at a time. Cells of RGC size and brightness are counted; the rest are kept for review | `microsam_count.ipynb`, or HPC3 for big batches |
| **2. Check the fields** (sampling-fields runs) | one picture per retina shows the centre, petals and fields; move a wrong centre or petal by hand | notebook section 5b |
| **3. Review queue** | sampling-fields run: every field of whole retinas (50 per round), each with an arrow to the clover centre. Whole-retina run: small random fields of every kind (dense, sparse, doubtful, much background) from every retina | `scripts/review.py queue` / `scripts/review.py fields` |
| **4. Review** | **Fiji**: add or remove one point per cell (quickest, count only). **napari**: check the flagged outlines, redraw or split merged cells and add missed ones, then trace a few random cells by hand to check the areas | `scripts/review_fiji.groovy`, `scripts/review_napari.py` |
| **5. Counts and areas** | reviewed fields replace the automatic ones; density per field, region and retina; for a whole-retina run, the corrected count with a 95% range; the area of every reviewed cell | notebook sections 5b and 9, `scripts/review.py count` |
| **6. Better model** | outlines corrected in napari (not Fiji points) train a lab micro-SAM model, which is used only if it beats the current one on a retina it never saw | `scripts/finetune.py`, see [Sharing and improving the model](#sharing-and-improving-the-model) |

The corrected tiles are also the training data for a lab version of the model (section 5, not trained yet).
Every run folder has a `RUN.md`: its settings, counts and what was reviewed.
The old Fiji pipeline (`rbpms_count.ipynb`, Simple RGC counts reviewed in Fiji) is **retired**. It stays in this
folder, documented at the end of this page, so older counts can be reproduced.

---

## Set up once

**Reviewers, quickest:** install [Pixi](https://gokoffski-lab.github.io/lab/setup/pixi/), clone `Gokoffski-Lab/lab`,
and from the repo folder run `pixi run review <review folder> --reviewer <your initials>` (also `pixi run
mark-clover ...`). The `review` environment in the root `pixi.toml` has the same packages as
`environment-microsam.yml`. The conda route below works too.

1. Install [Miniforge](https://conda-forge.org/download/) if you do not have conda.
2. Get this repository (GitHub Desktop: **File > Clone repository**, `Gokoffski-Lab/lab`), and open a terminal in
   `analysis/rbpms-count`.
3. Create the environment: `conda env create -f environment-microsam.yml`
   (with an NVIDIA GPU, first uncomment the `pytorch` line in that file; see its comments). It holds micro-SAM,
   PyTorch, napari and the micro-SAM napari plugin. A reviewer's computer needs no GPU.
4. Make it a notebook kernel: `conda activate rbpms-microsam`, then
   `python -m ipykernel install --user --name rbpms-microsam`.

Already have the environment? Update it after pulling new code: `conda env update -f environment-microsam.yml`.

## 1. Automatic count

Open `microsam_count.ipynb` with the **rbpms-microsam** kernel, edit the Settings box and run the boxes from top to
bottom. Run the **pilot tile** box first and look at it: magenta outlines are counted, cyan ones were found but are
outside the size limits (`MIN_DIAMETER_UM`, `MAX_DIAMETER_UM`) or not bright enough against their local background
(`MIN_CONTRAST`, default 2.5; it removes the background speckle micro-SAM can outline in dim parts of a retina).
Then run the batch. It saves every tile as it goes, so you can stop and start again.

- Images: `data/<retina>/` folders. TIFFs are read directly; `.czi`, `.nd2` and `.lif` are read with `bioio`.
- Without a GPU it is slow (about 15 minutes per retina on an HPC3 V100, hours on a laptop). Run big batches on
  HPC3 with `analysis/hpc3/microsam-count/job.sbatch`, or
  `python scripts/microsam_batch.py run --data <images> --output <folder>`.
- Changing the model, engine, tile size or size limits needs a new `OUTPUT_FOLDER`; the batch refuses to mix tiles
  counted with different settings. Runs made before the review workflow (December 2026) saved only the counted
  cells, so they must be run again into a new folder before review.

### Marking the clovers (recommended for final counts)

```bash
python scripts/mark_clover.py data --field-um 1000 --who <your initials>
```

One napari window per image (all channels combined), in the same environment as napari review (on the Arch
laptop: `~/venvs/rgc-review/bin/python`):

- **magenta circle** = optic nerve head. Drag it onto the ONH and fit its size with the corner handles. The
  petals run from its rim and no field reaches into it.
- **yellow points** = petal tips, one per petal at the far edge of the tissue. Drag to move, + to add, Delete to
  remove. A wedge or a piece of a clover can have 1–3 petals.
- **yellow boxes** = the fields, redrawn whenever you move something (orange = less than 90% tissue).
- **Shift-S** saves and opens the next image; **Shift-R** goes back to the automatic layout.

The marks are saved to `data/clover_marks.csv`, which the batch uses by itself (copy it along with the images,
e.g. to HPC3). Retinas you have not marked get the automatic layout below.

### The sampling fields

The batch (with `SAMPLING = "fields"`, the default) finds each clover on a shrunk copy of the image:

1. **Tissue**: all channels combined. In a stitched scan, the black padding is never tissue, and inside the scan
   tissue is split from the slide at the lower of two Otsu levels (slide / dim / bright), so a dim part of a retina
   still counts; without padding, what is brighter than Otsu's threshold. The largest piece is the retina.
2. **Centre**: the centre of mass of the tissue, taken as the optic nerve head.
3. **Petals**: the 4 cuts are the 4 directions from the centre with the least tissue; each petal's axis is half way
   between two cuts. Petals are lettered **a-d clockwise from the one nearest 12 o'clock** in the image. If the
   cuts are not clear, the petals are put 90° apart where the tissue reaches furthest (layout `sectors`).
4. **Fields**: each petal, from the centre to its edge, is split into 3 equal parts; field 1 (central), 2 (mid) and 3
   (peripheral) sit in the middle of each part, at least one field width from the centre. A field over a tear or
   the edge (less than 90% tissue) slides along the petal, staying in its own third.

Check `fields/<retina>/<image>.jpg` (notebook section 5b) for every retina. To fix one, mark it with
`mark_clover.py`, or by hand copy its row from
`counts/clover_layout.csv` into a CSV of your own (columns `sample, image, centre_x, centre_y, onh_radius_um,
petal_angles, petal_tips`). Surest: give the ONH as `centre_x, centre_y` and the tip of each petal as `petal_tips`
(`x,y;x,y;x,y;x,y`, pixels, e.g. read off Fiji's status bar); the fields then run from the centre to each tip.
Or correct only the centre and/or the petal angles (degrees, 0 = up, 90 = right, separated by `;`). Run again
with `LAYOUT_FILE` (notebook) or `--layout` (terminal). Only that retina's fields are moved and recounted.

A piece of a clover (one wedge, no cuts) or a retina whose optic nerve head is not at its centre of mass needs a
hand layout: the automatic layout then says `sectors` (no cuts found), which is a guess. Mark the ONH and the petal
directions in the layout CSV.

Results: `counts/fields.csv` (where each field is), `counts/field_counts.csv` (cells and cells/mm² per field, and
after review the reviewed count), `counts/image_counts.csv` (per retina: cells in the 12 fields and their density).

**Doubtful outlines are corrected automatically.** micro-SAM's batch engine marks all cell-like pixels and floods
them from seeds, so it can join touching cells or spill into background. After that step, every outline that is
dented or over the size limit is asked for again with a click on that one cell (`scripts/refine.py`): merged cells
are split, ragged outlines redrawn, single smooth cells up to 42 µm are counted, and shapes that are nothing like a
cell are dropped. What it cannot settle is flagged in the `check` column and is cyan in the review. Set `refine=False`
(`--no-refine`) to turn it off. To add it to a finished run without segmenting again:

```bash
python scripts/microsam_batch.py run --data <images> --labels-from output-microsam/<old run> --output output-microsam/<new run>
```

**Compare with Imaris Spots**, if a retina was also counted there:
`python scripts/compare_imaris.py output-microsam/<run> <folder with .ims files>` matches spots and cells one to one
and writes `imaris/summary.csv`. Spots may cover part of a retina only. They are a second automatic method, not the truth.

## 2. Review queue

From a terminal where the images are (HPC3 or the computer that ran the batch):

```bash
python scripts/review.py fields output-microsam/<run> --fields 40 --images <retina> <retina>
```

A field is a 0.6 mm square. Fields are sorted by retina and by profile: density (dense, medium, sparse, no cells), and
whether many outlines were doubtful or much background was left out. One random field of every group comes first, then
more from the groups with most cells. Because the choice is random within a group, `review.py count` can correct the
whole retina from the fields (`counts/image_counts_estimated.csv`, with a 95% range). `--images` leaves out retinas
without stained cells; `--skip-reviewed-in <old run>` leaves out places already reviewed in another run.

Whole tiles (2 mm, up to 2,700 cells and over an hour) can still be queued with notebook section 8 or:

```bash
python scripts/review.py queue output-microsam/<run> --tiles 50
```

In a sampling-fields run `queue` takes **every field of whole retinas** (12 per retina, up to `--tiles` per round). In
a grid run it picks tiles across retinas, from sparse to dense, plus a few with nothing flagged. Either way (`fields`
or `queue`) the places are shuffled, named `T0001`, `T0002`, ... and what a reviewer needs is copied into
`output-microsam/<run>/review/`. **Only that `review/` folder needs to go to the reviewer's computer** (copy it with
the lab drive or `scp`). A new round is queued only when you run it again; tiles already queued are not picked twice.
If the batch ran on another computer, add `--data <images folder here>` so the images are found by name.

Expect a lot to review: on the first full retina (about 22,500 counted cells) micro-SAM found about 16,500 objects too
large to be one cell, but 87% of them were also too dim (polygons over background), so they are set aside. That
leaves about 2,200 clusters and 8,500 dim objects. Review a sample (50 tiles a round), not every object.

## 3a. Review in Fiji (points)

The quickest review when only the count matters, the same way counts were checked in Fiji before. Open
`scripts/review_fiji.groovy` in Fiji (**File > Open**, then **Run**), or copy it to
`Fiji.app/scripts/Plugins/RGC/Review_Fields.groovy` to get **Plugins > RGC > Review Fields**. Choose the
`review/` folder and type your initials. Each field opens with:

- a **white box**: the field. Only points inside it are counted.
- **yellow points**: the cells micro-SAM counted. Click to add a missed cell, Alt-click to remove a point, drag to move.
- **cyan crosses**: objects micro-SAM was unsure about (touching cells, dim objects). Put a point on each real cell.
- a **yellow arrow** towards the clover centre (ONH), with the distance in mm.

**Save and next** writes `review/points/<code>.csv` and a line in `review/fiji_log.csv`. Then run
`python scripts/review.py count output-microsam/<run>`.

## 3b. Review in napari (outlines)

```bash
conda activate rbpms-microsam
python scripts/review_napari.py output-microsam/<run> --reviewer <your initials>
```

(`<run>` can also be the copied `review/` folder.) Each tile has two parts.

**Count and outlines.** The `cells` layer is what gets counted and measured. It starts with micro-SAM's cells plus
the bright objects over the size limit, because on the first real retina most of those were one large RGC. **Cyan**
outlines are the ones to look at (large, ragged, or perhaps two cells); the rest are magenta. Only cells whose centre
is inside the white box count for this tile (in a sampling-fields run: the field). Dim objects and background are
hidden; tick their eye to see them. In a sampling-fields run a yellow line points to the clover centre (ONH),
labelled with the distance.

| Key | Does |
|---|---|
| **Shift-F** | go to the next cyan outline. If it is fine, just press it again |
| **Shift-R** | redraw the cell under the mouse with micro-SAM. For two merged cells, press it on one, then on the other. Also adds a missed cell |
| **Shift-D** | draw a cell by hand: click around it, double-click to finish (delete a wrong outline first) |
| **Shift-W** | split an outline at its brightness valleys |
| **Shift-X** | delete the cell |
| **Shift-A** | take a dim or background object (when shown) as a cell |
| **Shift-Z** | undo (last 15 changes) |
| **Shift-N** | save and go on |

Shift-R takes about 3 seconds in a new place without a GPU, 1 second close by. Always look at the result: in a test
on 7 real merged pairs it separated 6 into two cells, and it is unreliable on dim objects and vessels.

**Area check.** Then 15 random cells of the tile, or 4 of a small field (`--check <n>`; 0 = none), are shown without their outline. Draw around
the cell with the yellow dot, at the edge you see, and press **Shift-N**; **Shift-J** = can't judge, **Shift-X** = draw
again, **Shift-Z** = back one. On another day, or with a second person, trace 30 of them again with `--repeat-check`:
this shows how much hand tracing itself varies.

Each save writes `review/corrected/<code>.tif` (one value per cell, opens in napari, Fiji or QuPath), a table of its
cells, and a line in `review/log.csv`. Closing the window keeps every saved tile and trace; the next start goes on
from there. Open a tile again with `--code T0007`. `--no-sam` starts without micro-SAM.

If napari cannot open a window at all ("Failed to create context", "Could not initialize GLX"), the computer's
OpenGL does not work with the conda environment's Qt. This happens on some Linux desktops (Wayland). A separate
pip environment with napari's own Qt works there (tested on Arch Linux, Hyprland, AMD graphics; about 3 GB):

```bash
python -m venv ~/venvs/rgc-review
~/venvs/rgc-review/bin/pip install "napari[pyqt6]" tifffile scikit-image scipy magicgui setuptools wheel
~/venvs/rgc-review/bin/pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
SAM2_BUILD_CUDA=0 ~/venvs/rgc-review/bin/pip install --no-build-isolation sam2
~/venvs/rgc-review/bin/pip install micro_sam
QT_QPA_PLATFORM=wayland ~/venvs/rgc-review/bin/python scripts/review_napari.py <run> --reviewer <initials>
```

Otherwise review on a lab Mac or Windows PC, or on an HPC3 Open OnDemand desktop.

### Several reviewers

Queue the rounds in one place (the run folder on CRSP) and give each reviewer a copy of `review/` and a round:

```bash
python scripts/review_napari.py <copy of review> --reviewer AB --round 2      # reviewer AB does round 2 only
python scripts/review.py merge <run> <AB's review copy> <CD's review copy>     # back in the run, when they return them
python scripts/review.py count <run>
```

`merge` brings in the corrected tiles, log lines and hand traces; a tile reviewed by two people keeps the newer save,
and every log line is kept. Do not let two people save into the same `review/` folder over the network at once.
A copy of `review/` carries the run's settings (`review/run.json`), so Shift-R uses the run's model when
`RBPMS_MODELS` is set on the reviewer's computer, and micro-SAM's own model otherwise.

### Where a review stands, and tiles to leave out

Run this before handing a folder over, when it comes back, and before training. It only reads:

```bash
python scripts/review.py status output-microsam/<run> [<other run> ...] [--training <training folder>]
```

It prints, per round and per image, what is queued, reviewed, skipped and still open (with the open codes), the
cells in the reviewed tiles, who reviewed, and a **Check** list:

- a tile saved too quickly for its size (under 0.1 s per cell, 50 cells or more), or with objects left undecided:
  open it again (`review_napari.py <run> --reviewer <initials> --code T0024`) or skip it;
- an image counted at under a quarter of the run's median density: look at its staining and colour channel before
  anyone reviews it;
- with `--training`: reviewed tiles not triaged yet, and odd outlines in `traces.csv` without a decision.

To take tiles out of the round (failed staining, torn tissue, a review you do not trust):

```bash
python scripts/review.py skip output-microsam/<run> --images "MIP_West L6" --why "no RBPMS stain on any channel" --reviewer WL
python scripts/review.py skip output-microsam/<run> T0024 --why "saved before it was checked" --reviewer WL
python scripts/review.py skip output-microsam/<run> T0024 --undo                      # put it back
```

Skipped tiles are listed with the reason in `review/skip.csv`, which travels with the folder. napari and Fiji do not
offer them (napari opens one with `--code`, and says it is skipped), `count` leaves them out, and `finetune.py` never
trains on them, even if they were saved. A skip made on a reviewer's copy comes back with `merge`; an `--undo` on a
copy does not, so undo in the run itself.

## 4. Counts

Notebook section 9, or `python scripts/review.py count output-microsam/<run>`:

- `review/reviewed_tiles.csv`: per reviewed tile or field, micro-SAM's count and yours, cells matched, removed and
  added, precision and recall of micro-SAM, and the tool (fiji or napari; if a field was reviewed in both, the
  newer review counts).
- `counts/field_counts.csv` (fields runs): the reviewed count and density of each reviewed field.
- `counts/image_counts_estimated.csv` (whole-retina runs reviewed with `review.py fields`): each retina's corrected
  count estimated from the random fields, with a 95% range.
- `review/cell_areas.csv`: area and diameter of every reviewed cell; `origin` says whether the outline is micro-SAM's
  batch outline (`auto`) or was changed in review (`edited`).
- `review/area_agreement.csv` and `.png`: outlines against your hand traces (mean difference, 95% limits, overlap).
- `counts/image_counts_reviewed.csv`: per image, with each reviewed tile's corrected count in place of the
  automatic one.
- A whole-retina label image for viewing: `python scripts/review.py stitch output-microsam/<run> <retina> <image>`
  (large: about 4 bytes per pixel; run it on HPC3).

### Tracking which retinas are done

Each run's `RUN.md` says where that run stands, and `python scripts/run_card.py output-microsam/* --index RUNS.md`
puts all runs in one table. To see where every **retina** stands across runs, update the tracking log:

```bash
python scripts/rbpms.py log --runs output-microsam            # or the runs folder on CRSP
```

It writes `tracking/STATUS.md` and `tracking/status.csv` (see "Tracking which animals are done" below for the animal
list and `RBPMS_TRACKING`). A retina with a micro-SAM run gets its stage from that run: counting, counted (review not
queued or not started), reviewing (tiles reviewed of tiles queued), reviewed (run `review.py count`), done. When a
retina is in several runs, the run with the most reviewed tiles is shown. Without `--runs` the log reads `output/`,
`output-microsam/` and the folders in the environment variable `RBPMS_MICROSAM_RUNS`. Retinas without a micro-SAM run
keep the Fiji pipeline's stages. Like the runs themselves, the tracking folder never goes to GitHub.

## 5. Fine-tune micro-SAM on the corrections

Needs reviewed fields from at least two retinas, one of them never shown to the model. `<training>` is a folder of your
choice outside the repo.

```bash
python scripts/finetune.py triage <training> <run> [<run> ...]
python scripts/finetune.py export <training> --hold-out <held-out>
sbatch -A "$LAB_GPU_ACCOUNT" analysis/hpc3/microsam-count/finetune.sbatch <training> rgc-1       # on HPC3
python scripts/models.py release <training>/checkpoints/rgc-1 --version rgc-v2 --note "rounds 1-3"   # into the shared folder
CHECKPOINT=rgc-v2 SAMPLING=grid sbatch -A "$LAB_GPU_ACCOUNT" analysis/hpc3/microsam-count/job.sbatch <images> <new run>
python scripts/finetune.py score <new run> --truth <reviewed run> --images <held-out>
python scripts/models.py promote rgc-v2 --by <initials> --why "<held-out>: precision a -> b, recall c -> d, area ratio e -> f"
```

1. **Triage** lists every outline you drew, redrew or split in `traces.csv`. Outlines unlike one RGC (under 8 or over
   42 µm, ragged, dim, in pieces, unlike your hand trace) are marked `check` and shown in `check_*.png`. Type `use` or
   `skip` in the `decision` column; an empty cell follows the suggestion, and `check` then counts as `skip`.
2. **Export** writes 512 px crops with all their cells, as micro-SAM's `sam_finetuning` notebook needs. A skipped
   outline drops its whole crop: deleting only the outline would teach the model that the cell is background.
   `export.json` and `traces.csv` hold paths of this computer, so triage and export where the reviewed runs are.
3. **Train** updates the part that finds cells and the part that answers clicks together (`train_joint_sam2`; the
   notebook trains them apart, which gives two files). One file then works for the batch run, the redrawing and napari.
4. **Score** compares a run with the reviewed tiles. Use the new model only if it beats the current one, both with
   `refine`, on the held-out retina.

The hand traces of the area check are single cells, so they cannot train the cell finder. They stay a test of area.
Fiji reviews save points, not outlines, so they correct counts but cannot train the model either.

### Sharing and improving the model

Models are not kept in this repository (it is public, and a model file is 0.2 to 1.5 GB). They live in one shared
**models folder** on lab storage (CRSP), which everyone points `RBPMS_MODELS` at:

```bash
export RBPMS_MODELS=<CRSP lab share>/rbpms-count/models     # once, in ~/.bashrc (and on HPC3)
python scripts/models.py list                              # * marks the current one
```

`--checkpoint rgc-v2` (or `current`) then works in the batch run, the notebook's `CHECKPOINT`, HPC3's `CHECKPOINT=` and
`review_napari.py`. A run records the version, the file and its checksum in `counts/run.json` and `RUN.md`, never the
word `current`, so a later promotion never mixes two models in one run. `release` keeps only the weights micro-SAM needs
(half the training file), with the model's training card. A version is never replaced; train again under a new name.

Each round of improvement:

1. Count with the current model (`CHECKPOINT=current`), and queue review fields in that run.
2. Reviewers correct the fields in napari (several at once: see [Several reviewers](#several-reviewers)).
3. `triage` every reviewed run so far into one training folder on CRSP, decide the flagged outlines, `export`, `train`.
4. `release` it as the next version, count the held-out retina with it, `score` it next to the current model.
5. `promote` it only if it is better there; `--why` keeps the scores in `promotions.csv`. Otherwise keep the current one.

Keep the **same held-out retina** for every version so the scores compare, and never review it for training. When
more retinas are reviewed, hold out a second one as well. Full procedure: [MODELS.md](MODELS.md).

## What you get

| In `output-microsam/<run>/` | What it is |
|---|---|
| `RUN.md` | settings, counts and review of this run; text under "Notes" is kept. `python scripts/run_card.py <runs> --index RUNS.md` also makes one table of several runs |
| `counts/image_counts.csv` | automatic count per image (cells, tissue area, cells/mm², objects to review); in a fields run, over the 12 fields |
| `counts/clover_layout.csv`, `counts/fields.csv`, `fields/<retina>/<image>.jpg` | fields runs: centre, petals and fields of each clover |
| `counts/field_counts.csv` | fields runs: cells and density per field, automatic and reviewed |
| `counts/tiles.csv` | one row per tile |
| `cells/<retina>/<tile>.csv` | every object: size, brightness, contrast and `status` (counted, review_cluster, review_dim, rejected_background, rejected_small, neighbour), `outline` (auto, redrawn, split, large), `check` (why to look at it) |
| `labels/<retina>/<tile>.tif` | every object of the padded tile as labels, numbered as in the CSV |
| `overlays/<retina>/<tile>.jpg` | the tile with counted cells in magenta and the rest in cyan |
| `results/` | tables per image, retina and animal, and figures |
| `review/queue.csv`, `images/`, `auto/` | the review rounds and their tiles |
| `review/points/`, `review/fiji_log.csv` | your corrections in Fiji (points: counts only, cannot train the model) |
| `review/corrected/`, `review/log.csv`, `review/area_check.csv` | your corrections and hand traces in napari |
| `review/cell_areas.csv`, `review/area_agreement.csv`, `.png` | cell areas, and how well they match the hand traces |
| `review/reviewed_tiles.csv`, `counts/image_counts_reviewed.csv` | agreement and counts after review |

---

## Saving your changes to GitHub

Images, `output-microsam/` (counts, labels, review folders, corrected tiles) and the tracking log are never
uploaded: `.gitignore` keeps them out. Only code and notebooks are shared, and the lab repository is **public**, so
never add images, counts, review logs or animal lists. Before committing, check that GitHub Desktop lists only
notebook or script changes. To share a change: **Branch > New branch**, commit with a short summary starting with
`rbpms-count:`, **Publish branch**, then **Create Pull Request**. Changes reach everyone after the pull request is
reviewed and merged. If you are unsure, ask first.

---

## Retired: the Fiji pipeline

Kept so that older counts can be reproduced; not used for new work. `rbpms_count.ipynb` ran Fiji with the Simple RGC
method and a manual review in Fiji.

Count retinal ganglion cells (RGCs) in retinal flat-mount images, check the counts by eye, and get tables and
figures of the results. Works on **Mac and Windows**.

You do not need to know how to program. Everything is run from one notebook, `rbpms_count.ipynb`, by clicking
through it from top to bottom. The work happens in three steps:

| Step | What happens | Where you do it |
|---|---|---|
| **1. Automated count** | Fiji counts the cells in every image and saves a copy with the counted cells outlined | the notebook |
| **2. Manual review** | You look at every image and fix the count: add cells that were missed, remove ones that are wrong | Fiji |
| **3. Analysis** | Spreadsheets (.csv) and figures of the counts per image, per eye and per animal | the notebook |

The counting uses the method of the Simple RGC plugin for Fiji
(Cross et al. 2021, *Journal of Open Research Software* 9:15; [github.com/sonjoonho/SimpleRGC](https://github.com/sonjoonho/SimpleRGC)).
You do not need to install that plugin.

### Before you start (one time only)

You need three free programs. Install them once; after that you only repeat "Every time" below.

#### 1. Fiji (image analysis)
1. Download Fiji from **[fiji.sc](https://fiji.sc)** for your computer (Mac or Windows).
2. Unzip it.
   - **Mac:** drag `Fiji.app` into your **Applications** folder.
   - **Windows:** move the `Fiji.app` folder (sometimes just called `Fiji`) into your **Documents** folder.
3. Open Fiji once to check it works, then close it.
   - **Mac:** if you see "Fiji cannot be opened because the developer cannot be verified", right-click (or Control-click)
     `Fiji.app`, choose **Open**, then **Open** again. You only need to do this once.
4. Add the lab's **update site**, so Fiji installs the review tool and keeps it up to date:
   1. In Fiji, choose **Help > Update...** and wait for it to finish checking.
   2. Click **Manage Update Sites**, then **Add Unlisted Site**.
   3. In the new row, type `RBPMS-Count` as the **Name** and `https://sites.imagej.net/Gokoffski-Lab/` as the
      **URL**, and make sure its box is ticked.
   4. Click **Apply and Close**, then **Apply Changes**. Restart Fiji when it asks.
   5. Check that **Plugins > RGC > Review Counts** is now in the menu.

   From then on, when a new version of the review tool is published, Fiji says updates are available when it
   starts (or run **Help > Update...**): click **Apply Changes** and restart Fiji.

The notebook looks for Fiji in those places. If you put it somewhere else, you can tell the notebook where it is.

#### 2. JupyterLab Desktop (runs the notebook)
1. Download **JupyterLab Desktop** from
   [github.com/jupyterlab/jupyterlab-desktop](https://github.com/jupyterlab/jupyterlab-desktop#installation)
   (scroll to "Installation" and pick the installer for your computer).
2. Install it like any other program. The first time it opens, let it install its Python environment if it asks.

If you already use Anaconda, Jupyter or VS Code, those work too.

**Conda users:** `conda env create -f environment.yml`, then pick the `rbpms-count` environment as the
notebook's kernel (VS Code: **Select Kernel** at the top right). See `environment.yml` if conda asks about Terms of Service.

#### 3. This project
Get a copy of this project on your computer. Either:
- **Simplest:** go to [github.com/Gokoffski-Lab/lab](https://github.com/Gokoffski-Lab/lab), click the green **Code**
  button, then **Download ZIP**. Unzip it somewhere easy to find, such as your Documents folder.
- **Better if you will get updates or share changes:** install **[GitHub Desktop](https://desktop.github.com)**,
  sign in, choose **File > Clone repository**, and pick `Gokoffski-Lab/lab`. To get updates later, click
  **Fetch origin**, then **Pull origin**.

This project is the folder `analysis/rbpms-count` inside the lab repository. It contains `rbpms_count.ipynb`,
a `data` folder and a `scripts` folder. Open **that** folder in JupyterLab (not the top of the lab repository).

---

### Every time

#### Put your images in the `data` folder
Make one folder per retina inside `data`, named after the retina, and put that retina's images in it:

```
rbpms-count/
  data/
    1001L/
      1001L_20x_a1.czi
      1001L_20x_a2.czi
      ...
    1001R/
      1001R_20x_a1.czi
      ...
```

- **Name each retina folder with the animal number and the eye**: `1001L` is animal 1001, left eye; `1001R` is
  the right eye. Extra text after it is fine (`1001L - XY`). The analysis uses these names to add up counts per animal.
- Image files can be `.czi`, `.lif`, `.nd2`, `.tif`, `.tiff`, `.btf`, `.oib`, `.oif`, `.oir`, `.lsm`, `.ims`, `.vsi`, `.ics`, `.zvi`, `.lei`, `.dv`, `.stk`, or `.nd`.
- Your images are never changed. The notebook inspects each file's format and metadata, normalizes non-TIFF images (and multi-channel or Z-stack images) into single-channel 2D `.tif` files under `output/normalized/`, and counts from those copies.
- Large `.tif` images wider or taller than `TILE_SIZE` (default `2048` px) are automatically split into overlapping `.tif` tiles under `output/tiles/`. Each tile is counted individually, and only cells whose centroid lies inside that tile's non-overlapping core are kept, so counts across all tiles sum to one exact total per original image without double-counting.
- Images can also stay where they are (for example on a shared drive): type that folder in the notebook's Settings box instead.

#### Open the notebook
1. Open **JupyterLab Desktop** and choose **Open Folder...** (or **File > Open Folder**). Select the `rbpms-count` folder.
2. In the file list on the left, double-click **`rbpms_count.ipynb`**.
3. If asked to choose a kernel, choose the default **Python 3** one.

#### Run it
The notebook is a list of boxes. Grey boxes contain code; the others are instructions.
**Click on a grey box and press Shift + Enter** to run it. Its result appears underneath. Go from top to bottom.
While a box runs, it shows `[*]` on its left.

1. **Settings box:** check the folder names, `TILE_SIZE`, and which animals to count (`COUNT_WHICH`).
2. **Set-up box:** it should print "Fiji found at: ...". If not, see "Something went wrong" below.
3. **Tracking log box:** shows which animals on the list are not mounted, waiting to be counted, or waiting for review
   (see "Tracking which animals are done").
4. **Inspect images box:** reads file headers without loading pixels and lists each image's detected format, size, pixel calibration, planned tile count, and any problem that would skip it.
5. **Step 1, automated count:** normalizes non-TIFFs to `.tif`, cuts large images into `.tif` tiles, counts each tile, and folds per-tile counts into one row per original image in `output/counts/auto_counts.csv`.
6. **Step 2, review:** review your images in Fiji (see below). Tiled images are reviewed tile by tile (cropped to each tile's core so no cell appears twice across tiles), and the notebook folds tile reviews back into one row per original image.
7. **Step 3, analysis:** run the remaining boxes. Your tables and figures are saved in `output/results`.
8. **Update the tracking log:** run the last box, then share the log (see "Tracking which animals are done").

You can close everything and come back later; nothing is lost. Tiles already counted are skipped on re-run,
and fields already reviewed stay reviewed.

---

### Step 2 in detail: reviewing in Fiji

1. Open Fiji. Choose **Plugins > RGC > Review Counts**.
   (If it is not in the menu, add the update site: see "Before you start", Fiji, step 4.)
2. When asked for a folder, choose the `output` folder inside `rbpms-count`. Type your initials.
3. Each image opens with the counted cells outlined in **magenta** and a **yellow dot** on each one.
   **Cyan** outlines were found but left out as too dim; some of them may be real cells.
   Make it so that **every RGC has exactly one dot**:

| To | Do this |
|---|---|
| add a cell that was missed | click on it |
| remove a dot that is not a cell | **Windows:** hold **Alt** and click the dot. **Mac:** hold **Option** and click the dot |
| move a dot | drag it |
| zoom in / out | press **+** / **-** |
| move around when zoomed in | hold the space bar and drag |
| make the image brighter (display only) | **Image > Adjust > Brightness/Contrast** |

4. Click **Save and next**. **Skip this image** leaves it for later. **Stop reviewing** ends the session.
   Every image is saved as soon as you click Save, so you can stop at any time.

Your corrections are also saved onto the image itself (green dots). Opening a `.tif` from `output/counted` in Fiji
later shows exactly what was counted.

---

### What you get

Everything is in the `output` folder:

| File or folder | What it is |
|---|---|
| `normalized/<retina>/<image>.tif` | single-channel 2D `.tif` normalized from the original image, plus `.json` provenance |
| `tiles/<retina>/<image>/<tile>.tif` | padded `.tif` tiles for images larger than `TILE_SIZE` |
| `counted/<retina>/<tile>.tif` | core-cropped `.tif` with counted cells outlined; open it in Fiji |
| `counted/<retina>/<tile>.jpg` | a picture of the same, for a quick look (`<image>.jpg` shows the full tiled overview) |
| `rois/<retina>/<tile>_rois.csv` | per-cell measurements with both local tile and parent image coordinates |
| `counts/images.csv` | survey of input files: detected format, dimensions, pixel size, problems |
| `counts/plan.json` | tile grid and core/margin plan used for the run |
| `counts/tiles.csv` | per-tile automated counts, core bounds, and core pixel areas |
| `counts/auto_counts.csv` | one row per original image (summed across tiles) |
| `counts/tile_manual_counts.csv` | per-tile review rows saved by Fiji's review tool |
| `counts/manual_counts.csv` | one reviewed row per original image (folded once all tiles are reviewed) |
| `results/counts_per_image.csv` | one row per image: automated count, removed, added, final count, `area_mm2`, `cells_per_mm2` |
| `results/counts_per_eye.csv` | total count for each retina, and the mean per image |
| `results/counts_per_animal.csv` | left eye, right eye and both together for each animal |
| `results/figures/` | figures of the counts per image, per animal, and automated vs reviewed |

The .csv files open in Excel, Numbers or Google Sheets.

**About totals and densities:** a retina total is the sum over that retina's original images, and each image total is the exact sum over its non-overlapping tile cores. `area_mm2` and `cells_per_mm2` in `counts/auto_counts.csv` and `results/counts_per_image.csv` are computed from each image's calibrated pixel size (`um_per_px`) and total core pixel area (`core_px`). If an image lacks valid microscope calibration (including plain 72-dpi TIFFs), those columns remain blank rather than guessing `0.146 mm²`.

The notebook also warns you about folder names it cannot read (no animal number, or no L/R), files that look like
copies (`... (2).czi`), and an eye that appears in two folders.

---

### Tracking which animals are done

The tracking log lives in the `tracking` folder. **It is never uploaded to GitHub**, because the lab repository is public
and the log lists animal numbers. To start, copy `tracking/animals.example.csv` to `tracking/animals.csv`.

| File | Who changes it | What it is |
|---|---|---|
| `tracking/animals.csv` | **you** | the animals to process: animal number, eyes (`L R`), priority (for example `today`), date requested, notes |
| `tracking/STATUS.md` | the notebook | where every retina stands; GitHub shows it as a readable table |
| `tracking/status.csv` | the notebook | the same as a spreadsheet, including retinas that are not on the list |

**To add animals,** open `tracking/animals.csv` in Excel (or Numbers or Google Sheets), add one row per animal, and save
it as CSV. Use the priority to mark what is urgent; in the notebook's Settings, `COUNT_WHICH = "today"` then counts
only the animals marked `today`.

**To update the log,** run the "Tracking log" box near the top of the notebook, or the last box at the bottom.
It looks at the images folder and the results and gives each retina (animal + eye) one of these stages.
The log shows left eyes only while `LOG_EYES = "L"` in the notebook's Settings; set it to `"L R"` to show both eyes.
Folders whose name has no L or R (for example `1003`) are always shown, with eye `?`.

| Stage | Meaning |
|---|---|
| not mounted (no images) | no images of this eye in the images folder yet |
| imaged, not counted | images are there; run step 1 |
| counting | some images counted; run step 1 again |
| counted, review not started | step 1 done; review in Fiji (step 2) |
| reviewing | some images reviewed |
| reviewed, run step 3 | all images reviewed; run step 3 |
| done | reviewed and included in the results |

**To share the log,** keep the tracking folder somewhere everyone can reach, such as the lab's CRSP share, and
point the notebook at it: set the environment variable `RBPMS_TRACKING` to that folder before opening JupyterLab
(or, in the notebook's first box, `import os; os.environ["RBPMS_TRACKING"] = r"<path to shared tracking folder>"`).
Everyone who uses the same folder sees the same log.

Note that the stages describe the images and results on the computer that updated the log.

---

### Changing the settings

The counting settings are in the notebook's Settings box. They were chosen for **20x widefield images at
0.227 micrometres per pixel**. If your images were taken differently (another objective, camera or stain), check the
example image after step 1 before reviewing everything:

- **Most real cells are cyan (left out):** the brightness filter is too strict for these images. Lower `min_contrast`
  (for example to `1.05`), or set it to `1.0` to switch it off.
- **Outlines on empty background:** raise `min_contrast` a little.
- **Cells cut into pieces, or neighbouring cells joined:** change `radius` and `sigma`; ask for help if unsure.
- **Wrong colour channel counted:** change `channel`.

To count images again with new settings, choose a new `OUTPUT_FOLDER` (or delete the `output` folder) and run step 1 again.
Counting again after reviewing means the review has to be done again, so settle the settings first.

---

### Something went wrong?

| Problem | What to do |
|---|---|
| "Could not find Fiji" | In the Settings box, set `FIJI_FOLDER` to where Fiji is, e.g. `"/Applications/Fiji.app"` (Mac) or `r"C:\Users\yourname\Documents\Fiji.app"` (Windows). Run the Settings and Set-up boxes again. |
| Mac: a message that "java" cannot be opened | Open Fiji once with right-click > **Open** (see "Before you start"), then run the box again. If it still appears, go to **System Settings > Privacy & Security** and click **Open Anyway**. |
| "The images folder does not exist" | Check `DATA_FOLDER` in the Settings box. Images must be inside folders, one per retina. |
| "No module named ..." | Run the Set-up box again; it installs what is missing. |
| Plugins > RGC > Review Counts is missing | Add the update site ("Before you start", Fiji, step 4) and restart Fiji. Without internet, run the "install review tool" box in step 2 instead, then quit and restart Fiji. |
| Fiji's updater lists `Review_Counts.groovy` as "locally modified" | It was also installed by the notebook's box. In the updater, click that row, set its action to **Update It** (or **Install**), then **Apply Changes**. |
| Fiji stopped with an error in step 1 | Read the lines above the error. Often it is a damaged image file; move it out of the `data` folder and run again. |
| The notebook seems stuck | Check whether the box shows `[*]` (still running). Large batches take a while: about 1 minute per 40 images. |

---

### Publishing a new version of the review tool (update site maintainers)

The review tool is `scripts/review_counts.groovy` in this project. The update site
`https://sites.imagej.net/Gokoffski-Lab/` gives it to everyone's Fiji as `scripts/Plugins/RGC/Review_Counts.groovy`.
Only people with the site's upload account can publish. After changing the script on `main`:

1. Copy the new version into your own Fiji: run the notebook's "install review tool" box (or
   `python scripts/rbpms.py install-review-tool`).
2. In Fiji, choose **Help > Update...**, click **Advanced mode**, and choose **View locally modified files only**
   (the first time ever: **View local-only files**).
3. Select `scripts/Plugins/RGC/Review_Counts.groovy`, right-click it, and choose **Upload to Gokoffski-Lab**.
   Upload only this file.
4. Click **Apply Changes (upload)** and type the upload account's password when asked.
5. Check: choose **View files of the 'Gokoffski-Lab' site**; the file should be listed as up to date.

**One-time setup for a maintainer's Fiji:** in **Help > Update... > Manage Update Sites**, find the site's row and type
`webdav:` followed by the upload user name in its **Host** column, then **Apply and Close**.
The site and upload account were requested on the
[Image.sc Forum update-site thread](https://forum.image.sc/t/requests-for-creating-imagej-update-sites/40051/); password
resets are requested there too. See [imagej.net/update-sites/setup](https://imagej.net/update-sites/setup) for details.

---

### For people who use the terminal

The notebook calls `scripts/rbpms.py`, which can also be run directly:

```bash
python scripts/rbpms.py inspect                        # inspect input formats, sizes, and tile counts
python scripts/rbpms.py count                          # step 1: normalize, tile, count, fold into auto_counts.csv
python scripts/rbpms.py count --data /path/to/images --tile-px 2048 --min-contrast 1.0
python scripts/rbpms.py tile --data /path/to/images    # write padded .tif tiles without counting
python scripts/rbpms.py count --priority today        # only animals marked "today" in tracking/animals.csv
python scripts/rbpms.py install-review-tool            # step 2 set-up
python scripts/rbpms.py status                         # step 2 progress
python scripts/rbpms.py log --data /path/to/images     # update tracking/STATUS.md
python scripts/rbpms.py log --eyes L                   # the same, left eyes only
```
## Tests

Run the automated test suite with fake inputs only (no real lab images):

```bash
python -m unittest discover -s tests -v
```

`test_microsam_batch.py` checks the micro-SAM batch (tiling, cells on tile borders, size and contrast limits,
statuses, resuming) and `test_review.py` the review queue, splitting, saving and counting after review. `test_fields_finetune.py` checks fields,
estimates, run pages and the training export. `test_models_merge.py` checks shared model versions (release, promote,
names pinned in runs; needs PyTorch) and merging reviews done on copies. `test_refine.py` checks the
automatic corrections and the Imaris comparison. All use a stand-in segmenter, so they need numpy, tifffile and scikit-image but not micro-SAM, PyTorch or napari.
`test_tiling.py` and `test_ledger.py` run in pure Python. `test_pipeline_fiji.py` runs the retired Fiji pipeline
in headless Fiji when Fiji is installed (set `RBPMS_TEST_FIJI=1` to fail if Fiji is missing).

```
microsam_count.ipynb           the notebook: count, review queue, counts after review
scripts/microsam_batch.py      micro-SAM batch run: read planes, tile, segment, classify, fold
scripts/refine.py              automatic correction of doubtful outlines
scripts/compare_imaris.py      a run against Imaris Spots
scripts/run_card.py            RUN.md for every run, and a table of runs
scripts/finetune.py            triage, training crops, training, scoring of a lab model
scripts/models.py              the shared models folder: release, promote, version names (see MODELS.md)
scripts/review.py              review queue, edits, corrected-tile counts, agreement, stitching
scripts/review_napari.py       the napari review window
scripts/review_fiji.groovy     the Fiji point review (sampling-fields runs)
scripts/clover.py              clover centre, petals and sampling fields
scripts/mark_clover.py         mark the clovers by hand in napari
scripts/tiling.py              tile grid geometry, core partition (shared with the Fiji pipeline)
environment-microsam.yml       the conda environment (micro-SAM, napari)
tests/                         unit tests and synthetic end-to-end tests
data/                          your images (not uploaded to GitHub)
output-microsam/               counts, labels, review files (not uploaded)

retired Fiji pipeline:
rbpms_count.ipynb              the Fiji notebook (inspect, steps 1, 2 and 3)
scripts/rbpms.py               finds Fiji, surveys inputs, runs counts, folds ledgers
scripts/count_rgc.groovy       Bio-Formats inspection/normalization and SimpleRGC tile counting
scripts/review_counts.groovy   the Fiji review tool
environment.yml                its environment
tracking/                      the tracking log (animals.csv, STATUS.md, status.csv)
output/                        its normalized TIFFs, tiles, ROIs, counts, and results (not uploaded)
```
