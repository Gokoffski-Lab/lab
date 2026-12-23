# Behavior video: 3 cameras (Amblyopia – Ferrets)

**Owner:** Winston · **Projects:** Amblyopia – Ferrets ·
**Code:** [`acquisition/behavior-video-3cam/`](https://github.com/Gokoffski-Lab/lab/tree/main/acquisition/behavior-video-3cam) ·
**Status:** 🧪 experimental, not yet run on the rig · **Last verified:** 2026-12-13 (mock cameras and pylon emulator only)

## What it produces
Per trial: one video per camera (top, left, right) recorded from a shared hardware trigger and cut to the same
trigger window, plus a sync table that pairs the three views frame by frame for 3D pose (Anipose).
Animal and session metadata are attached when the files are written.

## Before you start
- Acquisition PC with the pylon Software Suite (pylon Viewer, and the GigE filter driver for GigE cameras). See [Basler / pylon](../setup/basler-pylon.md).
- Three Basler cameras wired for triggering, and the settings saved to **UserSet1** on each camera
  (steps: [`BASLER_PLAN.md`, "3-camera sync"](https://github.com/Gokoffski-Lab/lab/blob/main/acquisition/behavior-video-3cam/BASLER_PLAN.md#3-camera-sync)).
- `config.toml`: each camera's serial, view name and role (`master` / `slave`, or `external` for all).
- Install: `pip install -e shared/python` (from the repo root), then `pip install -r acquisition/behavior-video-3cam/requirements.txt`.

## Steps
1. From `acquisition/behavior-video-3cam/`, run `python -m app` (or `python -m app --mock` to practise with no cameras).
2. **Session setup:** enter the animal ID (letters/digits, e.g. `F012`), pick the project and your initials, then **Start Session**.
   Preflight checks every camera: detected, UserSet1 loaded, trigger settings that match its role, image size that matches `[capture]` width × height, FFmpeg present, enough disk. If a camera then fails to start, an error appears and nothing is written.
   If any check fails, nothing starts and the message says which camera and what's wrong.
3. **Recording:** check that the screen shows **Sync: OK** and three live previews.
   - **Space** starts and stops a trial. The 2 s pre-roll is included automatically.
   - Reason-code keys (on screen) flag the current trial, or the last one if none is recording. Press a key again to clear its flag.
   - **Ctrl+Delete** discards the last trial: all three videos, their sidecars and the sync table.
4. **End Session** stops the cameras and opens the review table, where you can edit flags and notes. With no trials recorded, the recording screen is locked instead; close the window.
   If a trial fails to save (for example an encoder error), a red **RECORDING ERROR** stays on the recording screen for the rest of the session.

## Outputs
| File | Where | Naming |
|---|---|---|
| Trial video, one per view | `<session_root>/<project>/sub-<id>_ses-<date>/` | `sub-F012_ses-20261213_stim-top_run-01_video.mp4` |
| Timestamp sidecar, one per view | same | `…_stim-top_run-01_video.timestamps.csv` |
| Sync table, one per trial | same | `sub-F012_ses-20261213_run-01_video.sync.csv` |
| `trials.csv`, `session_metadata.json` | same | shared schema (`shared/python/behavior_schema`) |
| `camera_stats.csv`, `acquisition.log` | same | per-camera frame counts and losses; session log |

Names are built with [`labnaming`](../sops/file-naming.md). The camera view sits in the `stim-` slot for now, because
labnaming has no view field yet (see the subproject's `QUESTIONS.md`).

## QC: how to tell it worked
- **Sync: OK** during recording. **DEGRADED** means a camera missed triggers or one camera's frame intervals
  disagree with the others (it is probably free-running). **LOST** means a camera stopped delivering frames.
- `camera_stats.csv`: `missing_triggers` and `queue_dropped` are 0 for every camera, and `n_frames` is the same for all three.
- In `*.sync.csv`, an event visible to every camera (an LED flash) falls on one `trigger_index` row.

## Troubleshooting
| Symptom | Fix |
|---|---|
| Preflight: "master must free-run (TriggerMode=Off)" | Turn TriggerMode Off on the master in pylon Viewer, then save UserSet1 |
| Preflight: "slave camera must wait for a trigger" | On the slave set TriggerSelector=FrameStart, TriggerMode=On, TriggerSource=the input line, then save UserSet1 |
| Preflight: "trigger settings unreadable" | Old firmware or a non-Basler camera. Set `require_trigger_verified = false` in `[sync]` to downgrade this to a warning |
| Sync DEGRADED with missing triggers on one camera | Check that camera's trigger cable and its exposure time (it must be shorter than the frame period) |
| `queue_dropped` > 0 | The encoder can't keep up. Try `codec = "libx264"` on one camera, or lower `fps`. These frames are not also counted in `missing_triggers` |
| Preflight: "image is WxH but config.toml [capture] expects …" | Set Width/Height in pylon Viewer and save UserSet1, or change `[capture]` width/height to match |
| Red "RECORDING ERROR" on the recording screen | A video failed to write; check that trial's files and `acquisition.log`. If it names `h264_qsv`, set `codec = "libx264"` for that camera |
| "Trial limit for this session reached" | 99 trials per session (two-digit `run-NN`). Start a new session |
