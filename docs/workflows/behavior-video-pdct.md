# Behavior video: PDCT (Pole Descent Cliff Task)

**Owner:** Winston · **Projects:** Amblyopia – Rats (PDCT), mTOR/Rheb (VCA, same pipeline) ·
**Code:** [`acquisition/behavior-video/`](https://github.com/Gokoffski-Lab/lab/tree/main/acquisition/behavior-video) (GUI) ·
[`analysis/behavior-video/`](https://github.com/Gokoffski-Lab/lab/tree/main/analysis/behavior-video) (DeepLabCut pipeline)

## What it produces
Trial videos with metadata attached at the time they're written (acquisition GUI). The analysis pipeline
then turns them into `y(t)`, the animal's vertical position on the pole over time. Descent time and
height-resolved velocity come from `y(t)`.

## Parts
| Part | Runs on | Notes |
|---|---|---|
| `acquisition/behavior-video/` | Acquisition PC (Windows, i7-7700, no CUDA) | PySide6 GUI, Basler (pypylon) or FLIR (PySpin) per camera, one keypress per trial |
| `analysis/behavior-video/` | Analysis PC (GPU) | DeepLabCut 3.0 (PyTorch). Torch from the cu128 index (see its `CLAUDE.md`) |
| `shared/python/behavior_schema/` | both | Contract: `session_metadata.json`, `trials.csv`, timestamp sidecars |

Detailed design and invariants: `acquisition/behavior-video/CLAUDE.md`, `analysis/behavior-video/CLAUDE.md`,
`acquisition/behavior-video/BASLER_PLAN.md`, `acquisition/behavior-video/SPINNAKER_PLAN.md`. Open design decisions are listed in the analysis `CLAUDE.md`.

## Install (per part)
```bash
pip install -e shared/python                                  # from the repo root: the shared schema
pip install -r acquisition/behavior-video/requirements.txt    # acquisition PC
pip install -r analysis/behavior-video/requirements.txt       # analysis PC
```
Basler: pypylon comes with `requirements.txt`; add the pylon Software Suite ([setup](../setup/basler-pylon.md)).
FLIR: PySpin comes from the Spinnaker SDK download, not PyPI ([setup](../setup/blackfly-spinnaker.md)).
Pick the SDK per camera with `backend = "basler"` or `"spinnaker"` in `config.toml`. Run the GUI from `acquisition/behavior-video/`
with `python -m app` (`--mock` for no camera), and the pipeline from `analysis/behavior-video/` with
`python -m pipeline <stage>`.

### Or run the analysis pipeline in Docker
The pipeline also ships as a container image (`cpu` for everything but DeepLabCut, `gpu` with PyTorch
CUDA 12.8 + DeepLabCut 3), which is the easiest way to get the GPU environment right and the way to run it on
HPC3 (through Apptainer). See [Docker and Apptainer](../setup/docker.md):
```bash
cd analysis/behavior-video
docker compose run --rm pipeline status
```
The acquisition GUI is not containerized: it needs direct access to the GigE cameras and a display.

## Steps
!!! note "TODO"
    Write the operator steps: session setup screen → start trial (keypress) → exclusion flags (fall / freeze / no descent) → review → where files land on CRSP.