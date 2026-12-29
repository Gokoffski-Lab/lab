"""CLI entry point.

    python -m app --mock   # synthetic frames, no hardware
    python -m app          # real cameras; vendor per [[cameras]] `backend`
                           # ("basler" = pypylon, "spinnaker" = PySpin)
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from app.config import load_config

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.toml"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="app", description="PDCT acquisition GUI")
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Use MockCamera for every camera instead of the configured backend. No hardware required.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="Path to config.toml (default: config.toml)",
    )
    return parser.parse_args(argv)


def build_window(config, mock: bool, probe_encoders: bool = True):
    """Builds cameras, paradigm and window. Separate from ``main`` so tests
    can construct the full app without entering the Qt event loop."""
    from app.camera_factory import create_cameras
    from app.main_window import MainWindow
    from paradigms.pdct import PDCTParadigm

    if config.active_paradigm != "pdct":
        raise ValueError(f"unknown paradigm {config.active_paradigm!r}; only 'pdct' is available")
    cameras = create_cameras(config.cameras, config.capture, mock=mock)
    paradigm = PDCTParadigm(config.keymap, config.reason_code_labels)
    return MainWindow(config, cameras, paradigm, probe_encoders=probe_encoders)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = load_config(args.config)
    logging.basicConfig(
        level=getattr(logging, config.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    window = build_window(config, mock=args.mock)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
