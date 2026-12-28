# acquisition/

Code that runs **at the rig**: it records, presents stimuli, or exports straight from an instrument.

| Subproject | What | Language | Status |
|---|---|---|---|
| [`behavior-video/`](behavior-video/) | PDCT multi-camera acquisition GUI (analysis: [`../analysis/behavior-video/`](../analysis/behavior-video/)) | Python | ✅ active |
| [`behavior-video-3cam/`](behavior-video-3cam/) | Synchronized 3× Basler acquisition GUI (Amblyopia – Ferrets) | Python | 🧪 experimental |
| [`stimuli/web/`](stimuli/web/) | iPad rat stimulus (flicker / drifting grating), live at `/stimuli/` | HTML/JS (WebGL) | ✅ active |
| [`stimuli/ptb/`](stimuli/ptb/) | Psychtoolbox-3 stimuli for ephys sessions | MATLAB | ⏳ missing code |
| [`ephys/`](ephys/) | Plexon `.pl2` → `.mat` conversion (summaries still missing) | MATLAB | ✅ partial |
| [`erg/`](erg/) | Diagnosys Celeris/Espion export + marker-table parsing | Python | ⏳ to build |

Testing both behavior-video apps on the acquisition PC, step by step: [`TESTING.md`](TESTING.md).

Analysis that runs on already-recorded data goes in [`../analysis/`](../analysis/).
