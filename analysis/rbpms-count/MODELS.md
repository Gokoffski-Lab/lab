# Lab micro-SAM models for RGC counting: how they are shared and improved

micro-SAM's own `hvit_b_cells` model finds most RBPMS-stained RGCs, but it was not trained on them. Every outline a
reviewer corrects in napari is a training example. This page says how those corrections become a better lab model,
how the model reaches everyone, and how to tell whether a new version really is better.

Nothing here goes into the repository except code and this procedure: it is **public**. Images, review folders,
training crops, models and scores stay on lab storage.

## Where things live

| What | Where | Who writes it |
|---|---|---|
| code | this repository (`analysis/rbpms-count`) | pull requests |
| images (TIFF per retina) | CRSP lab share, `rbpms-count/data/` | whoever images |
| runs (`output-microsam/<run>/`, with `review/`) | CRSP, `rbpms-count/runs/` | batch runs (HPC3 or a workstation) |
| training folder (`traces.csv`, crops) | CRSP, `rbpms-count/training/` | the model keeper |
| models | CRSP, `rbpms-count/models/` = `RBPMS_MODELS` | the model keeper, with `models.py` |

The models folder:

```
models/
  models.csv          every released version: date, base model, checksum, retinas it learned from, held-out retina
  promotions.csv      when each version became current, who decided, and the scores that decided it
  CURRENT             the version to use now
  rgc-v1/model.pt     weights (model + decoder; no optimizer state)
  rgc-v1/MODEL.md     training card; paste the score here before promoting
  rgc-v1/training.json  exactly what it was trained on
```

Set it once on every computer that counts or reviews, and on HPC3 (where `sbatch` passes it to the job):

```bash
export RBPMS_MODELS=<CRSP lab share>/rbpms-count/models
```

CRSP mounted on a laptop is slow for large files: the first use of a model reads it once. To work offline, copy the
version's folder (`rgc-v2/`) and point `RBPMS_MODELS` at a local folder holding it and `models.csv`.

## Using a model

Any of these accept a version name, `current`, or a file path:

```bash
python scripts/microsam_batch.py run --data <images> --output <run> --checkpoint current
CHECKPOINT=current SAMPLING=grid sbatch -A "$LAB_GPU_ACCOUNT" analysis/hpc3/microsam-count/job.sbatch <images> <run>
python scripts/review_napari.py <run> --reviewer AB          # Shift-R uses the run's own model by default
```

A run stores the pinned version (`rgc-v2`, never `current`), the file and its SHA-256 in `counts/run.json`. A run
refuses to mix tiles counted with different models: count with a new model into a **new** run folder. Corrected
outlines do not depend on the model that proposed them, so reviews from every run train the next version.

## One round of improvement

The **model keeper** (one person at a time) runs this. Everyone else counts and reviews.

1. **Count** new retinas with `current`, whole retina (`SAMPLING=grid`), into a new run on CRSP.
2. **Queue** review fields there: `python scripts/review.py fields <run> --fields 40 --images <retinas>`.
   Leave out the held-out retina (below) and retinas without stained cells.
3. **Review.** Each reviewer copies `review/`, reviews their round (`--round N`) in napari and gives it back;
   `python scripts/review.py merge <run> <copies...>` brings them in. Fiji point reviews correct counts but cannot train.
4. **Triage** all reviewed runs so far into the training folder:
   `python scripts/finetune.py triage <training> <run1> <run2> ...`. Look at `check_*.png` and type `use` or `skip`
   in `traces.csv` (decisions are kept when triage runs again).
   Then `python scripts/review.py status <run1> <run2> ... --training <training>` must show no tile left to triage,
   no outline without a decision, and no quick or undecided save; skip a tile you do not trust
   (`review.py skip <run> <code> --why ...`) rather than training on it.
5. **Export** with the held-out retina left out: `python scripts/finetune.py export <training> --hold-out <held-out>`.
   It needs reviewed fields from at least two retinas.
6. **Train** on HPC3: `sbatch -A "$LAB_GPU_ACCOUNT" analysis/hpc3/microsam-count/finetune.sbatch <training> rgc-v3`.
   Start from micro-SAM's model each time (`MODEL=hvit_b_cells`, the default) on all corrections so far. That is
   easier to compare and reproduce than training on top of the last version.
7. **Release**: `python scripts/models.py release <training>/checkpoints/rgc-v3 --version rgc-v3 --note "rounds 1-3"`.
8. **Score** on the held-out retina: count it with `rgc-v3` into a new run, then
   `python scripts/finetune.py score <that run> --truth <reviewed run of the held-out retina> --images <held-out>`. Do the same
   for the current model if its score is not already in `promotions.csv`.
9. **Promote** only if it is better: precision and recall not lower, area ratio to the hand traces closer to 1:
   `python scripts/models.py promote rgc-v3 --by <initials> --why "<held-out>: precision a -> b, recall c -> d, area ratio e -> f"`.
   Paste the score into `rgc-v3/MODEL.md`. If it is not better, leave `CURRENT` alone. The release stays for the record.
10. **Recount** the retinas whose final numbers matter with the new current model, and review a smaller round on them
    (`review.py fields ... --fields 20`): fewer corrections each round is the sign the loop is working.

### The held-out retina

Choose one well-stained retina that is **never** used for training. Review fields of it once, in its own
run, as the answer key, and keep it fixed so every version is scored on the same cells. Scores on retinas the model
was trained on look better than they are. When several animals are reviewed, hold out one more from a different
animal or imaging session.

### What to watch

- **Drift towards one reviewer.** If one person does most corrections, the model learns their idea of a cell edge.
  Have a second reviewer redo a few fields (`--repeat-check` for areas). Look at `area_agreement.png` per reviewer.
- **Retinas unlike the training ones** (other stain quality, objective, pixel size): review a small round before
  trusting the count, even with the current model.
- **A new micro-SAM release** changes the base model: retrain from it under a new version name, score, then decide.

## Sharing outside the lab

The models folder is for the lab. For a paper, publish the promoted version with its training card, for example in
the BioImage Model Zoo (`micro_sam.v2.bioimageio` can export it) or on Zenodo, and cite its version name and checksum
in the methods. Ask the PI before publishing a model: it was trained on unpublished images.
