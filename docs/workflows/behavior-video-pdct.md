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

## Recording a session (acquisition PC)
1. From `acquisition/behavior-video/`, run `python -m app` (or `python -m app --mock` to practise with no camera).
2. Enter the animal ID, pick the project and your initials, then click **Start Session**.
   Preflight checks every camera (detected, UserSet1 loaded), FFmpeg and free disk; any failure blocks the session.
   If a camera then fails to start, an error appears and no session folder is created.
3. **Space** starts and stops a trial (a stop inside `min_trial_duration_s` is ignored). Reason-code keys
   (shown on screen) flag the current or last trial; **Ctrl+Delete** discards the last trial.
4. **End Session** stops the cameras and opens the review table. With no trials recorded, the recording screen
   is locked instead; close the window.
5. A red **RECORDING ERROR** on the recording screen means a video failed to write. Check that trial's files and
   `acquisition.log` in the session folder. If it names `h264_qsv`, set `codec = "libx264"` in `config.toml`.

`trials.csv` `achieved_fps` counts only frames recorded after the start keypress (pre-roll excluded).

Files follow the [lab naming convention](../sops/file-naming.md), one folder per animal, project and day:

```
sessions/pdct-pilot/sub-R042_ses-20261228/
    session_metadata.json  trials.csv  acquisition.log
    sub-R042_ses-20261228_run-01_video.mp4
    sub-R042_ses-20261228_run-01_video.timestamps.csv
```

`run-NN` is the trial number (at most 99 trials per session). Initials are recorded in `session_metadata.json`,
not in names. Animal IDs are letters and digits only. The analysis manifest reads these sessions and older ones
named `..._tNNN.mp4`.

### Or run the analysis pipeline in Docker
The pipeline also ships as a container image (`cpu` for everything but DeepLabCut, `gpu` with PyTorch
CUDA 12.8 + DeepLabCut 3), which is the easiest way to get the GPU environment right and the way to run it on
HPC3 (through Apptainer). See [Docker and Apptainer](../setup/docker.md):
```bash
cd analysis/behavior-video
docker compose run --rm pipeline status
```
The acquisition GUI is not containerized: it needs direct access to the GigE cameras and a display.

## Draft labels with a vision model
A vision model places the first points on each extracted frame, and you correct them in
[Keypoint Draft](https://github.com/gen21kawa/keypoint-draft) before DeepLabCut training. Requests go
through the Portkey gateway.

!!! warning "Frames leave the lab"
    The images go to Portkey and the model provider. Check that the account is approved for
    unpublished lab data first. File names and animal IDs are not sent, so also check that
    nothing identifying is visible in the picture, such as a cage card.

Needs `derived/frames_manifest.csv` from frame extraction (stage 3, not built yet). From
`analysis/behavior-video`, in the analysis environment:

1. Install: `pip install -r requirements-draft.txt` (Python 3.11-3.13).
2. Set the key for this terminal only. Never put it in `config.toml`.
   ```bash
   read -rs PORTKEY_API_KEY && export PORTKEY_API_KEY
   ```
3. Run `python -m pipeline draft --list-models` and copy a recommended ID into `model` under `[draft]` in
   `config.toml`. Check the keypoint definitions there too.
4. Run `python -m pipeline draft --limit 5`, then check those frames before doing more. Finished frames
   are cached, so a rerun only pays for new ones. `python -m pipeline --dry-run draft` sends nothing.
5. Run `keypoint-draft`, click **Open folder** and choose `derived/label_review/frames`. Fix the points and
   press **A** to accept each frame. Don't use **Run model** in the app: it bypasses Portkey.
6. Export **Reviewed frames only** as **DeepLabCut**, and set `dlc_project_path` to the exported folder.
   Its `frame-map.csv` links every label to its trial and frame.

Label the frames used for evaluation by hand, without drafts.

## Steps
!!! note "TODO"
    Write the operator steps: session setup screen → start trial (keypress) → exclusion flags (fall / freeze / no descent) → review → where files land on CRSP.