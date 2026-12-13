"""Loads and validates config.toml into typed dataclasses.

Every threshold, path, keybinding, and encoder setting the app uses comes
through :class:`AppConfig`. Nothing downstream should read config.toml
directly (CLAUDE.md invariant 9, "Config over literals").

Validation is strict for the multi-camera parts, because a mistake there
(two cameras with the same view name, two masters) silently ruins a session's
3D data rather than failing loudly.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path


class ConfigError(ValueError):
    """config.toml is missing a required key or holds an invalid value."""


CAMERA_BACKENDS = ("basler", "spinnaker")
CAMERA_ROLES = ("master", "slave", "external")

# View names go into file names through shared/python/labnaming.py, which only
# allows letters and digits in a label.
_VIEW_NAME_RE = re.compile(r"^[A-Za-z0-9]+$")

# labnaming's run-NN field is two digits; the trial number goes there.
MAX_TRIALS_LIMIT = 99


@dataclass(frozen=True)
class CameraConfig:
    serial: str
    name: str  # view name, e.g. "top"; letters and digits only
    user_set: str
    backend: str  # "basler" (pypylon) or "spinnaker" (PySpin); see app/camera_factory.py
    role: str = "external"  # "master" | "slave" | "external"; see CLAUDE.md "Multi-camera sync"
    codec: str | None = None  # per-camera override of [encoder] codec


@dataclass(frozen=True)
class CaptureConfig:
    fps: int
    width: int
    height: int
    queue_maxsize: int
    preview_fps: int
    preroll_buffer_s: float


@dataclass(frozen=True)
class EncoderConfig:
    codec: str
    fallback_codec: str
    crf: int
    pixel_format: str


@dataclass(frozen=True)
class SyncConfig:
    tolerance_ms: float  # max spread of the same frame interval across cameras
    window_s: float  # how far back the live sync status looks
    lost_after_s: float  # a camera silent this long = sync lost
    stop_wait_s: float  # at trial stop, how long to wait for lagging cameras
    require_trigger_verified: bool  # fail preflight if trigger settings can't be confirmed


@dataclass(frozen=True)
class TrialTimingConfig:
    min_trial_duration_s: float
    suspicious_duration_s: float
    max_trial_duration_s: float


@dataclass(frozen=True)
class MetadataConfig:
    projects: tuple[str, ...]
    experimenter_initials: tuple[str, ...]
    animal_id_regex: str


@dataclass(frozen=True)
class StorageConfig:
    session_root: str
    min_free_gb: float
    modality: str  # labnaming modality for trial videos (from shared/vocab.json)
    max_trials_per_session: int


@dataclass(frozen=True)
class StagingConfig:
    target_path: str
    checksum_algorithm: str


@dataclass(frozen=True)
class AppConfig:
    version: str
    rig_id: str
    cameras: tuple[CameraConfig, ...]
    capture: CaptureConfig
    encoder: EncoderConfig
    sync: SyncConfig
    active_paradigm: str
    trial_timing: TrialTimingConfig
    keymap: dict[str, str]  # key -> reason_code
    reason_code_labels: dict[str, str]  # reason_code -> human label
    metadata: MetadataConfig
    storage: StorageConfig
    staging: StagingConfig
    log_level: str

    def codec_for(self, camera: CameraConfig) -> str:
        return camera.codec or self.encoder.codec


_REQUIRED_TOP_LEVEL = (
    "app",
    "cameras",
    "capture",
    "encoder",
    "sync",
    "paradigm",
    "trial_timing",
    "keymap",
    "reason_code_labels",
    "metadata",
    "storage",
    "staging",
    "logging",
)


def validate_cameras(cameras: tuple[CameraConfig, ...], where: str = "config") -> None:
    """Raises ConfigError unless the camera list describes a usable rig."""
    if not cameras:
        raise ConfigError(f"{where}: [[cameras]] must list at least one camera")

    for cam in cameras:
        if cam.backend not in CAMERA_BACKENDS:
            raise ConfigError(
                f"{where}: camera {cam.name!r} has backend {cam.backend!r}; "
                f"expected one of {CAMERA_BACKENDS}"
            )
        if cam.role not in CAMERA_ROLES:
            raise ConfigError(
                f"{where}: camera {cam.name!r} has role {cam.role!r}; expected one of {CAMERA_ROLES}"
            )
        if not _VIEW_NAME_RE.match(cam.name):
            raise ConfigError(
                f"{where}: camera name {cam.name!r} must be letters and digits only "
                "(it goes into file names via labnaming)"
            )

    for attr in ("name", "serial"):
        values = [getattr(c, attr) for c in cameras]
        dupes = sorted({v for v in values if values.count(v) > 1})
        if dupes:
            raise ConfigError(f"{where}: duplicate camera {attr}(s): {dupes}")

    roles = [c.role for c in cameras]
    masters = roles.count("master")
    if "external" in roles and len(set(roles)) > 1:
        raise ConfigError(
            f"{where}: mix of 'external' and master/slave roles; use one trigger scheme for the whole rig"
        )
    if "external" not in roles and masters != 1:
        raise ConfigError(f"{where}: master/slave rig needs exactly one 'master' camera, found {masters}")


def load_config(path: str | Path) -> AppConfig:
    """Parses and validates config.toml. Raises ConfigError on any missing key.

    Deliberately fails loudly rather than falling back to a hardcoded
    default for a *missing table*: defaults belong in config.toml itself,
    not in this loader, so every threshold stays editable in one place.
    """
    path = Path(path)
    raw = tomllib.loads(path.read_text(encoding="utf-8"))

    missing = [k for k in _REQUIRED_TOP_LEVEL if k not in raw]
    if missing:
        raise ConfigError(f"{path}: missing top-level keys: {missing}")

    try:
        cameras = tuple(
            CameraConfig(
                serial=str(c["serial"]),
                name=c["name"],
                user_set=c["user_set"],
                backend=c["backend"],
                role=c["role"],
                codec=c.get("codec") or None,
            )
            for c in raw["cameras"]
        )
    except KeyError as exc:
        raise ConfigError(f"{path}: a [[cameras]] entry is missing {exc}") from exc
    validate_cameras(cameras, where=str(path))

    try:
        storage = StorageConfig(**raw["storage"])
        config = AppConfig(
            version=raw["app"]["version"],
            rig_id=raw["app"]["rig_id"],
            cameras=cameras,
            capture=CaptureConfig(**raw["capture"]),
            encoder=EncoderConfig(**raw["encoder"]),
            sync=SyncConfig(**raw["sync"]),
            active_paradigm=raw["paradigm"]["active"],
            trial_timing=TrialTimingConfig(**raw["trial_timing"]),
            keymap=dict(raw["keymap"]),
            reason_code_labels=dict(raw["reason_code_labels"]),
            metadata=MetadataConfig(
                projects=tuple(raw["metadata"]["projects"]),
                experimenter_initials=tuple(raw["metadata"]["experimenter_initials"]),
                animal_id_regex=raw["metadata"]["animal_id_regex"],
            ),
            storage=storage,
            staging=StagingConfig(**raw["staging"]),
            log_level=raw["logging"]["level"],
        )
    except (KeyError, TypeError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc

    if not 1 <= storage.max_trials_per_session <= MAX_TRIALS_LIMIT:
        raise ConfigError(
            f"{path}: storage.max_trials_per_session must be 1-{MAX_TRIALS_LIMIT} "
            "(trial number is the two-digit run-NN in labnaming file names)"
        )
    missing_labels = set(config.keymap.values()) - set(config.reason_code_labels)
    if missing_labels:
        raise ConfigError(f"{path}: [reason_code_labels] missing {sorted(missing_labels)}")
    return config
