from base64 import b64decode
from pathlib import Path
import re

import pytest

from harness.common import HarnessError, atomic_json, file_hash, read_json
from harness.project import Project, initialize
from harness.service import dispatch
from harness.store import Store
from scripts.create_demo import create_demo


def prepared_study(tmp_path, *, archive_directory=None):
    root = create_demo(tmp_path / "study")
    if archive_directory:
        initialize(str(root), paths={"shell_annotation": archive_directory})
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    return root, spec


def save(root, spec):
    result = dispatch(str(root), "save-spec", {"tfl_id": spec["tfl_id"], "spec": spec})
    return {"tfl_id": spec["tfl_id"], "spec_hash": result["spec_hash"]}


def test_confirmed_review_publishes_offline_html_and_preserves_revisions(tmp_path):
    root, spec = prepared_study(tmp_path)
    export = root / "output/shell_annotation"
    assert export.is_dir()
    draft = save(root, spec)
    dispatch(str(root), "review-spec", {**draft, "decision": "request_changes", "comment": "Check the title again."})
    assert list(export.iterdir()) == []

    spec["display"]["title"] += " <script>x</script>"
    revised = save(root, spec)
    confirmed = dispatch(str(root), "review-spec", {**revised, "decision": "approve"})
    archive = confirmed["shell_annotation_archive"]
    path = Path(archive["path"])
    assert confirmed["state"] == "SPEC_APPROVED"
    assert path.parent == export and file_hash(path) == archive["sha256"]
    html = path.read_text()
    task = dispatch(str(root), "get-task", {"tfl_id": spec["tfl_id"]})
    assert task["shell_annotation_archive"] == archive
    assert revised["spec_hash"] in html and task["snapshot"] in html and "localhost-review" in html
    assert "表壳截图对照" in html and "标注 JSON" in html and "已确认" in html
    assert all(value not in html for value in ("<form", "<script>", "/review/", "确认此表标注"))
    assert "&lt;script&gt;x&lt;/script&gt;" in html
    png = re.search(r'src="data:image/png;base64,([^"]+)"', html)
    assert png and b64decode(png[1]) == Path(task["shell_artifacts"]["picture"]["path"]).read_bytes()
    assert dispatch(str(root), "approve-spec", revised)["shell_annotation_archive"] == archive

    spec["display"]["title"] = "Revised display"
    other = save(root, spec)
    with pytest.raises(HarnessError, match="已更新"):
        dispatch(str(root), "review-spec", {**revised, "decision": "approve"})
    assert path.read_text() == html
    new_path = Path(dispatch(str(root), "approve-spec", other)["shell_annotation_archive"]["path"])
    assert new_path != path and new_path.is_file() and file_hash(path) == archive["sha256"]


def test_archive_backfill_uses_original_approval_and_supports_custom_path(tmp_path):
    root, spec = prepared_study(tmp_path, archive_directory="artifacts/approved")
    draft = save(root, spec)
    project = Project(root)
    store = Store(project.state)
    try:
        store.approve(spec["tfl_id"], draft["spec_hash"], "historical-review")
        before = store.task(spec["tfl_id"])
    finally:
        store.close()

    result = dispatch(str(root), "preprocess", {})["shell_annotation_archives"]
    export = root / "artifacts/approved"
    assert result == {"directory": str(export), "exported": 1, "errors": []}
    path, = export.glob("*.html")
    assert "historical-review" in path.read_text() and before["approved_at"] in path.read_text()
    assert dispatch(str(root), "preprocess", {})["shell_annotation_archives"]["exported"] == 0
    store = Store(project.state)
    try:
        assert store.task(spec["tfl_id"]) == before
    finally:
        store.close()


def test_legacy_pdf_directory_can_be_parent_of_annotation_archive(tmp_path):
    root = create_demo(tmp_path / "study")
    config_path = root / "tfl-project.json"
    config = read_json(config_path)
    config.pop("output_layout")
    config["paths"] = {"pdf": "output", "r": "programs/R", "sas": "programs/SAS", "xpt": "xpt"}
    atomic_json(config_path, config)
    assert Project(root).output_directory("pdf", "r") == root / "output"
    assert Project(root).paths["shell_annotation"] == root / "output/shell_annotation"


def test_archive_rolls_back_if_approval_commit_fails(tmp_path, monkeypatch):
    root, spec = prepared_study(tmp_path)
    draft = save(root, spec)
    with monkeypatch.context() as patch:
        def interruption(*args, **kwargs):
            raise RuntimeError("approval interrupted")
        patch.setattr(Store, "approve", interruption)
        with pytest.raises(RuntimeError, match="approval interrupted"):
            dispatch(str(root), "approve-spec", draft)
    assert not (root / ".tfl/file-change.json").exists()
    assert not list((root / "output/shell_annotation").glob("*.html"))
    task = dispatch(str(root), "get-task", {"tfl_id": spec["tfl_id"]})
    assert task["state"] == "SPEC_READY" and task["shell_annotation_archive"] is None
    assert dispatch(str(root), "approve-spec", draft)["state"] == "SPEC_APPROVED"
