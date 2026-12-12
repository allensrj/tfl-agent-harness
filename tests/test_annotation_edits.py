from pathlib import Path

import pytest

from harness.common import HarnessError, read_json
from harness.service import dispatch
from harness.shell_annotation import EDITABLE_FIELDS
from harness.store import Store
from scripts.create_demo import create_demo


@pytest.fixture
def draft(tmp_path):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    saved = dispatch(str(root), "save-spec", {"tfl_id": spec["tfl_id"], "spec": spec})
    return root, spec, {"tfl_id": spec["tfl_id"], "spec_hash": saved["spec_hash"]}


def review(root, version, *, decision="approve", **values):
    return dispatch(str(root), "review-spec", {**version, "decision": decision, **values})


def read_task(root, spec):
    return dispatch(str(root), "get-task", {"tfl_id": spec["tfl_id"]})


def test_edit_approval_commits_new_hash_snapshot_and_comment(draft):
    root, spec, original = draft
    revised = review(root, original, edits={
        "table_summary": "Human revised description",
        "counting_method": {**spec["counting_method"], "denominator": "Use nonmissing AGE per arm."},
    }, comment="Reviewed with the study team.")
    assert revised["state"] == "SPEC_APPROVED"
    assert revised["spec_hash"] != original["spec_hash"]

    task = read_task(root, spec)
    approved = task["spec"]
    assert task["spec_hash"] == revised["spec_hash"]
    assert task["spec_approval_feedback"] == "Reviewed with the study team."
    assert approved["table_summary"] == "Human revised description"
    assert approved["analysis"]["denominator"] == approved["counting_method"]["denominator"] == "Use nonmissing AGE per arm."
    assert any(s["field"] == "analysis.denominator" and s["source"] == "USER" for s in approved["sources"])
    path = root / ".tfl/shell_annotations" / f"{spec['tfl_id']}.{revised['spec_hash']}.json"
    assert read_json(path) == approved
    html = Path(revised["shell_annotation_archive"]["path"]).read_text()
    assert revised["spec_hash"] in html and "Human revised description" in html
    with pytest.raises(HarnessError) as stale:
        review(root, original, edits={"table_summary": "Stale client"})
    assert stale.value.code == "SPEC_CHANGED"


def test_return_persists_valid_edits_and_feedback_without_approval(draft):
    root, spec, original = draft
    result = review(root, original, decision="request_changes",
                    edits={"table_summary": "Retain reviewer changes"}, comment="Complete row logic.")
    task = read_task(root, spec)
    assert result["state"] == "SPEC_CHANGES_REQUESTED" and task["spec_hash"] != original["spec_hash"]
    assert task["spec_review_feedback"] == "Complete row logic."
    assert task["spec_approval_feedback"] is None
    assert task["spec"]["table_summary"] == "Retain reviewer changes"
    assert task["shell_annotation_archive"] is None
    assert not list((root / "output/shell_annotation").glob("*.html"))


def test_single_matching_treatment_and_population_edits_sync_execution_contract(draft):
    root, spec, original = draft
    edits = {
        "column_variables": [{**spec["column_variables"][0], "variable": "SEX", "usage": "Group by SEX"}],
        "filter_variables": [{"variable": "SAFFL", "dataset": "ADSL",
                              "condition": {"op": "in", "variable": "SAFFL", "values": ["Y", "N"]}}],
    }
    review(root, original, edits=edits)
    updated = read_task(root, spec)["spec"]
    assert updated["analysis"]["treatment"]["variable"] == "SEX"
    assert updated["analysis"]["population"]["values"] == ["Y", "N"]
    source_fields = {s["field"] for s in updated["sources"] if s["source"] == "USER"}
    assert {"analysis.treatment", "analysis.population"} <= source_fields


def test_ambiguous_groups_and_free_text_filter_keep_structure_for_review(draft):
    root, spec, original = draft
    edits = {
        "column_variables": [{**spec["column_variables"][0], "variable": "FAMILY"},
                             {**spec["column_variables"][0], "variable": "SEX"}],
        "filter_variables": [{**spec["filter_variables"][0],
                              "condition": {"op": "expr", "text": "Determine safety population with the team."}}],
    }
    review(root, original, edits=edits)
    updated = read_task(root, spec)["spec"]
    assert updated["analysis"] == spec["analysis"]
    assert updated["column_variables"] == edits["column_variables"]
    assert updated["filter_variables"] == edits["filter_variables"]


@pytest.mark.parametrize("edits", [
    {"display": {"orientation": "portrait"}},
    {"column_variables": [{"variable": "TRT01A", "usage": "group missing a dataset"}]},
    {"source_datasets": [{"file_name": "elsewhere.xpt", "sas_member": "ADSL"}]},
    {"row_definitions": [{"row_label": "Bad DSL", "variables": ["AGE"], "condition": ""}]},
])
def test_invalid_edits_leave_original_draft_untouched(draft, edits):
    root, spec, original = draft
    with pytest.raises(HarnessError) as invalid:
        review(root, original, edits=edits)
    assert invalid.value.code == "SHELL_ANNOTATION_INVALID"
    task = read_task(root, spec)
    assert task["spec_hash"] == original["spec_hash"] and task["state"] == "SPEC_READY"
    assert list((root / "output/shell_annotation").iterdir()) == []


def test_unchanged_legacy_spec_can_be_approved_with_comment(draft):
    root, spec, _ = draft
    legacy = {key: value for key, value in spec.items() if key not in EDITABLE_FIELDS}
    original = dispatch(str(root), "save-spec", {"tfl_id": spec["tfl_id"], "spec": legacy})
    result = review(root, original, comment="Approved legacy annotation.")
    task = read_task(root, spec)
    assert task["spec"] == legacy
    assert result["spec_hash"] == original["spec_hash"]
    assert task["spec_approval_feedback"] == "Approved legacy annotation."


def test_editor_roundtrip_preserves_hash_for_optional_blanks_and_hidden_values(draft):
    root, spec, _ = draft
    spec["source_datasets"] = [{"sas_member": "ADSL", "role": None, "internal_note": "retain"}]
    spec["column_variables"][0].pop("label", None)
    spec["row_definitions"][0]["internal_note"] = "retain"
    original = dispatch(str(root), "save-spec", {"tfl_id": spec["tfl_id"], "spec": spec})
    edits = {
        "source_datasets": [{"sas_member": "ADSL", "file_name": ""}],
        "column_variables": [{**spec["column_variables"][0], "label": ""}],
        "row_definitions": [{k: v for k, v in row.items() if k != "internal_note"} for row in spec["row_definitions"]],
    }
    result = review(root, original, edits=edits)
    assert result["spec_hash"] == original["spec_hash"]
    assert read_task(root, spec)["spec"] == spec


def test_insert_and_delete_preserve_hidden_content_on_unchanged_rows(draft):
    root, spec, _ = draft
    spec["row_definitions"][1]["internal_note"] = "retain"
    original = dispatch(str(root), "save-spec", {"tfl_id": spec["tfl_id"], "spec": spec})
    kept = {k: v for k, v in spec["row_definitions"][1].items() if k != "internal_note"}
    appended = {"row_label": "New row", "variables": ["AGE"], "condition": {"op": "not_missing", "variable": "AGE"}}
    result = review(root, original, edits={"row_definitions": [kept, appended]})
    assert result["spec_hash"] != original["spec_hash"]
    assert read_task(root, spec)["spec"]["row_definitions"] == [spec["row_definitions"][1], appended]


def test_edited_approval_rolls_back_all_file_changes_on_commit_failure(draft, monkeypatch):
    root, spec, original = draft
    output = root / "output/code/R" / f"{spec['tfl_id']}.R"
    output.write_text("old output")
    previous_revisions = sorted((root / ".tfl/shell_annotations").glob("*.json"))

    def interruption(*args, **kwargs):
        raise RuntimeError("DB approval commit failed")

    with monkeypatch.context() as patch:
        patch.setattr(Store, "approve", interruption)
        with pytest.raises(RuntimeError, match="DB approval commit failed"):
            review(root, original, edits={"table_summary": "Interrupted human revision"})
    assert read_task(root, spec)["spec_hash"] == original["spec_hash"]
    assert sorted((root / ".tfl/shell_annotations").glob("*.json")) == previous_revisions
    assert output.read_text() == "old output"
    assert list((root / "output/shell_annotation").iterdir()) == []
