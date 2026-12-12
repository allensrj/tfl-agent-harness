import os

import pytest

from harness.common import HarnessError, read_json
from harness.project import Project, initialize
from harness.service import dispatch
from harness.specs import flag_coding_errors
from scripts.create_demo import create_demo
from scripts.extend_attempts import extend


def test_replacing_source_requires_current_revision_at_agent_entry(tmp_path):
    root = create_demo(tmp_path / "study")
    before = dispatch(str(root), "preprocess", {"require_revision": True})
    tracker = next((root / "tracker").glob("*.csv"))
    tracker.write_bytes(tracker.read_bytes() + b"\n")
    with pytest.raises(HarnessError) as err:
        dispatch(str(root), "preprocess", {"require_revision": True})
    assert err.value.code == "INPUT_REVISION_REQUIRED"
    change, = err.value.details["changed_inputs"]
    assert change["name"] == tracker.name and change["previous_sha256"] != change["current_sha256"]
    assert read_json(root / ".tfl/current.json")["snapshot"] == before["snapshot"]
    token = err.value.details["input_revision"]
    tracker.write_bytes(tracker.read_bytes() + b"\n")
    with pytest.raises(HarnessError) as err:
        dispatch(str(root), "preprocess", {"require_revision": True, "accepted_input_revision": token})
    result = dispatch(str(root), "preprocess", {"require_revision": True,
                      "accepted_input_revision": err.value.details["input_revision"]})
    assert result["previous_snapshot"] == before["snapshot"]


def test_no_material_alias_in_writable_draft_directory(tmp_path):
    with pytest.raises(HarnessError, match="work"):
        initialize(str(tmp_path), paths={"data": "work/R/input"})
    with pytest.raises(HarnessError, match="输入目录"):
        initialize(str(tmp_path), paths={"shell": "new_inputs/shell", "pdf": "shell/results"})
    root = create_demo(tmp_path / "study")
    os.link(next((root / "data").iterdir()), root / "work/R/draft.R")
    with pytest.raises(HarnessError, match="硬链接"):
        Project(root)


def test_known_flag_spelling_in_nested_conditions():
    schemas = {"ADAE": {"variables": [{"name": "AESI", "profile": {"levels": ["Yes", "No"]}}]}}
    condition = {"op": "eq", "variable": "AESI", "value": "Y"}
    spec = {"analysis": {"datasets": ["ADAE"]}, "row_definitions": [
        {"condition": {"op": "and", "conditions": [condition]}}]}
    assert "Yes" in flag_coding_errors(spec, schemas)[0]
    condition["value"] = "Yes"
    assert flag_coding_errors(spec, schemas) == []


def test_retry_limit_is_scoped_and_idempotent(tmp_path):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    task = spec["tfl_id"]
    rev = dispatch(str(root), "save-spec", {"spec": spec, "tfl_id": task})["spec_hash"]
    dispatch(str(root), "approve-spec", {"spec_hash": rev, "tfl_id": task})
    for _ in range(2):
        extend(Project(root), task, "sas", rev, 8)
    with pytest.raises(HarnessError, match="版本"):
        extend(Project(root), task, "sas", "stale", 9)
    langs = dispatch(str(root), "tasks", {})["tasks"][0]["languages"]
    assert langs["r"]["remaining_attempts"] == 5
    assert langs["sas"]["remaining_attempts"] == 8


def test_conditional_no_data_cannot_be_mandatory(tmp_path):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    spec["analysis"]["methods"] += " If no data are available, display 'No Data'."
    spec["display"]["required_row_labels"] = ["No Data"]
    with pytest.raises(HarnessError) as err:
        dispatch(str(root), "save-spec", {"spec": spec, "tfl_id": spec["tfl_id"]})
    assert any("No Data" in issue for issue in err.value.details["errors"])
