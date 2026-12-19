# BaslerCamera design notes

`basler_camera.py` is the Basler counterpart of `spinnaker_camera.py`. Both
implement `CameraBackend`; each `[[cameras]]` entry in `config.toml` picks one
with `backend = "basler"` or `backend = "spinnaker"`, and
`app/camera_factory.py` builds it. The Spinnaker scaffold and
`SPINNAKER_PLAN.md` are unchanged and still apply to FLIR cameras.

Unlike the Spinnaker scaffold, this backend is **implemented**: pypylon is on
PyPI and ships a software camera emulator, so the lifecycle and streaming
path are tested with no hardware (`tests/test_basler_camera.py`). What the
emulator cannot show is listed under "Hardware validation checklist" below.

References: the pypylon samples (`samples/grabusinggrabloopthread.py`,
`samples/userset.py`, `samples/grabchunkimage.py`) and the pylon API docs for
`CInstantCamera` / `CImageEventHandler`.

## Prerequisites

1. `pip install pypylon` (in `requirements.txt`). It bundles the pylon
   runtime, so no separate SDK is needed to run the app.
2. Install the **pylon Software Suite** on the rig as well, for **pylon
   Viewer** (where UserSet1 is configured and saved) and, for GigE cameras,
   the **pylon GigE performance filter driver**. Enable jumbo frames on the
   camera NIC. As with FLIR GigE, dropped frames are usually a NIC/driver
   issue before they are an app bug.
3. In pylon Viewer: set exposure, gain, ROI, pixel format (Mono8), frame
   rate and trigger, then save to **UserSet1** and set it as the startup set
   (`UserSetDefault`). Optionally enable chunk mode with the Timestamp chunk.

## Mapping to the Spinnaker plan

| Concern | Spinnaker (PySpin) | Basler (pypylon) |
|---|---|---|
| Process-wide handle | `System.GetInstance()`, needs shared refcount | `TlFactory.GetInstance()`, pylon manages it, no refcount needed |
| Find by serial | iterate `CameraList`, read `DeviceSerialNumber` | `DeviceInfo.SetSerialNumber()` + `CreateFirstDevice(info)` |
| Load settings | `UserSetSelector` + `UserSetLoad` | same node names (SFNC) |
| Event-driven grab | `ImageEventHandler.OnImageEvent` + `BeginAcquisition` | `ImageEventHandler.OnImageGrabbed` + `StartGrabbing(OneByOne, GrabLoop_ProvidedByInstantCamera)` |
| Buffer release | must call `image.Release()` | pylon releases after the handler returns; `GetArray()` copies first |
| HW timestamp | `ChunkData.GetTimestamp()` | `ChunkTimestamp` if enabled, else the stream-header `TimeStamp` (both camera-stamped) |
| Frame ID | `ChunkData.GetFrameID()` | `BlockID` |
| Errors | `PySpin.SpinnakerException` -> `CameraError` | `genicam.GenericException` -> `CameraError` |

## Behavior

- `open()` raises `CameraError` if pypylon is missing or the serial is not
  found. Reads `GevTimestampTickFrequency` when the camera has it (GigE ace
  classic, usually 125 MHz) so timestamps are converted to ns; USB3, ace 2
  and boost cameras already count in ns.
- `load_user_set()` selects the set, executes `UserSetLoad`, waits for
  `IsDone()`, checks the selector reads back the requested set and that
  `PixelFormat` is readable, then logs model, pixel format, size, exposure,
  gain, frame rate and trigger mode. Returns False (never raises) on failure,
  matching the `CameraBackend` contract. It writes no other node
  (invariant 7).
- `start_streaming()` registers the handler (kept on `self`), then starts
  pylon's own grab thread. The handler converts non-Mono8 formats to Mono8,
  builds a `Frame` and calls `on_frame`. Failed grabs are counted and logged;
  exceptions never escape into pylon's thread (invariant 4).
- `sync_info()` reads (never writes) `TriggerSelector`, `TriggerMode`,
  `TriggerSource`, `LineSelector` and `LineSource` for the preflight role check.
- `BlockID` is unwrapped into a monotonic frame ID: on GigE cameras (16-bit
  BlockID) the wrap at 65535 is detected and extended; USB3 64-bit IDs pass
  through. The counter restarts with each `StartGrabbing`.
- `stop_streaming()` calls `StopGrabbing()` and then deregisters the handler.
  `close()` stops, closes and destroys the device. All are idempotent.

## Hardware validation checklist

Run these on the rig with a real camera before relying on it:

- [ ] `UserSet1` loads and the logged values match what was saved in pylon Viewer.
- [ ] Timestamps increase by ~33.3 ms at 30 fps (checks the tick conversion).
- [ ] `BlockID` increases by 1 per frame. On GigE without extended IDs it is
      16-bit and wraps at 65535 (~36 min at 30 fps): confirm trials stay under
      that or that the sidecar consumer tolerates the wrap.
- [ ] No failed grabs over a 10-minute trial at 30 fps; if there are, check
      the filter driver, jumbo frames and `MaxNumBuffer`.
- [ ] Three cameras stream together with sync OK (see "3-camera sync" below).

## Open question: how deep to verify UserSet1

pylon has no single "settings applied" call. Today `load_user_set()` checks
that the load completed, the selector reads back the requested set and
`PixelFormat` is readable, and logs the key values. Comparing exposure, gain,
ROI and frame rate against expected values would need those values in
`config.toml`; revisit once the rig's UserSet1 is settled.


## 3-camera sync

The ferret rig records three views that must be paired frame by frame for 3D
pose. Camera clocks are independent and drift, so pairing relies on a **shared
hardware trigger**: every camera exposes on the same pulse. The app never
writes trigger settings (invariant 7). Set them in pylon Viewer, save them to
UserSet1 on each camera, and set UserSet1 as the startup set. At preflight the
app reads them back and checks them against each camera's `role` in
`config.toml`.

### Option A: master/slave (default config)

One camera (`role = "master"`) free-runs at the frame rate and outputs a pulse
per exposure. The other two (`role = "slave"`) expose on that pulse.

| Camera | pylon Viewer settings (then save to UserSet1) |
|---|---|
| master (`top`) | `TriggerMode = Off`; `AcquisitionFrameRateEnable = On`, `AcquisitionFrameRate = 60`; `LineSelector = <opto/GPIO output line>`, `LineMode = Output`, `LineSource = ExposureActive` (leave that line selected when saving) |
| slaves (`left`, `right`) | `TriggerSelector = FrameStart`, `TriggerMode = On`, `TriggerSource = <input line wired to master's output>`, `TriggerActivation = RisingEdge`; exposure **shorter than** the frame period (16.6 ms at 60 fps) |

Wiring: the master's output line goes to each slave's input line, with a
shared ground. Check the I/O pinout of the camera model: ace USB3 and ace 2
differ, and opto-isolated outputs need a pull-up.

The app starts the slaves first and the master last, so the master's first
pulse is every camera's first frame. It stops the master first.

### Option B: external TTL (`role = "external"` on all three)

A function generator, Arduino/Teensy or DAQ sends a 60 Hz TTL to every
camera's input line. All three cameras: `TriggerSelector = FrameStart`,
`TriggerMode = On`, `TriggerSource = <input line>`. This is the better choice
when ephys has to share the same clock: send the same TTL to the ephys
system's digital input as well (see `rig/sync_output.py`).

### What preflight checks

| Role | Passes when |
|---|---|
| master | `TriggerMode = Off`, and the selected line's `LineSource` (if readable) is one of `ExposureActive`, `FrameTriggerWait`, `ExposureTriggerWait`, `Timer1Active`, `FlashWindow` |
| slave / external | `TriggerMode = On`, `TriggerSelector = FrameStart`, and `TriggerSource` is a hardware line (not `Software`) |

If a camera can't report these nodes, preflight fails unless
`[sync] require_trigger_verified = false`, which downgrades it to a warning.

### How frames are paired

Each frame gets a **trigger index** (`rig/trigger_index.py`). The first frame
after streaming starts is anchored to the rig's first pulse; after that the
index advances by `round(Δt / period)` of that camera's own hardware
timestamps. That is immune to clock offset and drift, and a missed pulse shows
up as a skipped index. Host arrival time is used only to pick the integer
anchor at stream start; it is never recorded as a frame time (invariant 6).

The live sync monitor (`rig/sync_monitor.py`) flags DEGRADED when a camera is
missing indices the others have, or when the spread of the same frame interval
across cameras exceeds `[sync] tolerance_ms` (a free-running camera shows ms of
spread within seconds; triggered cameras agree to µs).

### 3-camera hardware checklist

- [ ] Preflight passes and the log shows the expected trigger nodes per role.
- [ ] Cover all lenses, flash an LED visible to all three cameras: the flash
      lands on one `trigger_index` row in `*_video.sync.csv`.
- [ ] Sync stays OK for a 10-minute trial; `camera_stats.csv` shows 0
      `missing_triggers` and 0 `queue_dropped`.
- [ ] Unplug a slave's trigger cable mid-run: sync goes LOST/DEGRADED within
      `lost_after_s`.
- [ ] Three `h264_qsv` encodes at 720p60 keep up on the HD 630. If not, set
      `codec = "libx264"` on one camera, or lower `fps`.
- [ ] USB3: each camera on its own host controller if possible (three
      720p60 Mono8 streams ≈ 165 MB/s total).
