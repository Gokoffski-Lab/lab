# behavior-video: PDCT acquisition GUI

> **Status:** ✅ active · **Owner:** @winstonaluk · **Language:** Python ≥3.10 ·
> **Runs on:** acquisition PC (Windows, no CUDA) ·
> **Docs:** [Behavior video workflow](https://gokoffski-lab.github.io/lab/workflows/behavior-video-pdct/)

Multi-camera behavior video for the **PDCT (Pole Descent Cliff Task)**. The GUI attaches animal/session
metadata when each trial file is written, and reduces each trial to one keypress.
The videos are analysed by [`analysis/behavior-video/`](../../analysis/behavior-video/) (DeepLabCut → `y(t)`).

## Layout
```
behavior-video/
├── app/          entry point: python -m app
├── gui/          PySide6 screens (session setup, recording, review)
├── capture/      CameraBackend (mock + Spinnaker), capture threads, pre-roll buffer, writer
├── paradigms/    Paradigm ABC + PDCT
├── storage/      naming, metadata, disk space, staging for transfer
├── pose/         PoseProvider stub (no inference yet)
├── tests/
├── config.toml   every threshold, keymap, path and encoder setting
├── SPINNAKER_PLAN.md   plan for the real camera backend (needs hardware)
└── CLAUDE.md     design, invariants and domain context
```
The file formats it writes (`session_metadata.json`, `trials.csv`, timestamp sidecars) are defined in
[`shared/python/behavior_schema/`](../../shared/python/behavior_schema/), the contract with the analysis pipeline.

## Install
```bash
cd acquisition/behavior-video
python -m venv .venv && .venv\Scripts\activate      # Windows  (source .venv/bin/activate on macOS/Linux)
pip install -e ../../shared/python
pip install -r requirements.txt
```
PySpin comes from the Teledyne Spinnaker SDK download, not PyPI. All tests run without it (mock camera).

## Run
```bash
python -m app --mock     # synthetic frames, no camera
python -m app            # real camera
```

## Test
```bash
python -m pytest -q
```
Linux CI needs `QT_QPA_PLATFORM=offscreen`. CI: `.github/workflows/behavior-video.yml`.

## History
Imported from `winstonaluk/dlc-acquisition` (archived) with full history.
