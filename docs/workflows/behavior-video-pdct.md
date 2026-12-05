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
| `acquisition/behavior-video/` | Acquisition PC (Windows, i7-7700, no CUDA) | PySide6 GUI, Spinnaker/PySpin, one keypress per trial |
| `analysis/behavior-video/` | Analysis PC (GPU) | DeepLabCut 3.0 (PyTorch). Torch from the cu128 index (see its `CLAUDE.md`) |
| `shared/python/behavior_schema/` | both | Contract: `session_metadata.json`, `trials.csv`, timestamp sidecars |

Detailed design and invariants: `acquisition/behavior-video/CLAUDE.md`, `analysis/behavior-video/CLAUDE.md`,
`acquisition/behavior-video/SPINNAKER_PLAN.md`. Open design decisions are listed in the analysis `CLAUDE.md`.

## Install (per part)
```bash
pip install -e shared/python                                  # from the repo root: the shared schema
pip install -r acquisition/behavior-video/requirements.txt    # acquisition PC
pip install -r analysis/behavior-video/requirements.txt       # analysis PC
```
PySpin comes from the Spinnaker SDK download, not PyPI. Run the GUI from `acquisition/behavior-video/`
with `python -m app` (`--mock` for no camera), and the pipeline from `analysis/behavior-video/` with
`python -m pipeline <stage>`.

## Steps
!!! note "TODO"
    Write the operator steps: session setup screen → start trial (keypress) → exclusion flags (fall / freeze / no descent) → review → where files land on CRSP.