"""Stage 4 helper: draft_labels. A vision model places the first set of points;
a person corrects them in the Keypoint Draft editor before any training.

Deliberately NOT in STAGE_REGISTRY: it spends money, sends frames off this
machine, and must be followed by manual review, so `run --from --to` must
never trigger it.

In:  frames_manifest.csv (stage 3)
Out: label_review/frames/                 copies of the frames, named by trial + frame
     label_review/frames.keypoint-draft/  Keypoint Draft project, opened in its editor
     label_drafts/cache/                  one file per paid response, so reruns are free
     label_drafts/draft_index.parquet     one row per frame, plus provenance sidecar

keypoint_draft is imported lazily: only this command needs it.
"""

from __future__ import annotations

import dataclasses
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from pipeline.config import AnalysisConfig, DraftConfig
from pipeline.contracts import DraftIndexRow, FrameManifestRow
from pipeline.portkey import PortkeyClient
from pipeline.provenance import hash_config, hash_file, make_provenance, provenance_path_for
from pipeline.stages.extract import dataframe_to_frame_manifest_rows

STAGE_VERSION = "1.0"
MODEL_PLACEHOLDER = "REPLACE_WITH_PORTKEY_MODEL"
# Must match the instance id Keypoint Draft gives its single subject.
_INSTANCE_ID = "animal_1"


class DraftError(RuntimeError):
    pass


@dataclass(frozen=True)
class DraftResult:
    review_dir: Path
    total: int
    drafted: int  # frames with a draft, new and cached
    new_requests: int
    needs_attention: int  # drafted, but the reply was unusable or partly invalid


def require_draft_config(config: AnalysisConfig) -> DraftConfig:
    if config.draft is None:
        raise DraftError("config has no [draft] section")
    return config.draft


def review_image_name(row: FrameManifestRow) -> str:
    """Traceable to the source trial and frame. Stays on this machine."""
    if Path(row.trial_uid).name != row.trial_uid:
        raise DraftError(f"trial_uid is not usable as a file name: {row.trial_uid!r}")
    return f"{row.trial_uid}__f{row.frame_index:06d}{Path(row.image_path).suffix.lower()}"


def coordinates_for(draft: DraftConfig) -> str:
    """Gemini grounds positions on a 0..1000 grid; other models use pixels."""
    if draft.coordinates != "auto":
        return draft.coordinates
    return "normalized_1000" if "gemini" in draft.model.lower() else "pixels"


def rank_models(models: list[str], preference: tuple[str, ...]) -> list[str]:
    """Available models matching the preference list, best first."""
    ranked = []
    for wanted in preference:
        # Providers differ on separators: gpt-6.2-sol vs gpt-6-2-sol.
        key = wanted.lower().replace(".", "-")
        ranked += [m for m in models if key in m.lower().replace(".", "-") and m not in ranked]
    return ranked


def _editor_config(config: AnalysisConfig, draft: DraftConfig) -> dict[str, Any]:
    """Settings stored in the Keypoint Draft project. The app has no Portkey
    provider; "openrouter" is the only one that accepts a slash-separated
    model ID. The app's own Run model button is not used."""
    return {
        "target": draft.target,
        "prompt": draft.instructions,
        "provider": "openrouter",
        "model": draft.model,
        "effort": draft.reasoning_effort or None,
        "keypoints": [
            {"name": name, "definition": draft.keypoint_definitions[name]}
            for name in config.keypoints.scheme
        ],
        "estimate_occluded": draft.estimate_occluded,
        "report_confidence": draft.report_confidence,
    }


def _load_frames(config: AnalysisConfig) -> tuple[Path, dict[str, FrameManifestRow]]:
    path = Path(config.paths.derived_root) / "frames_manifest.csv"
    if not path.exists():
        raise DraftError(f"{path} not found; stage 3 (extract) has to produce it first")
    frames: dict[str, FrameManifestRow] = {}
    for row in dataframe_to_frame_manifest_rows(pd.read_csv(path, dtype={"trial_uid": str})):
        name = review_image_name(row)
        if name in frames:
            raise DraftError(f"{path} lists {name} more than once")
        frames[name] = row
    if not frames:
        raise DraftError(f"{path} has no frames")
    return path, frames


def _copy_for_review(frames: dict[str, FrameManifestRow], frames_dir: Path) -> None:
    frames_dir.mkdir(parents=True, exist_ok=True)
    for name, row in frames.items():
        target = frames_dir / name
        if not target.exists():
            shutil.copyfile(row.image_path, target)
        elif hash_file(target) != hash_file(Path(row.image_path)):
            # Overwriting would detach the corrections already made on it.
            raise DraftError(f"{target} differs from {row.image_path}; resolve by hand")


def draft_labels(
    config: AnalysisConfig, client: PortkeyClient | None, limit: int | None = None, dry_run: bool = False
) -> DraftResult:
    """Drafts up to `limit` new frames. client may be None only for a dry run."""
    draft = require_draft_config(config)
    if not dry_run and draft.model == MODEL_PLACEHOLDER:
        raise DraftError("set draft.model in config.toml (see `draft --list-models`)")
    try:
        from keypoint_draft.annotate import cache_key, prepare_image, sha256
        from keypoint_draft.project import Project, clean_config
        from keypoint_draft.prompts import protocol
        from keypoint_draft.schema import parse_points, read_json, save_json
    except ImportError as exc:
        raise DraftError("run `pip install -r requirements-draft.txt` first") from exc

    limit = draft.max_new_requests if limit is None else limit
    manifest_path, frames = _load_frames(config)
    root = Path(config.paths.derived_root)
    review_dir, out_dir = root / "label_review" / "frames", root / "label_drafts"
    editor_config = clean_config(_editor_config(config, draft), demo=False)
    definitions = {p["name"]: p["definition"] for p in editor_config["keypoints"]}

    records: dict[str, dict[str, Any]] = {}
    new_requests = 0
    for name, row in frames.items():
        digest, png, transform = prepare_image(
            Path(row.image_path), None, draft.max_side_px, coordinates_for(draft)
        )
        # File names carry animal ID, project and initials: the model sees a neutral ID.
        remote_id = f"frame-{digest[:12]}"
        prompt, schema = protocol(
            remote_id, _INSTANCE_ID, draft.target, draft.target, definitions, transform,
            instructions=draft.instructions, shared_schema="claude" in draft.model.lower(),
            estimate_occluded=draft.estimate_occluded,
            confidence_mode="required" if draft.report_confidence else "off",
        )
        key = cache_key(
            {"model": draft.model, "reasoning_effort": draft.reasoning_effort,
             "structured_output": draft.structured_output, "sent_sha256": sha256(png),
             "transform": transform},
            prompt, schema,
        )
        cache_file = out_dir / "cache" / f"{key}.json"
        if cache_file.exists():
            response = read_json(cache_file)
        elif dry_run or new_requests >= limit:
            continue
        else:
            assert client is not None
            text, metadata = client.annotate(
                draft.model, prompt, png, schema, max_output_tokens=draft.max_output_tokens,
                reasoning_effort=draft.reasoning_effort, structured_output=draft.structured_output,
            )
            new_requests += 1
            response = {"text": text, **metadata}
            save_json(cache_file, response)

        points, status, _ = parse_points(
            response["text"], definitions, remote_id, _INSTANCE_ID, transform,
            estimate_occluded=draft.estimate_occluded, report_confidence=draft.report_confidence,
        )
        width, height = transform["original_size"]
        records[name] = {
            "image": name, "width": width, "height": height,
            "instances": [{"id": _INSTANCE_ID, "keypoints": points}],
            "metadata": {"provider": "portkey", "model": draft.model, "cache_key": key,
                         "returned_model": response["returned_model"], "usage": response["usage"],
                         "image_sha256": digest, "status": status},
        }

    result = DraftResult(
        review_dir=review_dir, total=len(frames), drafted=len(records), new_requests=new_requests,
        needs_attention=sum(r["metadata"]["status"] != "ok" for r in records.values()),
    )
    if dry_run:
        return result

    _copy_for_review(frames, review_dir)
    project = Project(review_dir, initial_config=editor_config)
    project.configure(editor_config)
    for frame in project.state()["frames"]:
        if frame["name"] in records:
            # Drafts and human corrections are stored separately; this never
            # overwrites a correction.
            project.submit(frame["id"], records[frame["name"]], editor_config)

    index = [
        DraftIndexRow(
            trial_uid=frames[name].trial_uid, frame_index=frames[name].frame_index, review_image=name,
            model=draft.model, returned_model=record["metadata"]["returned_model"] or "",
            status=record["metadata"]["status"], cache_key=record["metadata"]["cache_key"],
        )
        for name, record in records.items()
    ]
    index_path = out_dir / "draft_index.parquet"
    index_path.parent.mkdir(parents=True, exist_ok=True)
    columns = [f.name for f in dataclasses.fields(DraftIndexRow)]
    pd.DataFrame([dataclasses.asdict(r) for r in index], columns=columns).to_parquet(index_path, index=False)
    make_provenance(
        "draft_labels", STAGE_VERSION, {"frames_manifest.csv": hash_file(manifest_path)},
        hash_config(dataclasses.asdict(config)),
    ).write_json(provenance_path_for(index_path))
    return result
