# behavior-video: PDCT DeepLabCut pipeline

> **Status:** ✅ active (stages 3, 5, 6, 7 scaffolded) · **Owner:** @winstonaluk · **Language:** Python ≥3.10 ·
> **Runs on:** analysis PC (GPU for inference only; everything else anywhere) ·
> **Docs:** [Behavior video workflow](https://gokoffski-lab.github.io/lab/workflows/behavior-video-pdct/)

Config-driven, scriptable DeepLabCut 3.0 (PyTorch) pipeline that turns PDCT (and VCA) trial video recorded by
[`acquisition/behavior-video/`](../../acquisition/behavior-video/) into `y(t)`, the rat's height on the pole
over time, plus descent duration and velocity by height.

## Layout
```
behavior-video/
├── pipeline/          CLI (python -m pipeline), config, provenance, orchestration
│   └── stages/        manifest, qc_gate, extract, train, evaluate, infer, kinematics, report
├── tests/             synthetic data only, no GPU or video
├── config.toml        every path, threshold, keypoint scheme and rule
└── CLAUDE.md          stage contracts, invariants, open decisions
```
Session files are read through [`shared/python/behavior_schema/`](../../shared/python/behavior_schema/).

## Install
```bash
cd analysis/behavior-video
pip install -e ../../shared/python
pip install -r requirements.txt
```
Label drafting also needs `pip install -r requirements-draft.txt` (Python 3.11-3.13).
DeepLabCut and torch are not in `requirements.txt`. On the RTX 5070 Ti install torch from the `cu128` index
(see `CLAUDE.md`, "Hardware and environment").

### Or use Docker
```bash
docker compose run --rm pipeline status                       # cpu image, built on first run
docker compose --profile gpu run --rm pipeline-gpu infer      # NVIDIA GPU + Container Toolkit
```
`Dockerfile` (targets `cpu`, `test`, `gpu`) and `compose.yaml` are here; data is mounted from a working folder,
never copied in. Setup, Windows notes and HPC3/Apptainer: [Docker and Apptainer](https://gokoffski-lab.github.io/lab/setup/docker/).

## Run
```bash
python -m pipeline status
python -m pipeline --config config.toml run --from manifest --to report
python -m pipeline --dry-run run --from manifest --to report     # preview only
```

## Test
```bash
python -m pytest -q
```
CI: `.github/workflows/behavior-video.yml` (tests) and `behavior-video-image.yml` (builds and publishes the images).

## History
Imported with the acquisition GUI from `winstonaluk/dlc-acquisition`; moved here from
`acquisition/behavior-video/analysis/` so analysis code lives under `analysis/`.
