"""Session directory and trial file names, built with the lab's shared helper
``labnaming.build_filename`` (repo hard rule: names are built by shared code).

See CLAUDE.md "Files and naming":

    <session_root>/<project_name>/sub-<animal>_ses-<YYYYMMDD>/
        session_metadata.json
        trials.csv
        camera_stats.csv
        sub-F001_ses-20261213_stim-top_run-01_video.mp4
        sub-F001_ses-20261213_stim-top_run-01_video.timestamps.csv
        sub-F001_ses-20261213_stim-left_run-01_video.mp4
        ...
        sub-F001_ses-20261213_run-01_video.sync.csv

- ``run-NN`` is the trial number (two digits, so at most 99 per session).
- The camera view is always in the name, because DLC and Anipose flatten
  folders on import. labnaming has no view field yet, so the view goes in the
  ``stim-`` label slot. That is a stopgap, logged in QUESTIONS.md; a ``view``
  field in labnaming is a change to ``shared/`` and needs its own PR.
- Initials and experimental group never appear in names (they are in
  ``session_metadata.json``).
"""

from __future__ import annotations

from pathlib import Path

from labnaming import build_filename


class SessionDirectoryExistsError(FileExistsError):
    """Refusing to overwrite an existing session directory (never allowed)."""


def session_dir_name(animal_id: str, date: str) -> str:
    # Reuse labnaming's validation of sub/ses by building a throwaway name.
    build_filename(animal_id, date, "video", "tmp")
    return f"sub-{animal_id}_ses-{date}"


def session_dir_path(session_root: Path, project_name: str, animal_id: str, date: str) -> Path:
    return Path(session_root) / project_name / session_dir_name(animal_id, date)


def create_session_directory(session_root: Path, project_name: str, animal_id: str, date: str) -> Path:
    """Creates and returns the session directory. Never overwrites."""
    path = session_dir_path(session_root, project_name, animal_id, date)
    if path.exists():
        raise SessionDirectoryExistsError(f"session directory already exists: {path}")
    path.mkdir(parents=True)
    return path


def known_animal_ids(session_root: Path, project_name: str) -> list[str]:
    """Animal IDs with a session in this project, for autocomplete."""
    root = Path(session_root) / project_name
    if not root.is_dir():
        return []
    ids = {
        p.name.split("_", 1)[0].removeprefix("sub-")
        for p in root.iterdir()
        if p.is_dir() and p.name.startswith("sub-")
    }
    return sorted(ids)


def trial_video_filename(animal_id: str, date: str, view: str, trial_number: int, modality: str) -> str:
    return build_filename(animal_id, date, modality, "mp4", stim=view, run=trial_number)


def trial_timestamps_filename(animal_id: str, date: str, view: str, trial_number: int, modality: str) -> str:
    return build_filename(animal_id, date, modality, "timestamps.csv", stim=view, run=trial_number)


def trial_sync_filename(animal_id: str, date: str, trial_number: int, modality: str) -> str:
    """One per trial, all views: the frame-by-trigger alignment table."""
    return build_filename(animal_id, date, modality, "sync.csv", run=trial_number)
