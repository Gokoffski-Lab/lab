# Acquisition app: where everything is, and how to test it

Status as of 2026-12-28 (after PRs #13 and #18).

---

## 1. Which repository is which

| Where | What it is | Use it? |
|---|---|---|
| **`Gokoffski-Lab/lab`** (GitHub) | The lab monorepo. **This is the only place to work.** | ✅ Yes |
| `winstonaluk/deeplabcut` (GitHub) | The first build from August 2026 (checkpoints A0–A9 and B1–B7). Its full history was copied into `Gokoffski-Lab/lab` on 23 Nov, and the lab repo has moved on since. | ❌ Superseded. Don't edit it; consider archiving it on GitHub. |
| `$HOME\Documents\Acquisition` (acquisition PC) | Unknown: not yet compared with this repo. | ⚠️ Check it (section 4) |

### Inside `Gokoffski-Lab/lab`

| Folder | What | State |
|---|---|---|
| `acquisition/behavior-video-3cam/` | **Ferret app: 3 synchronized Basler cameras** | ✅ Runs end to end with `--mock`. 165 tests pass. Bug fixes merged (PR #13). **Never run on real cameras yet.** |
| `acquisition/behavior-video/` | **Rat PDCT app** (1+ cameras, Basler or FLIR) | ✅ Now launches and runs a full session with `--mock` (PR #18, waiting for your review). 104 tests pass. **Never run on real cameras yet.** |
| `analysis/behavior-video/` | DeepLabCut pipeline (runs after recording) | 113 tests pass. Calibration, pose, triangulation and filtering are placeholders only. It doesn't read the 3-camera app's file names yet. |
| `shared/python/` | File-naming helpers + data contract (`trials.csv`, metadata, timestamps) | 33 tests pass. Both apps depend on it. |

**Both apps are needed by year end.** Each now runs end to end with fake cameras. What's left for both is testing on real hardware (section 3).

---

## 2. What's still open

**Rat app:**
1. **Review and merge PR #18**, which makes the app launchable.
2. **Decide on file names.** The rat app names files `<animal>_<project>_<date>_<initials>_<HHMM>_tNNN.mp4`, with your initials in the name. The lab rule is that names are built with the shared `labnaming` helper and never contain initials. Changing this also changes what the analysis side reads, so it needs your decision.
3. Real-camera test: section 3.9.

**Ferret 3-camera app:**
1. **Confirm `QUESTIONS.md`** (11 assumptions). The ones that matter most:
   - the trigger wiring: one master camera driving two slaves;
   - 60 fps at 1280×720;
   - view names `top`, `left`, `right`;
   - the ferret task: currently a placeholder with space-bar start/stop;
   - the hotkeys E, O, N, V.
2. **Hardware checks.** None of these can be done without the rig (sections 3.6–3.8):
   - real trigger sync;
   - three hardware video encodes at once on the HD 630;
   - GigE network setup.

---

## 3. Testing on the acquisition PC (Windows), step by step

Do the steps in order. Each step only needs what the earlier steps proved.

### 3.1 Install once

1. **Python 3.11 or 3.12**, 64-bit, from python.org. Tick "Add python.exe to PATH".
2. **Git for Windows.**
3. **FFmpeg** with Intel Quick Sync:
   - Download the gyan.dev "full" build and unzip it to `C:\ffmpeg`.
   - Add `C:\ffmpeg\bin` to PATH.
   - Check: `ffmpeg -hide_banner -encoders | findstr qsv` should list `h264_qsv`.
4. **Basler pylon Software Suite** (includes pylon Viewer). For GigE cameras, also tick the **GigE filter driver**, and turn on jumbo frames on the camera network card.
5. The latest **Intel graphics driver** (Quick Sync needs it).

### 3.2 Get the code

In PowerShell:

```bash
cd $HOME\Documents
git clone https://github.com/Gokoffski-Lab/lab.git
cd lab
git checkout main
```

Until PR #18 is merged, the rat app's launch code is only on the `claude/cool-ptolemy-8xgmvj` branch: run `git checkout claude/cool-ptolemy-8xgmvj` to try it early.

```bash
cd acquisition\behavior-video-3cam
python -m venv .venv
.venv\Scripts\activate
pip install -e ..\..\shared\python
pip install -r requirements.txt
```

### 3.3 Automated tests (no cameras, ~2 min)

```bash
python -m pytest -q
```

**Pass:** `165 passed`. This includes:
- Basler's built-in 3-camera emulator, so pylon works on this PC;
- a 60-second, 3-camera endurance test.

If anything fails here, stop and send me the output.

### 3.4 Can the PC encode 3 videos at once? (~1 min)

This is the biggest hardware risk. Open **three** PowerShell windows and run this in all three at the same time:

```bash
ffmpeg -hide_banner -f lavfi -i testsrc2=s=1280x720:r=60 -t 60 -vf format=gray -c:v h264_qsv -global_quality 18 -pix_fmt nv12 -f null -
```

**Pass:** every window shows `speed=` at **1.0x or more** until the end.

If one falls below 1.0x, set `codec = "libx264"` on one camera in `config.toml` and try again: replace one window's `-c:v h264_qsv -global_quality 18` with `-c:v libx264 -crf 18`. If that still doesn't keep up, lower `fps`.

### 3.5 The app with fake cameras (~10 min)

```bash
python -m app --mock
```

Work through a whole session:

1. **Setup screen:** enter animal ID `F000`, pick a project and initials, then click Start.
   - Preflight should pass.
   - You should see three moving previews and **Sync: OK**.
2. Press **Space** to start a trial. Wait at least 5 s (`min_trial_duration_s`), then press **Space** to stop.
3. During or after a trial, press **E / O / N / V**. The flag chips should light up.
4. **Ctrl+Delete** removes the last trial's files.
5. Record 2–3 more trials, then click **End Session**. The review table should open.
6. Look in `acquisition\behavior-video-3cam\sessions\amblyopia-ferret\sub-F000_ses-<date>\`. You should find:
   - 3 `.mp4` files and 3 `.timestamps.csv` files per trial;
   - one `*_run-NN_video.sync.csv` per trial;
   - `trials.csv`, `camera_stats.csv`, `session_metadata.json` and `acquisition.log`.
7. Open a `.mp4` file. It should show a moving test pattern.
8. In `camera_stats.csv`, `missing_triggers` and `queue_dropped` should be 0.

Note: the session folder can't be reused on the same day for the same animal. For a second run, use a new ID (for example `F001`).

### 3.6 One real camera (~20 min)

1. Open **pylon Viewer** and make sure it finds the camera.
2. Set:
   - Pixel format **Mono8**;
   - Width **1280** and Height **720** (the app refuses other sizes unless you change `[capture]`);
   - exposure shorter than 16 ms (the frame period at 60 fps);
   - **TriggerMode Off** (free-running).
3. Save to **UserSet1** and set **UserSetDefault = UserSet1**.
4. Edit `config.toml` (make a copy first):
   - keep **one** `[[cameras]]` entry with that camera's `serial` and `role = "master"`;
   - delete the other two entries.
5. Run `python -m app` (without `--mock`), then record a 1-minute trial.
   - **Pass:** preflight passes;
   - `acquisition.log` lists the camera's settings;
   - `camera_stats.csv` shows `missing_triggers = 0`;
   - `achieved_fps` in `trials.csv` is close to 60.

### 3.7 All three cameras with hardware trigger

1. Wire the trigger and set each camera in pylon Viewer. The steps are in `BASLER_PLAN.md` under **"3-camera sync"**, Option A (master/slave).
2. Save UserSet1 on every camera.
3. Put back all three `[[cameras]]` entries with their real serials and roles.
4. Run `python -m app`.
   - Preflight checks every camera's trigger role and image size.
   - If it fails, the message says what to change. See the troubleshooting table in `docs/workflows/behavior-video-ferret.md`.

### 3.8 Before the first ferret session

These are the README hardware checklist items:

- [ ] Sync stays **OK** for 10 minutes at 60 fps, with all three cameras recording.
- [ ] A 10-minute trial shows `missing_triggers = 0` and `queue_dropped = 0` for every camera.
- [ ] Flash an LED that all three cameras can see. In `*.sync.csv`, the flash should land on the **same `trigger_index` row** in all three views. This is the real proof of sync.
- [ ] No red **RECORDING ERROR** appears on screen.

---

### 3.9 Rat app (same PC)

The install is the same as in 3.1–3.2, but in its own environment:

```bash
cd $HOME\Documents\lab\acquisition\behavior-video
python -m venv .venv
.venv\Scripts\activate
pip install -e ..\..\shared\python
pip install -r requirements.txt
python -m pytest -q
python -m app --mock
```

- `python -m pytest -q` should report **104 passed**.
- `python -m app --mock` walks through the same flow as 3.5:
  - start a session for `R000`;
  - Space to start a trial; wait more than 5 s, then Space to stop;
  - the flag keys (shown on screen);
  - End Session, which opens the review table.
- Files go to the folder set by `session_root` in `config.toml`.

For a real camera:
1. In pylon Viewer, set Mono8 and Width/Height to match `[capture]` (1280×720), then save UserSet1.
2. Put the camera's `serial` in `config.toml` (`backend = "basler"`).
3. Run `python -m app`.

**Pass:**
- preflight passes;
- a 3-minute trial gives `dropped_frames = 0` in `trials.csv`;
- `achieved_fps` in `trials.csv` is close to 30 (the rat app's `fps`);
- no red **RECORDING ERROR** appears.

## 4. Checking the old folder on the PC

To find out what `$HOME\Documents\Acquisition` is, run this in PowerShell from inside that folder:

```bash
git log --oneline -5
git remote -v
dir
```

- **If the remote is `winstonaluk/deeplabcut` or `dlc-acquisition`:** it's the August version. Rename the folder to something like `Acquisition-OLD` so it's never used by mistake.
- **If it has changes that aren't in the lab repo:** list those files so they can be brought over.
