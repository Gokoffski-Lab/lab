# CLAUDE.md: behavior-video acquisition GUI (PDCT)

Rules for `acquisition/behavior-video/`. The root `CLAUDE.md` hard rules also apply.

Related code elsewhere in the monorepo:
- `analysis/behavior-video/`: the DeepLabCut analysis pipeline that reads this app's output (own `CLAUDE.md`).
- `shared/python/behavior_schema/`: the on-disk contract both apps import (see "Cross-repo contract").

---

## What this is

A multi-camera behavioral video acquisition application for a rodent
neuroscience lab. Replaces vendor capture tooling (pylon Viewer / SpinView) which requires
manual start/stop and post-hoc association of video files with animal metadata.
This app binds metadata at write time and reduces per-trial interaction to a
single keypress.

Current paradigm: **PDCT**. The architecture must accommodate future paradigms
(maze task) and additional cameras without a rewrite.

## Glossary

| Term | Meaning |
|---|---|
| **PDCT** | Pole Descent Cliff Task. Rat placed atop a vertical pole, descends. |
| **Trial** | One descent, start to finish. Currently 1–5 minutes for our rats. |
| **Session** | All trials for one animal on one day. |
| **DeepLabCut / DLC** | Markerless pose-estimation framework. Consumes our video offline. |
| **DLC-Live** | Real-time DLC inference. Not implemented yet; interface stubbed only. |
| **Anipose** | Multi-camera 3D triangulation built on DLC. Future downstream consumer. |
| **pylon / pypylon** | Basler camera SDK and its Python bindings (PyPI). Current rig cameras. |
| **Spinnaker / PySpin** | Teledyne FLIR camera SDK and its Python bindings. Kept for FLIR cameras. |
| **UserSet** | Camera-onboard settings profile. We use `UserSet1`, configured in pylon Viewer (Basler) or SpinView (FLIR). |
| **Chunk data** | Per-frame metadata (hardware timestamp, frame ID) embedded by the camera. |

## Domain context

These facts drive design decisions — don't optimize against them.

- Subjects are **rats**. Trials run **~1–5 minutes**, long relative to typical
  mouse PDCT. May shorten as training improves, so **every duration threshold is
  a config value, never a literal**.
- The experimenter stands and observes throughout a trial. Mid-trial keypresses
  are cheap and are the preferred annotation point.
- Failure modes seen in-trial: animal **falls**, **freezes** partway, or **never
  descends**.
- **Trial duration is the primary dependent variable.** Falls and freezes don't
  make a trial noisy — they make it meaningless. Exclusion metadata is
  scientifically load-bearing.
- Video becomes DLC training data. Compression artifacts degrade keypoint
  accuracy; do not trade quality for file size.

## Hardware

**Acquisition PC (runs this app):** i7-7700 @ 3.60 GHz · 16 GB RAM · Intel HD
Graphics 630 · 500 GB total · Windows.

- HD 630 has **no CUDA and no usable GPU compute**. Never propose GPU inference here.
- HD 630 **does** have Quick Sync fixed-function H.264/HEVC encode. Use it.
- 500 GB is a real constraint. Disk management is a feature, not an afterthought.

**Cameras:** Basler machine vision cameras via pylon/pypylon (720p60, global
shutter). The Teledyne FLIR / Spinnaker backend stays supported. The vendor is
chosen per camera with `backend` in `[[cameras]]`, so one rig can mix both.
Two more views (lateral, top-down) come later.

## Stack

Python 3.10+ · PySide6 (LGPL — **not PyQt5**) · pypylon (Basler) and PySpin (FLIR) · FFmpeg via subprocess
(`h264_qsv`, fallback `libx264`).

## Architecture invariants

Do not violate these. If a request seems to require breaking one, stop and ask.

1. **N-camera by construction.** Cameras come from a config list, currently one
   entry. No single-camera assumptions anywhere.
2. **Mock backend is first-class.** `CameraBackend` is abstract with
   `BaslerCamera`, `SpinnakerCamera` and `MockCamera` implementations, built by
   `app/camera_factory.py` from each camera's `backend` key. The whole app must run and
   all tests must pass with zero hardware attached.
3. **Capture never blocks.** One capture thread per camera using the SDK's
   image event handler (pylon / Spinnaker `ImageEventHandler`, not polling) → bounded queue → separate writer thread
   piping to FFmpeg. On queue-full: drop frame, increment counter, log. Never block.
4. **Recording integrity is independent of everything else.** The GUI thread and
   any pose component can fail without affecting the recording.
5. **Preview is throttled** to ~15 fps regardless of 60 fps capture, and reads
   latest-frame rather than consuming the write queue.
6. **Hardware timestamps only.** Chunk data timestamps + frame IDs to a per-trial
   CSV sidecar. Never substitute host wall-clock arrival time.
7. **No camera configuration UI.** Exposure/gain/ROI/gamma/trigger are set in
   pylon Viewer (Basler) or SpinView (FLIR) and saved to `UserSet1`. App calls `UserSetLoad` at startup, verifies,
   and logs the result. Never expose these as editable controls.
8. **Trial stop is a pluggable predicate.** Currently keypress-driven; will become
   pose-driven. Never weld the stop condition into a Qt event handler.
9. **Config over literals.** Durations, thresholds, keymaps, paths, encoder
   settings all live in TOML.
10. **Long-run stability.** Multi-minute trials mean the writer sustains
    continuous throughput with no unbounded memory growth.

## Out of scope — do not build

- Any actual pose inference (`NullPoseProvider` only; interface stubbed)
- The maze paradigm (define the seam, ship only `PDCTParadigm`)
- Electrophysiology trigger logic (`TriggerService.on_pose()` is a no-op hook)
- Camera configuration UI (invariant 7)
- Custom stylesheets, theming, icon packs

## GUI style

**Deliberately plain.** Stock Qt widgets, standard layouts, three screens:
session setup, recording, end-of-session review.

One exception: on the recording screen, **trial counter, current state, elapsed
time, active flags, and dropped-frame count render in a large font**, readable
from several feet away with an animal in hand.

## Metadata schema

**Session-level** (entered once, locks on start):

| Field | Type | Notes |
|---|---|---|
| `animal_id` | text | Regex-validated (letters/digits: it becomes labnaming `sub-`); autocompletes from prior IDs in the configured projects |
| `project_name` | dropdown | From config. Not free text. |
| `date` | auto | ISO `YYYYMMDD` |
| `experimenter_initials` | dropdown | From config |

Labels defined in one place for easy editing.

**Auto-captured:** session start timestamp · camera serials and loaded `UserSet1`
values · app version / git commit · FFmpeg encoder + params · rig ID · per-trial
frame count, dropped-frame count, achieved fps, exact duration.

**Per-trial:** trial number · start time · `flags` (set of experimenter reason
codes; empty = valid) · `auto_flags` (set applied by the app, kept separate) ·
optional note.

## Trial annotation

**Every trial is valid by default. Annotation is subtractive and never blocking** —
the experimenter is never forced into a dialog to reach the next trial.

Reason-code hotkeys, live **both during a trial and after it ends**:

| Key | Code | Meaning |
|---|---|---|
| `F` | `fall` | Fell from the pole |
| `Z` | `freeze` | Froze partway down |
| `D` | `did_not_descend` | Never initiated descent |
| `E` | `experimenter_error` | Handling/placement error |
| `V` | `other_invalid` | Generic; reason assigned later |

- Each key **toggles** its own flag. Flags are **not mutually exclusive** — freeze
  then fall records both.
- **Target trial** = currently recording trial if active, else most recently
  completed trial. Annotating a few seconds late must work.
- The whole keymap is a `key → reason_code` table in TOML. New paradigms define
  different codes without source changes.
- Visual feedback: large labelled chips for active flags, trial counter changes
  colour when flagged, brief confirmation on toggle.

## Trial state machine

`IDLE` → `RECORDING` → `IDLE`. Spacebar starts and stops.

| Config key | Default | Behavior |
|---|---|---|
| `min_trial_duration_s` | 5 | Spacebar swallowed entirely within this window; prevents double-tap zero-length trials. Show a countdown so the dead key is explained. |
| `suspicious_duration_s` | 30 | Trials shorter than this get `auto_flags: [suspiciously_short]`. No real descent is this fast. |
| `max_trial_duration_s` | 600 | Auto-stop + `auto_flags: [max_duration_reached]`. An animal may never descend; recording must not run away with the disk. Warn on-screen as the cap nears. |

`Ctrl+Delete` discards the last trial (video + sidecar + metadata) after
confirmation, decrementing the counter. Every hotkey also has a large on-screen button.

## Pre-roll buffer

Rolling in-RAM buffer of the most recent **2 s** (config) per camera, running
whenever streaming — not just during trials. Prepended on trial start so descent
onset is never clipped by reaction time. ~55 MB per camera per 2 s at 720p Mono8/30fps.

## Files and naming

```
<session_root>/<project_name>/sub-<animal_id>_ses-<YYYYMMDD>/
    session_metadata.json
    trials.csv
    acquisition.log
    sub-R042_ses-20261228_run-01_video.mp4
    sub-R042_ses-20261228_run-01_video.timestamps.csv
    ...
```

- Built only through `labnaming.build_filename` (`storage/naming.py`); repo hard rule.
  Experimenter initials are in `session_metadata.json`, **never in names**.
- `run-NN` = trial number (two digits), so a session holds at most 99 trials; a 100th
  start is refused with an on-screen message. `modality` is `[storage] modality` (`video`).
- Animal IDs and camera names are letters/digits only (labnaming labels); config enforces it.
- Optional view token, config-toggleable, **default off**. It goes in labnaming's
  `stim-` slot (`..._stim-lateral_run-01_video.mp4`), a stopgap until labnaming has a
  view field (same as `behavior-video-3cam`). Enable when more cameras are added — DLC
  flattens folder structure on import, so filenames must stand alone.
- One session folder per animal per project per day; a second session the same day is
  refused (the folder exists).
- Staging copies to `<staging>/<project_name>/<session>`.
- Never overwrite an existing session directory.
- `trials.csv` exports the trial table so downstream analysis filters the
  training-frame pool on flags without parsing JSON. Valid/invalid must be
  trivially machine-readable.
- `session_metadata.json` carries a `schema_version` key.

## Cross-repo contract

`session_metadata.json`, `trials.csv`, and the timestamp sidecars are the
**interface to the analysis pipeline** (`analysis/behavior-video/`), which reads
them as the spine of its manifest.

- Schemas live in `shared/python/behavior_schema/` (import name `behavior_schema`)
  and are imported here, never redefined locally.
- Both carry `schema_version`. Any field change is a version bump.
- Never change a field name, type, or meaning without updating
  `shared/python/behavior_schema/` and the analysis manifest stage
  (`analysis/behavior-video/pipeline/stages/manifest.py`) in the same pull request.
  A change under `shared/` needs review.

## Storage

Acquisition runs at **30 fps** (camera capable of 60; fps is a config value).
~37 MB/min at 720p30 H.264. A 3-min trial ≈ 110 MB; a 10-trial session ≈ 1.1 GB
on one camera, ~3.3 GB at three. Against ~350 GB usable, transfer workflow is
essential, not a convenience.

- Live free-space indicator **and estimated remaining-recording-time** from
  measured bitrate. GB free is not actionable mid-session; "47 min remaining" is.
- Hard block on session start below threshold, surfaced as a clear preflight failure.
- `h264_qsv` at CRF ~18 (config), fallback `libx264`.
- "Stage for transfer": package completed sessions to a staging dir with checksum
  verification. Remote is a **generic mounted path / rsync / robocopy target** —
  never hardcode an institution-specific system.
- Purge-after-verified-transfer requires explicit confirmation.

## Preflight checks

Camera detected · `UserSet1` loaded and verified · FFmpeg available · free disk
above threshold, for **every** camera. Block recording and show a clear message on any failure.
Cameras are started before the session folder is created, all or nothing. The writer
rejects frames whose size differs from `[capture]` width × height; trial errors show
in red on the recording screen.

## Project structure

```
app/           entry point (`python -m app`), config loading, camera factory, main window
gui/           PySide6 screens and widgets
capture/       CameraBackend, capture threads, ring buffer, writer
paradigms/     Paradigm ABC + PDCTParadigm
storage/       Naming, metadata, sidecars, disk mgmt, staging
pose/          PoseProvider protocol, NullPoseProvider, TriggerService stub
tests/
config.toml
BASLER_PLAN.md      BaslerCamera design + first-run hardware checklist
SPINNAKER_PLAN.md   plan for the real SpinnakerCamera (needs hardware)
```

## Commands

```bash
# run against synthetic frames, no hardware
python -m app --mock

# run against real cameras (SDK per [[cameras]] `backend`)
python -m app

# install (from this folder); pypylon is in requirements.txt,
# PySpin comes from the Spinnaker SDK, not PyPI
pip install -e ../../shared/python -r requirements.txt

# tests (must pass with no hardware attached; Linux CI sets QT_QPA_PLATFORM=offscreen)
python -m pytest -q
```

## Conventions

- Type hints throughout; `Protocol` for interfaces
- Dataclasses for metadata records
- Structured logging to a per-session log file, not bare `print`
- Every threshold, path, keybinding, and encoder setting reaches code via config
- Tests cover the state machine (min-duration guard, max-duration auto-stop,
  suspicious-short auto-flag), flag toggling and targeting, schema validation,
  filename generation, and queue-full drop behavior

## Status

Built and tested with the mock camera: capture pipeline, trial state machine,
metadata/naming, session setup, recording and review screens, storage and staging.
`app/main_window.py` wires the screens together (setup → recording → review), so
`python -m app` runs the full session; `tests/test_main_window.py` drives it end to end.
`BaslerCamera` (pypylon) is implemented and tested on pylon's camera emulator
(`PYLON_CAMEMU`); run the hardware checklist in `BASLER_PLAN.md` on the rig.
`SpinnakerCamera` is a scaffold (`NotImplementedError` bodies) until it can be
built against the rig; see `SPINNAKER_PLAN.md`.

Open questions are noted in code comments where they apply
(e.g. `TrialStateMachine.tick()` on predicate stops vs the min-duration guard).
