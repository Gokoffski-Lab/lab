# Open questions / assumptions (behavior-video-3cam)

This subproject was built without access to the acquisition-PC copy of the code
(`C:\Users\gokof\Documents\Acquisition`) or the Amblyopia-Ferret planning notes. The skeleton is
the lab repo's `acquisition/behavior-video/`. Each item below is a default chosen so the code runs;
change it if the plan says otherwise.

| # | Assumption | Where it lives | Change by |
|---|---|---|---|
| 1 | 3× Basler (pypylon), Mono8, global shutter, 1280×720 @ 60 fps | `config.toml` `[capture]`, `[[cameras]]` | config only |
| 2 | Views are `top`, `left`, `right` | `config.toml` `[[cameras]] name` | config only (letters/digits) |
| 3 | Sync = hardware trigger: `top` is master and drives `left`/`right` through an output line. An all-`external` TTL setup is also supported | `config.toml` `role` | config + pylon Viewer UserSet1 |
| 4 | Ferret paradigm is a placeholder: keypress start/stop, reason codes E/O/N/V | `config.toml` `[keymap]`, `paradigms/ferret.py` | config; a code change only if trials should stop on their own |
| 5 | Trial-duration thresholds 5 s min / 10 s suspicious / 600 s max | `config.toml` `[trial_timing]` | config only |
| 6 | Ephys alignment (NeuroShank/NeuroGrid) is a log-only hook | `rig/sync_output.py` | implement `SyncOutput` once the method is decided |
| 7 | **Camera view goes in labnaming's `stim-` slot** (`sub-F001_ses-…_stim-top_run-01_video.mp4`), because labnaming has no view field | `storage/naming.py` | add a `view` field to `shared/python/labnaming.py` + `shared/matlab/lab_filename.m` in a reviewed `shared/` PR, then switch |
| 8 | Trial number → labnaming `run-NN`, so at most 99 trials per session | `config.toml` `max_trials_per_session` | needs the labnaming change above to go higher |
| 9 | Session folders: `<session_root>/<project>/sub-<id>_ses-<date>/`. A second session for the same animal on the same day is refused, as in the PDCT app | `storage/naming.py` | ask if two sessions per day are needed |
| 10 | `trials.csv` keeps the shared schema. `n_frames` = trigger indices with a frame from every camera; `dropped_frames` = all queue drops + missing frames over all cameras. Per-camera detail is in `camera_stats.csv` and `*.sync.csv`, which are local to this subproject | `capture/recording_session.py`, `storage/sync_files.py` | move to `shared/behavior_schema` when an analysis consumer needs them |
| 11 | `analysis/behavior-video/` reads the PDCT naming (`<animal>_<project>_<date>_<initials>_…`), not this app's labnaming names, so it cannot read these sessions yet | — | analysis manifest change when ferret analysis starts |
