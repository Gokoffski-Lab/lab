# rgc-skel

Automated RGC dendrite skeletons from confocal stacks, with no manual tracing.

```
raw stack ──► foreground mask ──► kimimaro skeleton ──► Cellpose somata contracted to soma nodes
                                                         │
                         one SWC per soma ◄── E-Cut (retina GOF prior) splits shared arbors
                                │
                      navis: prune, reroot, 3D Sholl, morphometry, QC figure
```

## Install

```bash
conda create -n rgcskel python=3.11 -y && conda activate rgcskel
pip install -e ".[ims,test]"          # add [cellpose] to segment somata here too
pytest -q tests/                      # ~30 s synthetic end-to-end test
```

`pulp<3` is pinned on purpose: E-Cut 0.2 calls `LpVariable` with positional bounds, which PuLP 3+ rejects.

## Inputs per field of view

| File | Required | Notes |
|---|---|---|
| `<name>.tif` or `<name>.ims` | yes | 3D stack, ZYX; set `input.channel` for multi-channel files (e.g. RFP = 2) |
| `<name>_somas.tif` | yes | Cellpose 3D label image, same shape; every label = one soma |
| `<name>_probmap.tif` | no | ilastik / nnU-Net dendrite probability; use with `foreground.method: probability` |

All somata in a connected arbor compete in E-Cut. `somata.select` (or `--select 3,7`) only
limits which cells are measured and reported.

## Run

```bash
rgcskel run data/field01.tif -c my.yaml -o results/          # one image
rgcskel run data/ -c my.yaml -o results/                     # every image in a folder
rgcskel run data/ -c my.yaml -o results/ --index $SLURM_ARRAY_TASK_ID   # HPC3 array
```

Minimal `my.yaml`:

```yaml
voxel_size_um: [0.16, 0.16, 0.5]   # x, y, z from the acquisition
input:
  channel: 2                       # RFP
```

## Whole fields (big `.ims` files, HPC3)

```bash
rgcskel convert big.ims fields/f01 -c configs/field_rfp.yaml   # -> fields/f01/field.zarr
rgcskel somata  fields/f01 -c configs/field_rfp.yaml -j 2      # somas.csv (classical detector, no Cellpose)
rgcskel tasks   fields/f01 -c configs/field_rfp.yaml           # tasks.csv: box of +-150 um per soma
rgcskel run-task fields/f01 -c configs/field_rfp.yaml --task 0 # one soma (a SLURM array element)
rgcskel collect fields/f01                                     # fields/f01/summary/
```

On HPC3 one command chains all of it: [`analysis/hpc3/rgc-skel/`](../../hpc3/rgc-skel/README.md).
Each task measures only its own soma; the other somata in its box compete in E-Cut. The `field:`
section of `default.yaml` lists every setting. `scripts/prep_crop.py` cuts single test crops with the
same soma detector (`rgcskel/somadetect.py`).

## Outputs (`results/<image stem>/`)

| File | Content |
|---|---|
| `cells/soma_<label>.swc` | one tree per selected soma, um, soma = node 1 |
| `cluster_<k>.swc` | the unsplit skeleton of each multi-soma cluster |
| `sholl.csv` | radius_um, intersections, soma |
| `morphometry.csv` | cable length, branch points, tips, radial extent, XY field area, Sholl max / critical radius / AUC, border flag |
| `foreground.tif` | the binary mask that was skeletonized |
| `qc.png` | XY max projection with each cell's skeleton coloured by soma, plus Sholl curves |
| `run.json` | config, thresholds, flags, package versions |

## What was changed from the upstream tools, and why

1. **kimimaro soma mode is off.** It assumes one soma per object and, with several somata in one
   arbor cluster, drew 130+ false edges up to 67 um long. Cellpose somata are used instead:
   skeleton vertices inside a soma label are merged into one soma node.
2. **E-Cut adjacency is replaced** (`contact_adjacency`). Upstream treats any node pair closer than
   the threshold as a possible link except parent/child, so at kimimaro's ~1-voxel node spacing
   every node became a fragment end (150 s, nonsense trees). Pairs now count only if they are close
   in space but more than 4x that distance apart along the tree.
3. **E-Cut cost formula fixed** (`assign.fix_cost_formula`). Upstream `angle * w * + radius * w`
   multiplies the angle and radius terms; the sum is used here.
4. **GOF prior pinned to retina** (`assign.gof_region`). Upstream's metric silently reloads mouse
   neocortex.
5. **Per-cell trees are rebuilt from the original skeleton edges.** E-Cut only decides ownership;
   gap bridges are used only to attach pieces the skeleton cannot reach.

## Synthetic benchmark (3 RGCs, 2 with overlapping arbors, 0.3 x 0.3 x 0.6 um voxels)

| Assignment | Recall | Purity | Sholl MAE (intersections) | Cable vs truth |
|---|---|---|---|---|
| E-Cut, fixed cost, retina prior (default) | 0.89 | 0.91 | 1.1 | +1 to +33 % |
| E-Cut, upstream cost | 0.84 | 0.88 | 1.4 | |
| Geodesic nearest soma (`assign.baseline: true`) | 0.81 | 0.78 | 1.7 | |

Recall = share of true dendrite within 1.5 um of the cell's skeleton; purity = share of the
skeleton that belongs to the right cell. Synthetic data only: retune `foreground.noise_k`,
`skeleton.const` and `measure.prune_twigs_um` on real stacks against a few hand-checked cells
(`tests/evaluate.py` scores any SWC ground truth).

## Tuning cheatsheet

| Symptom in `qc.png` | Change |
|---|---|
| Faint distal dendrites missing | lower `foreground.noise_k` (4 -> 3), or use a probability map |
| Many short spurs | raise `measure.prune_twigs_um`, or `skeleton.const` (1 -> 2-3) |
| Cable length inflated | `skeleton.const: 3` (closer cable, ~10 points lower recall on synthetic data) |
| Neighbouring cells merged into one | check both somata are in `_somas.tif`; lower `assign.adjacency_um` |
| Soma flagged "skeleton does not reach soma" | soma label too small / offset; check Cellpose output |
