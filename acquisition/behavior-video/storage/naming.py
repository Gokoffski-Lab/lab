"""Session directory and trial file names, built with the lab's shared helper
``labnaming.build_filename`` (repo hard rule: names are built by shared code).

See CLAUDE.md "Files and naming":

    <session_root>/<project_name>/sub-<animal>_ses-<YYYYMMDD>/
        session_metadata.json
        trials.csv
        acquisition.log
        sub-R042_ses-20261228_run-01_video.mp4
        sub-R042_ses-20261228_run-01_video.timestamps.csv

- ``run-NN`` is the trial number (two digits, so at most 99 trials per session).
- With ``filename_include_view_token`` on, the camera view goes in the
  ``stim-`` label slot (``sub-R042_ses-20261228_stim-lateral_run-01_video.mp4``),
  because DLC flattens folders on import. labnaming has no view field yet, so
  this is a stopgap, the same as in ``acquisition/behavior-video-3cam``.
- Experimenter initials and experimental group never appear in names
  (initials are in ``session_metadata.json``).
"""

from __future__ import annotations

from pathlib import Path

from labnaming import build_filename

MAX_TRIALS_PER_SESSION = 99  # labnaming run-NN is two digits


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
    return sorted(
        {
            p.name.split("_", 1)[0].removeprefix("sub-")
            for p in root.iterdir()
            if p.is_dir() and p.name.startswith("sub-")
        }
    )


def _stim(view: str | None, include_view_token: bool) -> str | None:
    if not include_view_token:
        return None
    if not view:
        raise ValueError("view is required when include_view_token is True")
    return view


def trial_video_filename(
    animal_id: str,
    date: str,
    trial_number: int,
    modality: str,
    view: str | None = None,
    include_view_token: bool = False,
) -> str:
    return build_filename(animal_id, date, modality, "mp4", stim=_stim(view, include_view_token), run=trial_number)


def trial_timestamps_filename(
    animal_id: str,
    date: str,
    trial_number: int,
    modality: str,
    view: str | None = None,
    include_view_token: bool = False,
) -> str:
    return build_filename(
        animal_id, date, modality, "timestamps.csv", stim=_stim(view, include_view_token), run=trial_number
    )
