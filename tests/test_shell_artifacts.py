from pathlib import Path

from PIL import Image

from harness.common import file_hash, read_json
from harness.project import Project
from harness.service import dispatch
from harness.shell_artifacts import read_shell_picture
from scripts.create_demo import create_demo

TASK_ID = "01_14_1_1"


def test_shell_artifacts_round_trip_and_backfill_preserves_approval(tmp_path):
    study = create_demo(tmp_path / "study")
    path = str(study)
    prepared = dispatch(path, "preprocess", {})
    snapshot = study / ".tfl" / "snapshots" / prepared["snapshot"]
    assert prepared["shell_artifacts"] == {"json_files": 1, "picture_files": 1, "unavailable_pictures": []}

    full = dispatch(path, "get-task", {"tfl_id": TASK_ID})
    compact = dispatch(path, "get-task", {"tfl_id": TASK_ID, "detail": "summary"})
    artifacts = full["shell_artifacts"]
    assert compact["shell_artifacts"] == artifacts
    shell_json = snapshot / "shell_json" / f"{TASK_ID}.json"
    picture = snapshot / "shell_picture" / f"{TASK_ID}.png"
    assert artifacts["json"] == {"path": str(shell_json), "sha256": file_hash(shell_json)}
    assert read_json(shell_json) == full["task"]["shell"]
    assert artifacts["picture"]["path"] == str(picture)
    assert artifacts["picture"]["sha256"] == file_hash(picture)
    with Image.open(picture) as image:
        assert image.format == "PNG"
        assert image.size == (artifacts["picture"]["width"], artifacts["picture"]["height"])
        image.verify()
    project = Project(path)
    task = {"id": TASK_ID, "snapshot": prepared["snapshot"]}
    original_picture = picture.read_bytes()
    assert read_shell_picture(project, task) == original_picture
    picture.write_bytes(original_picture[:-1] + bytes([original_picture[-1] ^ 1]))
    assert read_shell_picture(project, task) is None

    annotation = dispatch(path, "save-spec", {"tfl_id": TASK_ID, "spec": read_json(study / "demo-shell_annotation.json")})
    dispatch(path, "approve-spec", {"tfl_id": TASK_ID, "spec_hash": annotation["spec_hash"], "actor": "test-fixture"})

    # Model a snapshot produced by the preceding workflow version.
    (snapshot / "shell_artifacts.json").unlink()
    shell_json.unlink()
    picture.unlink()
    old = dispatch(path, "get-task", {"tfl_id": TASK_ID})
    assert old["shell_artifacts"]["picture"]["code"] == "PREPROCESS_REQUIRED"
    assert dispatch(path, "preprocess", {})["snapshot"] == prepared["snapshot"]
    after = dispatch(path, "get-task", {"tfl_id": TASK_ID})
    assert after["state"] == "SPEC_APPROVED"
    assert after["spec_hash"] == annotation["spec_hash"]
    assert read_shell_picture(project, task) == original_picture


def test_shell_picture_failure_keeps_structured_shell(tmp_path, monkeypatch):
    def unavailable_renderer(*args):
        raise OSError("synthetic render failure")

    monkeypatch.setattr("harness.reused.shell_picture.render_record", unavailable_renderer)
    study = create_demo(tmp_path / "study")
    prepared = dispatch(str(study), "preprocess", {})
    assert prepared["shell_artifacts"]["json_files"] == 1
    assert prepared["shell_artifacts"]["picture_files"] == 0
    assert prepared["shell_artifacts"]["unavailable_pictures"][0]["code"] == "RENDER_FAILED"
    artifacts = dispatch(str(study), "get-task", {"tfl_id": TASK_ID})["shell_artifacts"]
    assert Path(artifacts["json"]["path"]).is_file()
    assert artifacts["picture"]["status"] == "unavailable"
