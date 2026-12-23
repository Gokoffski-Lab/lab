"""Stage 4 helper: label drafting. No network and no API key: the gateway is
faked. Tests that build a review project need requirements-draft.txt."""

from __future__ import annotations

import dataclasses
import io
import json
from pathlib import Path

import pandas as pd
import pytest

from pipeline.__main__ import main
from pipeline.config import ConfigError, load_config
from pipeline.contracts import FrameManifestRow
from pipeline.orchestration import STAGE_NAMES
from pipeline.portkey import PortkeyClient, PortkeyError
from pipeline.stages.draft import DraftError, coordinates_for, draft_labels, rank_models, review_image_name
from pipeline.stages.extract import frame_manifest_rows_to_dataframe

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.toml"
KEY = "pk-secret"
UID = "R000_PDCT_20260101_XX_lateral_L_t001"


def _client(*replies):
    """Replays (status, body) pairs, repeating the last; records requests."""
    sent = []

    def send(request):
        sent.append(request)
        status, body = replies[min(len(sent), len(replies)) - 1]
        return status, json.dumps(body).encode()

    return PortkeyClient("https://gateway.test/v1", KEY, send=send, sleep=lambda _: None), sent


def _completion(text, finish="stop"):
    return {"model": "m", "choices": [{"message": {"content": text}, "finish_reason": finish}]}


# -- gateway client --

def test_annotate_request_shape():
    client, sent = _client((200, _completion("{}")))
    client.annotate("@google/gemini-4-neon", "prompt", b"png", {"type": "object"}, max_output_tokens=10)
    headers = {k.lower(): v for k, v in sent[0].header_items()}
    body = json.loads(sent[0].data)
    assert sent[0].full_url == "https://gateway.test/v1/chat/completions"
    assert headers["x-portkey-api-key"] == KEY
    assert headers["x-portkey-debug"] == "false"  # request bodies are not logged
    assert body["response_format"]["json_schema"]["strict"] is True
    assert "reasoning_effort" not in body


def test_retries_rate_limit_then_succeeds():
    client, sent = _client((429, {}), (200, _completion("ok")))
    assert client.annotate("m", "p", b"", {}, max_output_tokens=1)[0] == "ok"
    assert len(sent) == 2


def test_auth_failure_is_not_retried_and_key_is_redacted():
    client, sent = _client((401, {"message": f"bad key {KEY}"}))
    with pytest.raises(PortkeyError) as exc:
        client.list_models()
    assert len(sent) == 1
    assert KEY not in str(exc.value)


def test_truncated_reply_is_an_error():
    client, _ = _client((200, _completion("{", finish="length")))
    with pytest.raises(PortkeyError, match="max_output_tokens"):
        client.annotate("m", "p", b"", {}, max_output_tokens=1)


def test_list_models_stops_when_server_ignores_offset():
    client, sent = _client((200, {"data": [{"id": f"m{i}"} for i in range(100)]}))
    assert len(client.list_models()) == 100
    assert len(sent) == 2


# -- pure helpers and config --

def test_rank_models_best_first_across_separator_styles():
    available = ["@b/us.anthropic.claude-opus-5-5", "@o/gpt-6-2-sol", "@g/gemini-4-neon"]
    ranked = rank_models(available, ("gemini-4-neon", "gpt-6.2-sol", "gpt-6.2-astra"))
    assert ranked == ["@g/gemini-4-neon", "@o/gpt-6-2-sol"]


def test_coordinates_follow_model_family():
    draft = load_config(CONFIG_PATH).draft
    assert coordinates_for(dataclasses.replace(draft, model="@g/gemini-4-neon")) == "normalized_1000"
    assert coordinates_for(dataclasses.replace(draft, model="@o/gpt-6.2-sol")) == "pixels"


def test_review_image_name_rejects_path_separator():
    with pytest.raises(DraftError):
        review_image_name(FrameManifestRow("../x", 1, "kmeans", 1, "f.png"))


def test_config_rejects_definitions_that_do_not_match_scheme(tmp_path):
    bad = tmp_path / "config.toml"
    bad.write_text(CONFIG_PATH.read_text(encoding="utf-8").replace("\nsnout = ", "\nnose = "), encoding="utf-8")
    with pytest.raises(ConfigError, match="keypoint_definitions"):
        load_config(bad)


def test_draft_is_never_part_of_a_chained_run():
    assert "draft" not in STAGE_NAMES


def test_cli_without_key_fails_cleanly(monkeypatch, capsys):
    monkeypatch.delenv("PORTKEY_API_KEY", raising=False)
    assert main(["draft", "--list-models"]) == 1
    assert "PORTKEY_API_KEY" in capsys.readouterr().err


# -- end to end against a fake model --

class _FakeModel:
    """Puts every point at the centre of Gemini's 0..1000 grid."""

    def __init__(self, names):
        self.names, self.prompts, self.sizes = names, [], []

    def annotate(self, model, prompt, image_png, schema, **kwargs):
        from PIL import Image

        self.prompts.append(prompt)
        self.sizes.append(Image.open(io.BytesIO(image_png)).size)
        image_id = prompt.split('image="')[1].split('"')[0]
        point = {"x": 500, "y": 500, "visibility": "visible", "confidence": 0.9}
        reply = {"image": image_id, "instance_id": "animal_1", "keypoints": dict.fromkeys(self.names, point)}
        assert image_id.startswith("frame-")
        return json.dumps(reply), {"returned_model": "gemini-4-neon", "usage": None}


@pytest.fixture
def setup(tmp_path):
    pytest.importorskip("keypoint_draft")
    from PIL import Image

    config = load_config(CONFIG_PATH)
    config = dataclasses.replace(
        config,
        paths=dataclasses.replace(config.paths, derived_root=str(tmp_path / "derived")),
        draft=dataclasses.replace(config.draft, model="@google/gemini-4-neon"),
    )
    rows = []
    for i in range(3):
        path = tmp_path / f"src{i}.png"
        Image.new("RGB", (2048, 1024), (i * 40, 0, 0)).save(path)
        rows.append(FrameManifestRow(UID, i, "kmeans", 1, str(path)))
    (tmp_path / "derived").mkdir()
    frame_manifest_rows_to_dataframe(rows).to_csv(tmp_path / "derived" / "frames_manifest.csv", index=False)
    return config, _FakeModel(config.keypoints.scheme)


def _project(config):
    from keypoint_draft.project import Project

    return Project(Path(config.paths.derived_root) / "label_review" / "frames")


def test_drafts_reach_review_project_in_original_pixels(setup):
    config, model = setup
    result = draft_labels(config, model)
    assert (result.total, result.drafted, result.new_requests, result.needs_attention) == (3, 3, 3, 0)
    assert model.sizes[0] == (1024, 512)  # downscaled before sending
    project = _project(config)
    frame = project.frame(project.state()["frames"][0]["id"])
    assert frame["points"]["snout"]["x"] == pytest.approx(1023.5)
    assert frame["points"]["snout"]["y"] == pytest.approx(511.5)
    assert not frame["reviewed"]  # a person still has to accept it
    index = pd.read_parquet(Path(config.paths.derived_root) / "label_drafts" / "draft_index.parquet")
    assert list(index["frame_index"]) == [0, 1, 2]


def test_identifiers_never_reach_the_model(setup):
    config, model = setup
    draft_labels(config, model)
    assert all("R000" not in p and "src" not in p for p in model.prompts)


def test_limit_then_resume_never_pays_twice(setup):
    config, model = setup
    assert draft_labels(config, model, limit=1).drafted == 1
    assert draft_labels(config, None, dry_run=True).drafted == 1
    assert draft_labels(config, model).new_requests == 2
    assert draft_labels(config, model).new_requests == 0


def test_rerun_keeps_human_corrections_and_review_state(setup):
    config, model = setup
    draft_labels(config, model)
    project = _project(config)
    frame = project.frame(project.state()["frames"][0]["id"])
    fix = {"x": 10.0, "y": 20.0, "visibility": "visible"}
    project.edit(frame["id"], {"revision": frame["revision"], "points": {"snout": fix}, "reviewed": True})
    draft_labels(config, model)
    after = _project(config).frame(frame["id"])
    assert (after["points"]["snout"]["x"], after["reviewed"]) == (10.0, True)


def test_placeholder_model_is_refused(setup):
    config, model = setup
    config = dataclasses.replace(config, draft=dataclasses.replace(config.draft, model="REPLACE_WITH_PORTKEY_MODEL"))
    with pytest.raises(DraftError, match="draft.model"):
        draft_labels(config, model)


def test_reviewed_export_keeps_scheme_and_frame_trace(setup):
    config, model = setup
    draft_labels(config, model)
    project = _project(config)
    frame = project.frame(project.state()["frames"][1]["id"])
    project.edit(frame["id"], {"revision": frame["revision"], "reviewed": True})
    exported = project.export("deeplabcut", "reviewed")
    assert exported["count"] == 1
    frame_map = pd.read_csv(Path(exported["path"]).parent / "frame-map.csv")
    assert list(frame_map["image"]) == [f"{UID}__f000001.png"]
