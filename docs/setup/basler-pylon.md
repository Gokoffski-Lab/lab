# Basler cameras / pylon

Used by the PDCT acquisition GUI ([Behavior video](../workflows/behavior-video-pdct.md)). Basler is the
default camera backend. FLIR cameras still work through [Spinnaker](blackfly-spinnaker.md).

## Install
1. `pip install -r acquisition/requirements.txt` installs **pypylon**, which bundles the pylon runtime.
2. Install the **pylon Software Suite** from Basler as well. It gives you **pylon Viewer** and, for GigE
   cameras, the **GigE performance filter driver**. Turn on jumbo frames on the camera's network card.

## Camera settings
- In pylon Viewer, set exposure, gain, ROI, pixel format (**Mono8**), frame rate and trigger.
- Save them to **UserSet1** and make it the startup set. The app loads UserSet1 at startup, checks it
  loaded, and logs the values. It never changes camera settings itself.
- Optional: turn on chunk mode with the Timestamp chunk. Without it the app uses the frame header
  timestamp, which also comes from the camera.

## Config
In `acquisition/config.toml`, each `[[cameras]]` entry sets its SDK:

```toml
[[cameras]]
serial = "REPLACE_WITH_CAMERA_SERIAL"
name = "lateral"
user_set = "UserSet1"
backend = "basler"      # or "spinnaker" for a FLIR camera
```

## Test without a camera
`pytest` runs the Basler backend against pylon's built-in camera emulator (`PYLON_CAMEMU=1`).

Design notes and the first-run hardware checklist: `acquisition/behavior-video/acquisition/acquisition/BASLER_PLAN.md`.

!!! note "TODO"
    Add the camera model(s), NIC settings and GPIO trigger wiring for Plexon sync once the rig is set up.
