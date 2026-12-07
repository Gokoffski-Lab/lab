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
- [ ] Two cameras (Basler + Basler, or Basler + FLIR) stream together.

## Open question: how deep to verify UserSet1

pylon has no single "settings applied" call. Today `load_user_set()` checks
that the load completed, the selector reads back the requested set and
`PixelFormat` is readable, and logs the key values. Comparing exposure, gain,
ROI and frame rate against expected values would need those values in
`config.toml`; revisit once the rig's UserSet1 is settled.
