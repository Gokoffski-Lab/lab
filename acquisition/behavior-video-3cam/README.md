# behavior-video-3cam: synchronized 3-camera acquisition GUI

> **Status:** 🧪 experimental · **Owner:** @winstonaluk · **Language:** Python ≥3.10 ·
> **Runs on:** acquisition PC (Windows, no CUDA) ·
> **Docs:** [Behavior video, 3 cameras (ferret)](https://gokoffski-lab.github.io/lab/workflows/behavior-video-ferret/)

Behavior video from **three hardware-triggered Basler cameras** for the **Amblyopia: Ferrets** project.
The app is built on the [`behavior-video/`](../behavior-video/) PDCT GUI, which is unchanged.
Everything that was single-camera in practice has been replaced with a rig layer:

- the cameras are preflighted, started and stopped as one rig. Slaves start before the master, and a failure on one camera rolls back the whole rig;
- every frame gets a **trigger index**, so frames from different camera clocks can be matched;
- a live **sync monitor** shows OK / DEGRADED / LOST on screen, with per-camera drops and missed triggers;
- every view's trial video covers the **same trigger window**, and a per-trial `*.sync.csv` table aligns the views for Anipose;
- file names come from the lab helper [`labnaming`](../../shared/python/labnaming.py), with the view in every name.

Open assumptions (paradigm, trigger wiring, naming) are listed in [`QUESTIONS.md`](QUESTIONS.md). Please check them before the first real session.

## Layout
```
behavior-video-3cam/
├── app/          entry point (python -m app), config, camera factory, main window
├── gui/          PySide6 screens (session setup, recording with 3 previews + sync status, review)
├── capture/      CameraBackend (mock, Basler, Spinnaker), capture controller, pre-roll, writer
├── rig/          CameraRig (preflight/start/stop), trigger indexing, sync monitor, sync-output hook
├── paradigms/    Paradigm ABC, FerretParadigm (placeholder), PDCTParadigm
├── storage/      labnaming file names, metadata, sync/camera-stats files, disk space, staging
├── pose/         PoseProvider stub (no inference)
├── tests/
├── config.toml   cameras + roles, sync tolerances, thresholds, keymap, paths, encoder
├── BASLER_PLAN.md     Basler backend + 3-camera trigger wiring + hardware checklist
├── SPINNAKER_PLAN.md  FLIR backend plan (scaffold only)
├── QUESTIONS.md  assumptions to confirm
└── CLAUDE.md     design, invariants and domain context
```

## Install
```bash
cd acquisition/behavior-video-3cam
python -m venv .venv && .venv\Scripts\activate      # Windows  (source .venv/bin/activate on macOS/Linux)
pip install -e ../../shared/python
pip install -r requirements.txt
```
Also install the pylon Software Suite on the rig (pylon Viewer for UserSet1, and the GigE filter driver if the cameras are GigE).

## Configure
Set each camera's `serial`, `name` (view) and `role` in `config.toml`.
Then set up triggering in pylon Viewer and save it to **UserSet1** on every camera. Steps are in [`BASLER_PLAN.md`](BASLER_PLAN.md#3-camera-sync).
The app only *verifies* trigger settings at preflight; it never writes them.

## Run
```bash
python -m app --mock     # three synthetic hardware-triggered cameras, no hardware
python -m app            # real cameras
```

## Test
```bash
python -m pytest -q      # ~90 s, includes a 60 s three-camera long-run test
```
Linux CI needs `QT_QPA_PLATFORM=offscreen` and `ffmpeg`. The Basler tests use pylon's camera emulator
(`PYLON_CAMEMU=3`, set in `tests/conftest.py`). CI: `.github/workflows/behavior-video-3cam.yml`.

## Before the first real session (hardware checklist)
- [ ] Preflight passes, and the log shows each camera's role-appropriate `TriggerMode` / `TriggerSource` / `LineSource`.
- [ ] Sync stays **OK** for 10 minutes at 60 fps with all three cameras recording.
- [ ] `camera_stats.csv` shows `missing_triggers = 0` and `queue_dropped = 0` for a 10-minute trial.
- [ ] Three simultaneous `h264_qsv` encodes keep up on the HD 630. If not, give one camera `codec = "libx264"` or lower `fps`.
- [ ] A flash or LED visible to all cameras lands on the same `trigger_index` row of `*.sync.csv` in every view.
- [ ] The rest of the Basler checklist in `BASLER_PLAN.md` (UserSet values, timestamps, BlockID).
