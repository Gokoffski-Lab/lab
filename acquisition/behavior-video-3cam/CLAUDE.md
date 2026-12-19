# CLAUDE.md: behavior-video-3cam (synchronized 3-camera acquisition GUI)

Rules for `acquisition/behavior-video-3cam/`. The root `CLAUDE.md` hard rules also apply.

Related code elsewhere in the monorepo:
- `acquisition/behavior-video/`: the rat PDCT GUI this was built from. Separate subproject; never import from it.
- `shared/python/behavior_schema/`: on-disk contract (`session_metadata.json`, `trials.csv`, timestamp sidecars).
- `shared/python/labnaming.py`: every file name is built with it (repo hard rule).

`QUESTIONS.md` lists the assumptions made without the ferret planning notes. Read it first.

---

## What this is

Behavior video acquisition for the **Amblyopia – Ferrets** project, from **three
hardware-triggered Basler cameras** (views `top`, `left`, `right`), for later
DeepLabCut + Anipose 3D pose. Like the PDCT app, it binds metadata at write time
and reduces each trial to a keypress. Unlike it, the multi-camera parts are
first-class: whole-rig preflight and start/stop, per-frame trigger indexing,
live sync health, common trial windows across views, and a per-trial sync table.

Current paradigm: `ferret`, a **placeholder** (keypress start/stop, generic
reason codes) until the task is defined. `pdct` is still selectable.

## Glossary

| Term | Meaning |
|---|---|
| **View** | One camera's position (`top`, `left`, `right`). Letters/digits only; goes into file names. |
| **Role** | How a camera is triggered: `master` (free-runs, outputs a pulse per exposure), `slave` (exposes on the master's pulse), `external` (all cameras on an external TTL). |
| **Trigger index** | Which pulse of the rig produced a frame. Same pulse → same index on every camera. The key that pairs frames across views. |
| **Sync status** | Live OK / DEGRADED / LOST from `rig/sync_monitor.py`. |
| **Trial** | One recording, start to stop, on all cameras at once. |
| **Session** | All trials for one animal on one day. |
| **DeepLabCut / Anipose** | Offline 2D pose / multi-camera 3D triangulation. Consumers of our video. |
| **pylon / pypylon** | Basler SDK and Python bindings. Current cameras. |
| **Spinnaker / PySpin** | Teledyne FLIR SDK; backend kept as a scaffold. |
| **UserSet** | Camera-onboard settings profile. We use `UserSet1`, set in pylon Viewer, including trigger settings. |
| **Chunk data / BlockID** | Per-frame hardware timestamp and frame counter from the camera. |

## Domain context

- Subjects are **ferrets**. The behavioral task and its trial durations are not
  settled: **every duration threshold and reason code is config**, never a literal.
- The experimenter watches throughout; mid-trial keypresses are the annotation point.
- Video becomes DLC training data and Anipose input. Compression artifacts
  degrade keypoints; don't trade quality for file size.
- **Frame pairing across views is scientifically load-bearing.** A frame
  mis-paired by one trigger is a wrong 3D point. Never pair by host arrival time.
- Ephys (NeuroShank / NeuroGrid) will run alongside; how it aligns to video is
  undecided (`rig/sync_output.py` is the hook).

## Hardware

**Acquisition PC:** i7-7700 · 16 GB RAM · Intel HD 630 · 500 GB · Windows.
No CUDA: never propose GPU inference here. HD 630 has Quick Sync (`h264_qsv`); use it.
Three simultaneous 720p60 encodes is the main throughput risk, so the codec can
be overridden per camera.

**Cameras:** 3× Basler via pypylon, Mono8, global shutter, 720p60 (config).
Triggering is wired and set in pylon Viewer → UserSet1 (`BASLER_PLAN.md`, "3-camera sync").

## Stack

Python 3.10+ · PySide6 (LGPL, **not PyQt5**) · pypylon (Basler), PySpin (FLIR) ·
FFmpeg via subprocess (`h264_qsv`, fallback `libx264`) · `shared/python` (labnaming, behavior_schema).

## Architecture invariants

Do not violate these. If a request seems to require breaking one, stop and ask.

1. **N-camera by construction.** Cameras come from the `[[cameras]]` list. No
   assumption of exactly three anywhere in code; three is a config fact.
2. **Mock backend is first-class.** `MockCamera` + `MockTriggerClock` emulate a
   triggered rig (per-camera clock offset/drift, jitter, missed pulses). The
   whole app runs and all tests pass with zero hardware.
3. **Capture never blocks.** SDK event handler per camera → bounded queue →
   writer thread → FFmpeg. Queue full: drop, count, log. Listeners (the sync
   monitor) are O(1) and non-blocking.
4. **Recording integrity is independent of everything else.** GUI, sync
   monitor, sync-output hook and pose can fail without affecting recording.
5. **Preview is throttled** (~15 fps) and reads latest-frame only.
6. **Hardware timestamps only** in sidecars and the sync table. Host time may
   pick the one integer anchor of the trigger index at stream start; it is never
   recorded as a frame time.
7. **No camera configuration UI, and no writes to camera settings.** UserSet1
   is loaded and verified; trigger nodes are read for verification only.
8. **Trial stop is a pluggable predicate** (`TrialStopCondition`), never welded
   into a Qt handler.
9. **Config over literals.** Durations, thresholds, sync tolerances, keymaps,
   paths, encoder settings: all TOML.
10. **Long-run stability.** Bounded memory for multi-minute trials on all cameras
    (`tests/test_long_run.py`: 60 s, 3 cameras, 60 fps).
11. **The rig is one unit.** Preflight fails if any camera fails. Start is all or
    nothing (slaves before master; roll back on failure). Every view's trial file
    covers the same trigger window.

## Multi-camera sync

- `rig/trigger_index.py`: first frame anchored to the rig's first pulse; then
  `index += round(Δhw / period)` per camera. Missed pulse = skipped index.
- `capture/capture_controller.py`: assigns the index before pre-roll, writer and
  listeners. `begin_recording` snapshots pre-roll and attaches the sink
  atomically; `end_recording(stop_index)` forwards up to that index, then detaches.
- `capture/recording_session.py`: trial start = latest first-buffered index
  across cameras (pre-roll trimmed to it); stop = latest index any camera has
  delivered; lagging cameras get `sync.stop_wait_s`.
- `rig/sync_monitor.py`: DEGRADED if a camera lacks indices others have, or the
  same interval differs across cameras by more than `sync.tolerance_ms`; LOST if
  a camera is silent for `sync.lost_after_s`.
- `rig/camera_rig.py`: preflight role checks (`check_trigger_role`).

## Out of scope: do not build

- Pose inference (`NullPoseProvider` only)
- The real ferret task logic beyond the placeholder seam
- Ephys trigger hardware (`SyncOutput` is a logging hook)
- Camera configuration UI or writing camera nodes (invariant 7)
- Custom stylesheets, theming, icon packs

## GUI style

Deliberately plain: stock Qt widgets, three screens (setup, recording, review).
On the recording screen, trial counter, state, elapsed time, flags, total and
**per-camera** drop counts, and **sync status** render in a large font.

## Metadata

Session-level (locks on start): `animal_id` (letters/digits; labnaming `sub`),
`project_name` (dropdown), `date` (auto), `experimenter_initials` (dropdown; metadata only,
never in names). Auto-captured: camera serials + UserSet verification, app version
/ git commit, encoder per view, rig ID.

Per trial in `trials.csv` (shared schema, unchanged): `n_frames` = trigger
indices with a frame from **every** camera; `dropped_frames` = queue drops +
missing triggers across cameras (a queue drop is not also a missing trigger);
`achieved_fps` = mean over cameras of live frames / trial duration (pre-roll excluded).
Per camera per trial: `camera_stats.csv`. Per frame across views: `*.sync.csv`.

## Trial annotation

Every trial is valid by default; annotation is subtractive and never blocking.
Keys toggle reason codes on the target trial (recording one, else last completed).
Keymap and labels are `[keymap]` / `[reason_code_labels]` in config.toml.
`Ctrl+Delete` discards the last trial's videos, sidecars and sync table on all views.

## Trial state machine

`IDLE` → `RECORDING` → `IDLE`, spacebar. `min_trial_duration_s` swallows early
stops; `suspicious_duration_s` auto-flags short trials; `max_trial_duration_s`
auto-stops. `max_trials_per_session` (≤ 99, the labnaming `run-NN` limit)
refuses further trials with an on-screen message.

## Pre-roll buffer

Rolling in-RAM buffer of the last **2 s** (config) per camera, always running
while streaming; prepended on trial start and trimmed to the common start index.
~110 MB per camera at 720p Mono8 60 fps, ~330 MB for the rig.

## Files and naming

```
<session_root>/<project>/sub-<id>_ses-<YYYYMMDD>/
    session_metadata.json   trials.csv   camera_stats.csv   acquisition.log
    sub-F012_ses-20261213_stim-top_run-01_video.mp4
    sub-F012_ses-20261213_stim-top_run-01_video.timestamps.csv
    (… same for left, right …)
    sub-F012_ses-20261213_run-01_video.sync.csv
```

- Built only through `labnaming.build_filename` (`storage/naming.py`).
- View in the `stim-` slot is a **stopgap** (no view field in labnaming yet; QUESTIONS.md #7).
- Never overwrite an existing session directory.

## Cross-repo contract

- `session_metadata.json`, `trials.csv`, timestamp sidecars: shared schema,
  imported from `behavior_schema`, never redefined here. Any field change is a
  `shared/` PR with review and a schema_version bump.
- `*.sync.csv` and `camera_stats.csv` are local (`storage/sync_files.py`, with
  their own `#schema_version`) until an analysis consumer needs them in `shared/`.
- `analysis/behavior-video/` does not read this app's names yet (QUESTIONS.md #11).

## Storage

~75 MB/min per camera at 720p60 H.264 → ~225 MB/min for the rig. Disk is a
feature: preflight blocks below `min_free_gb`; staging copies to
`<staging>/<project>/<session>` with checksum verification; purge needs explicit confirmation.

## Preflight checks

Per camera: detected · UserSet1 loaded and verified · image size equals `[capture]`
width × height (the writer also rejects wrong-sized frames) · trigger settings match its
role (or warning if unreadable and `require_trigger_verified = false`). Rig:
FFmpeg available · free disk above threshold. Any failure blocks the session.

## Project structure

```
app/        entry point, config, camera factory, main window
gui/        session setup, recording, review screens
capture/    CameraBackend (+SyncInfo), Basler/Spinnaker/Mock, capture controller, pre-roll, queue, writer
rig/        CameraRig, trigger index, sync monitor, sync-output hook
paradigms/  Paradigm ABC, FerretParadigm, PDCTParadigm, registry
storage/    naming (labnaming), metadata, sync files, disk, staging, review
pose/       PoseProvider stub
tests/      helpers.py builds a mock 3-camera rig
```

## Commands

```bash
python -m app --mock          # 3 synthetic triggered cameras
python -m app                 # real cameras
pip install -e ../../shared/python -r requirements.txt
python -m pytest -q           # ~90 s; PYLON_CAMEMU=3 set by tests/conftest.py
```

## Status

Built and tested with mock cameras and pylon's 3-camera emulator. Not yet run
on the rig: see the hardware checklists in `README.md` and `BASLER_PLAN.md`.
