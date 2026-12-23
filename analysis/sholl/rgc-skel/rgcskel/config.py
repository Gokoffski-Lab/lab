"""Configuration loading with defaults and shallow per-section overrides."""
from __future__ import annotations

import copy
from pathlib import Path

import yaml

DEFAULT_PATH = Path(__file__).resolve().parent / "default.yaml"


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str | Path | None = None, **overrides) -> dict:
    """Load the default config, then a user YAML on top, then keyword overrides."""
    with open(DEFAULT_PATH) as f:
        cfg = yaml.safe_load(f)
    if path is not None:
        with open(path) as f:
            cfg = _merge(cfg, yaml.safe_load(f) or {})
    return _merge(cfg, overrides)


def voxel_zyx(cfg: dict) -> tuple[float, float, float]:
    """Voxel size in array-axis order (z, y, x), micrometres."""
    x, y, z = cfg["voxel_size_um"]
    return float(z), float(y), float(x)
