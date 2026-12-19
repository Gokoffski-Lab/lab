"""Real hardware backend via Basler pylon / pypylon.

Parallel to ``SpinnakerCamera`` (Teledyne FLIR); both implement
``CameraBackend`` and are selected per camera by the ``backend`` key in
config.toml. See BASLER_PLAN.md at the subproject root for the design notes and
the hardware-validation checklist.

Unlike PySpin, pypylon is on PyPI and bundles the pylon runtime, so
``pip install pypylon`` is enough to run this module. It is imported lazily
so the rest of the app (and MockCamera) never needs it. The pylon camera
emulator (``PYLON_CAMEMU=1``) lets the tests exercise this class with no
hardware attached.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from capture.camera_backend import CameraBackend, CameraError, FrameCallback, SyncInfo
from capture.frame import Frame
from capture.frame_id import FrameIdUnwrapper

logger = logging.getLogger(__name__)

_NS_PER_S = 1_000_000_000
_USER_SET_LOAD_TIMEOUT_S = 2.0

# Logged after a UserSet load so session logs record what the camera is
# actually running. Read-only: invariant 7 forbids writing any of these.
_LOGGED_NODES = (
    "DeviceModelName",
    "PixelFormat",
    "Width",
    "Height",
    "ExposureTime",
    "ExposureTimeAbs",
    "Gain",
    "GainRaw",
    "AcquisitionFrameRate",
    "AcquisitionFrameRateAbs",
    "TriggerSelector",
    "TriggerMode",
    "TriggerSource",
    "LineSelector",
    "LineSource",
)

# GigE cameras without extended IDs report a 16-bit BlockID (BASLER_PLAN.md).
_GIGE_BLOCK_ID_BITS = 16


def _import_pylon() -> tuple[Any, Any]:
    """Returns (pylon, genicam). Raises CameraError if pypylon is missing."""
    try:
        from pypylon import genicam, pylon
    except ImportError as exc:
        raise CameraError(
            "pypylon is not installed -- `pip install pypylon` (see BASLER_PLAN.md)"
        ) from exc
    return pylon, genicam


def ticks_to_ns(ticks: int, tick_frequency_hz: int) -> int:
    """Converts a camera timestamp in device ticks to nanoseconds.

    USB3 Vision, ace 2 and boost cameras count in ns (1 GHz). Older GigE
    cameras (ace classic GigE) count at ``GevTimestampTickFrequency``,
    typically 125 MHz. Integer math so long sessions lose no precision.
    """
    if tick_frequency_hz == _NS_PER_S:
        return int(ticks)
    return int(ticks) * _NS_PER_S // int(tick_frequency_hz)


def _read_node(nodemap: Any, genicam: Any, name: str) -> Any | None:
    """Reads a node's value if it exists and is readable, else None."""
    try:
        node = nodemap.GetNode(name)
    except Exception:  # pylon raises if the name is unknown on some models
        return None
    if node is None or not genicam.IsReadable(node):
        return None
    try:
        return node.GetValue()
    except Exception:
        return None


class BaslerCamera(CameraBackend):
    def __init__(self, serial: str) -> None:
        self._serial = serial
        self._is_streaming = False
        self._camera: Any = None  # pylon.InstantCamera once open
        self._handler: Any = None  # kept on self: pylon does not own it
        self._converter: Any = None
        self._tick_frequency_hz = _NS_PER_S
        self._failed_grabs = 0
        self._frame_ids = FrameIdUnwrapper(bits=None)

    # -- lifecycle -----------------------------------------------------------

    def open(self) -> None:
        if self._camera is not None and self._camera.IsOpen():
            return
        pylon, genicam = _import_pylon()
        try:
            # TlFactory is a process-wide singleton managed by pylon itself,
            # so N BaslerCamera instances need no shared refcount (contrast
            # SpinnakerCamera's System lifetime note in SPINNAKER_PLAN.md).
            factory = pylon.TlFactory.GetInstance()
            info = pylon.DeviceInfo()
            info.SetSerialNumber(self._serial)
            device = factory.CreateFirstDevice(info)
            camera = pylon.InstantCamera(device)
            camera.Open()
        except genicam.GenericException as exc:
            raise CameraError(
                f"Basler camera {self._serial!r} not found or failed to open: {exc}"
            ) from exc

        freq = _read_node(camera.GetNodeMap(), genicam, "GevTimestampTickFrequency")
        self._tick_frequency_hz = int(freq) if freq else _NS_PER_S
        # Only GigE cameras expose GevTimestampTickFrequency; their BlockID
        # wraps at 16 bits. USB3 BlockIDs are 64-bit and pass through.
        self._frame_ids = FrameIdUnwrapper(bits=_GIGE_BLOCK_ID_BITS if freq else None)
        self._camera = camera
        logger.info(
            "Opened Basler camera %s (timestamp tick %d Hz)",
            self._serial,
            self._tick_frequency_hz,
        )

    def close(self) -> None:
        if self._camera is None:
            return
        if self._is_streaming:
            self.stop_streaming()
        _, genicam = _import_pylon()
        try:
            if self._camera.IsOpen():
                self._camera.Close()
            self._camera.DestroyDevice()
        except genicam.GenericException as exc:
            logger.warning("Error closing Basler camera %s: %s", self._serial, exc)
        finally:
            self._camera = None

    # -- configuration (load + verify only, invariant 7) ---------------------

    def load_user_set(self, user_set_name: str) -> bool:
        """Loads ``user_set_name`` (e.g. "UserSet1", saved in pylon Viewer).

        Verification: the command completed, the selector reads back the
        requested set, and the stream's pixel format is readable. Deeper
        checks against expected exposure/gain values are rig-specific and
        an open question in BASLER_PLAN.md.
        """
        if self._camera is None:
            logger.error("load_user_set called before open() on %s", self._serial)
            return False
        _, genicam = _import_pylon()
        cam = self._camera
        try:
            cam.UserSetSelector.Value = user_set_name
            cam.UserSetLoad.Execute()
            deadline = time.monotonic() + _USER_SET_LOAD_TIMEOUT_S
            while not cam.UserSetLoad.IsDone():
                if time.monotonic() > deadline:
                    logger.error("UserSetLoad %r timed out on %s", user_set_name, self._serial)
                    return False
                time.sleep(0.01)
            selected = cam.UserSetSelector.Value
        except genicam.GenericException as exc:
            logger.error(
                "UserSet %r failed to load on Basler %s: %s", user_set_name, self._serial, exc
            )
            return False

        if selected != user_set_name:
            logger.error(
                "UserSetSelector reads %r after loading %r on %s",
                selected,
                user_set_name,
                self._serial,
            )
            return False

        nodemap = cam.GetNodeMap()
        values = {
            name: value
            for name in _LOGGED_NODES
            if (value := _read_node(nodemap, genicam, name)) is not None
        }
        if "PixelFormat" not in values:
            logger.error("PixelFormat unreadable after UserSet load on %s", self._serial)
            return False
        logger.info("Loaded %s on Basler %s: %s", user_set_name, self._serial, values)
        return True

    def sync_info(self) -> SyncInfo | None:
        """Reads (never writes) the trigger and I/O line nodes UserSet1 set.

        The line nodes reflect whichever ``LineSelector`` the UserSet left
        selected; save UserSet1 with the master's output line selected so
        this reports it (BASLER_PLAN.md, "3-camera sync").
        """
        if self._camera is None:
            return None
        _, genicam = _import_pylon()
        nodemap = self._camera.GetNodeMap()

        def text(name: str) -> str | None:
            value = _read_node(nodemap, genicam, name)
            return None if value is None else str(value)

        return SyncInfo(
            trigger_mode=text("TriggerMode"),
            trigger_source=text("TriggerSource"),
            trigger_selector=text("TriggerSelector"),
            line_selector=text("LineSelector"),
            line_source=text("LineSource"),
        )

    def frame_size(self) -> tuple[int, int] | None:
        """(Width, Height) the UserSet left on the camera. Read-only."""
        if self._camera is None:
            return None
        _, genicam = _import_pylon()
        nodemap = self._camera.GetNodeMap()
        width = _read_node(nodemap, genicam, "Width")
        height = _read_node(nodemap, genicam, "Height")
        if width is None or height is None:
            return None
        return (int(width), int(height))

    # -- streaming -----------------------------------------------------------

    def start_streaming(self, on_frame: FrameCallback) -> None:
        if self._is_streaming:
            return
        if self._camera is None:
            raise CameraError(f"start_streaming called before open() on {self._serial}")
        pylon, genicam = _import_pylon()

        converter = pylon.ImageFormatConverter()
        converter.OutputPixelFormat = pylon.PixelType_Mono8
        self._converter = converter
        self._frame_ids.reset()  # BlockID restarts with each StartGrabbing
        backend = self

        class _Handler(pylon.ImageEventHandler):
            # Runs on pylon's own grab thread (GrabLoop_ProvidedByInstantCamera):
            # event-driven, not polling (invariant 3).
            def OnImageGrabbed(self, camera: Any, result: Any) -> None:
                backend._on_image_grabbed(result, on_frame)

        handler = _Handler()
        try:
            self._camera.RegisterImageEventHandler(
                handler, pylon.RegistrationMode_ReplaceAll, pylon.Cleanup_None
            )
            self._camera.StartGrabbing(
                pylon.GrabStrategy_OneByOne, pylon.GrabLoop_ProvidedByInstantCamera
            )
        except genicam.GenericException as exc:
            raise CameraError(f"Basler {self._serial} failed to start grabbing: {exc}") from exc
        self._handler = handler
        self._is_streaming = True

    def stop_streaming(self) -> None:
        if not self._is_streaming:
            return
        _, genicam = _import_pylon()
        try:
            self._camera.StopGrabbing()
            self._camera.DeregisterImageEventHandler(self._handler)
        except genicam.GenericException as exc:
            logger.warning("Error stopping Basler %s: %s", self._serial, exc)
        finally:
            self._handler = None
            self._is_streaming = False
            if self._failed_grabs:
                logger.warning(
                    "Basler %s reported %d failed grabs this stream",
                    self._serial,
                    self._failed_grabs,
                )

    def _on_image_grabbed(self, result: Any, on_frame: FrameCallback) -> None:
        # Never let an exception escape into pylon's grab thread: recording
        # integrity must not depend on any one frame (invariant 4).
        try:
            if not result.GrabSucceeded():
                self._failed_grabs += 1
                logger.warning(
                    "Basler %s grab failed: %s", self._serial, result.GetErrorDescription()
                )
                return
            frame = Frame(
                image=self._to_mono8(result),
                hardware_timestamp_ns=ticks_to_ns(self._timestamp_ticks(result), self._tick_frequency_hz),
                frame_id=self._frame_ids.unwrap(result.BlockID),
            )
        except Exception:
            logger.exception("Basler %s: failed to convert grab result", self._serial)
            return
        on_frame(frame)
        # No Release() here: pylon owns and releases the grab result once this
        # handler returns. GetArray() already copied the pixels.

    def _to_mono8(self, result: Any) -> Any:
        from pypylon import pylon

        if result.PixelType == pylon.PixelType_Mono8:
            return result.GetArray()
        return self._converter.Convert(result).GetArray()

    @staticmethod
    def _timestamp_ticks(result: Any) -> int:
        """Camera hardware timestamp (invariant 6), never host time.

        Prefers the chunk timestamp when chunk mode is on in the UserSet,
        otherwise the stream-header timestamp. Both are stamped by the
        camera; neither is host arrival time.
        """
        try:
            chunk = result.ChunkTimestamp
            if chunk.IsReadable():
                return int(chunk.Value)
        except Exception:
            pass
        return int(result.TimeStamp)

    # -- properties ----------------------------------------------------------

    @property
    def serial(self) -> str:
        return self._serial

    @property
    def is_streaming(self) -> bool:
        return self._is_streaming
