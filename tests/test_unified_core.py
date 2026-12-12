"""Tests for unified Core Phase 2 enhancements:
- row_definitions (row_id, incremental update_rows, row_draft_token, SHELL_ROW_COVERAGE)
- treatment (multi-candidate discovery, equivalent_planned_groups, TREATMENT_SELECTION_INVALID)
- work_context (detail='annotation' with variables=[], detail='repair')
- governance (changed_inputs vs changed_dependencies, supplemental_evidence preserving approval)
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
import pytest

from harness.cli import handle as cli_handle
from harness.common import HarnessError, read_json
from harness.row_definitions import shell_rows_with_ids
from harness.service import dispatch
from harness.treatment import build_treatment_context, validate_treatment_selection
from scripts.create_demo import create_demo


def test_incremental_row_drafts_optimistic_lock_and_merge(tmp_path):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    tfl_id = spec["tfl_id"]

    # Fetch annotation projection to get deterministic row_ids and initial row_draft_token
    ann = dispatch(str(root), "get-task", {"tfl_id": tfl_id, "detail": "annotation"})
    assert ann["task_detail"] == "annotation"
    body_rows = ann["shell"]["table"]["body_rows"]
    assert len(body_rows) >= 2
    token0 = ann["row_draft"]["row_draft_token"]
    assert ann["row_draft"]["remaining_count"] == len(body_rows)

    # Reject stale token
    with pytest.raises(HarnessError) as stale:
        dispatch(str(root), "update-rows", {"tfl_id": tfl_id, "row_draft_token": "wrong-token", "rows": {}})
    assert stale.value.code == "ROW_DRAFT_CHANGED"
    assert stale.value.details["current_row_draft_token"] == token0

    # Reject unknown row_id and unknown variable
    with pytest.raises(HarnessError) as bad_id:
        dispatch(str(root), "update-rows", {
            "tfl_id": tfl_id,
            "row_draft_token": token0,
            "rows": {"row_999": {"variables": ["AGE"], "condition": {"op": "not_missing", "variable": "AGE"}}},
        })
    assert bad_id.value.code == "SHELL_ROW_COVERAGE"

    with pytest.raises(HarnessError) as bad_var:
        dispatch(str(root), "update-rows", {
            "tfl_id": tfl_id,
            "row_draft_token": token0,
            "rows": {body_rows[0]["row_id"]: {"variables": ["NO_SUCH_VAR"], "condition": {"op": "not_missing", "variable": "AGE"}}},
        })
    assert bad_var.value.code == "SHELL_ROW_COVERAGE"

    # Draft first half of rows
    first = body_rows[0]
    step1 = dispatch(str(root), "update-rows", {
        "tfl_id": tfl_id,
        "row_draft_token": token0,
        "rows": {
            first["row_id"]: (
                {"row_kind": "header", "variables": [], "condition": None}
                if not first["has_values"]
                else {"variables": ["AGE"], "condition": {"op": "not_missing", "variable": "AGE"}}
            )
        },
    })
    token1 = step1["row_draft_token"]
    assert token1 != token0
    assert step1["drafted_count"] == 1
    assert step1["remaining_count"] == len(body_rows) - 1

    # Saving with incomplete row draft fails with SHELL_ROW_COVERAGE listing missing rows
    spec_without_rows = {k: v for k, v in spec.items() if k != "row_definitions"}
    resp_incomplete = cli_handle({
        "project_root": str(root),
        "operation": "save-shell-annotation",
        "payload": {"tfl_id": tfl_id, "row_draft_token": token1, "shell_annotation": spec_without_rows},
    })
    assert resp_incomplete["ok"] is False
    assert resp_incomplete["error"]["code"] == "SHELL_ROW_COVERAGE"
    assert len(resp_incomplete["error"]["missing_rows"]) == len(body_rows) - 1

    # Complete remaining rows using list format
    remaining_updates = [
        (
            {"row_id": r["row_id"], "row_kind": "header", "variables": [], "condition": None}
            if not r["has_values"]
            else {"row_id": r["row_id"], "variables": ["AGE"], "condition": {"op": "not_missing", "variable": "AGE"}}
        )
        for r in body_rows[1:]
    ]
    step2 = dispatch(str(root), "update-rows", {
        "tfl_id": tfl_id,
        "row_draft_token": token1,
        "rows": remaining_updates,
    })
    assert step2["remaining_count"] == 0
    token2 = step2["row_draft_token"]

    # Save shell_annotation omitting row_definitions + passing latest row_draft_token
    resp_ok = cli_handle({
        "project_root": str(root),
        "operation": "save-shell-annotation",
        "payload": {"tfl_id": tfl_id, "row_draft_token": token2, "shell_annotation": spec_without_rows},
    })
    assert resp_ok["ok"] is True
    saved_task = dispatch(str(root), "get-task", {"tfl_id": tfl_id, "detail": "full"})
    saved_ids = [r["row_id"] for r in saved_task["spec"]["row_definitions"]]
    assert saved_ids == [r["row_id"] for r in body_rows]


def test_duplicate_row_id_in_inline_spec_rejected(tmp_path):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    tfl_id = spec["tfl_id"]
    rows = shell_rows_with_ids(dispatch(str(root), "get-task", {"tfl_id": tfl_id, "detail": "full"})["task"]["shell"])
    dup_spec = deepcopy(spec)
    dup_spec["row_definitions"] = [
        {"row_id": rows[0]["row_id"], "row_label": rows[0]["row_label"], "variables": ["AGE"], "condition": {"op": "not_missing", "variable": "AGE"}},
        {"row_id": rows[0]["row_id"], "row_label": rows[0]["row_label"], "variables": ["AGE"], "condition": {"op": "not_missing", "variable": "AGE"}},
    ]
    with pytest.raises(HarnessError) as err:
        dispatch(str(root), "save-spec", {"tfl_id": tfl_id, "spec": dup_spec})
    assert err.value.code == "SHELL_ROW_COVERAGE"


def test_treatment_context_equivalent_planned_groups_and_validation():
    task_payload = {
        "shell": {
            "analysis_population": "Intent-to-Treat Population",
            "title": {"text": "Demographics", "population": "ITT Population"},
            "treatment_groups": ["Placebo", "KarXT", "Total"],
        },
        "schemas": {
            "ADSL": {
                "variables": [
                    {"name": "TRT01P", "label": "Planned Treatment P1", "profile": {"levels": ["Placebo", "KarXT 100mg", "KarXT 125mg"]}},
                    {"name": "TRT02P", "label": "Planned Treatment P2", "profile": {"levels": ["Placebo", "KarXT 100mg"]}},
                    {"name": "TRT01A", "label": "Actual Treatment P1", "profile": {"levels": ["Placebo", "KarXT 100mg", "KarXT 125mg"]}},
                ]
            }
        },
        "define": {"datasets": [{"name": "ADSL", "variables": [{"name": "TRT01P", "derivation": "Planned arm in Period 1"}]}]},
    }
    ctx = build_treatment_context(task_payload)
    assert ctx["multi_candidate"] is True
    assert ctx["population_cue"] == "itt_or_randomized"
    eq = ctx["equivalent_planned_groups"]
    assert eq is not None and eq["applicable"] is True
    assert eq["earliest_candidate"] == "ADSL.TRT01P"
    assert "ADSL.TRT01P" in eq["equivalent_variables"] and "ADSL.TRT02P" in eq["equivalent_variables"]

    # Valid selection with dose pooling succeeds
    valid_spec = {
        "analysis": {
            "treatment": {
                "dataset": "ADSL",
                "variable": "TRT01P",
                "selection": {
                    "basis": "planned",
                    "period": 1,
                    "display_labels": {"Placebo": "Placebo", "KarXT 100mg": "KarXT", "KarXT 125mg": "KarXT"},
                    "evidence": [{"source": "DEFINE", "location": "ADSL.TRT01P", "quote": "Planned arm in Period 1"}],
                },
            }
        }
    }
    assert validate_treatment_selection(valid_spec, task_payload) == []

    # Basis mismatch (TRT01A is actual, not planned)
    bad_basis = deepcopy(valid_spec)
    bad_basis["analysis"]["treatment"]["variable"] = "TRT01A"
    with pytest.raises(HarnessError) as e1:
        validate_treatment_selection(bad_basis, task_payload)
    assert e1.value.code == "TREATMENT_SELECTION_INVALID"

    # Period mismatch (TRT01P is period 1, not 2)
    bad_period = deepcopy(valid_spec)
    bad_period["analysis"]["treatment"]["selection"]["period"] = 2
    with pytest.raises(HarnessError) as e2:
        validate_treatment_selection(bad_period, task_payload)
    assert e2.value.code == "TREATMENT_SELECTION_INVALID"

    # Concatenating baseline category into raw treatment value is rejected
    bad_label = deepcopy(valid_spec)
    bad_label["analysis"]["treatment"]["selection"]["display_labels"]["KarXT Low"] = "KarXT"
    with pytest.raises(HarnessError) as e3:
        validate_treatment_selection(bad_label, task_payload)
    assert e3.value.code == "TREATMENT_SELECTION_INVALID"

    # Changing from prior approved treatment without change_reason is rejected
    prior = {"analysis": {"treatment": {"dataset": "ADSL", "variable": "TRT01A"}}}
    with pytest.raises(HarnessError) as e4:
        validate_treatment_selection(valid_spec, task_payload, prior_spec=prior)
    assert e4.value.code == "TREATMENT_SELECTION_INVALID"
    valid_spec["analysis"]["treatment"]["selection"]["change_reason"] = "ITT summary uses planned treatment."
    assert validate_treatment_selection(valid_spec, task_payload, prior_spec=prior) == []


def test_work_context_annotation_variables_lookup_and_repair_projection(tmp_path):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    tfl_id = spec["tfl_id"]

    # Annotation projection with targeted variables lookup
    ann = dispatch(str(root), "get-task", {"tfl_id": tfl_id, "detail": "annotation", "variables": ["TRT01A", "AGE"]})
    assert ann["task_detail"] == "annotation"
    assert "r_contract" not in ann and "sas_contract" not in ann
    expanded_names = {v["name"] for vars_list in ann["define_variables"].values() for v in vars_list}
    assert expanded_names <= {"TRT01A", "AGE"}
    assert "treatment_context" in ann and "variables_index" in ann

    # Repair projection focuses on selected language and drops Define/matrix clutter
    rep_r = dispatch(str(root), "get-task", {"tfl_id": tfl_id, "detail": "repair", "language": "r"})
    assert rep_r["task_detail"] == "repair"
    assert rep_r["language"] == "r"
    assert rep_r["draft_program_path"].endswith(f"{tfl_id}.R")
    assert "data" in rep_r["contract"]
    assert "define_variables" not in rep_r and "variables_index" not in rep_r

    rep_sas = dispatch(str(root), "get-task", {"tfl_id": tfl_id, "detail": "repair", "language": "sas"})
    assert rep_sas["language"] == "sas"
    assert rep_sas["draft_program_path"].endswith(f"{tfl_id}.sas")
    assert rep_sas["contract"]["engine"] == "OpenSAS 0.9.1"


def test_preprocess_separates_changed_inputs_and_changed_dependencies(tmp_path):
    root = create_demo(tmp_path / "study")
    shell_path = root / "shell" / "shell.docx"
    doc = Document(shell_path)
    blocks = [deepcopy(b._element) for b in doc.iter_inner_content() if isinstance(b, (Paragraph, Table))]
    for b in blocks:
        doc.element.body.sectPr.addprevious(b)
    doc.paragraphs[3].text = "Table 14.1.2 Demographics - Second"
    doc.save(shell_path)
    with (root / "tracker" / "tracker.csv").open("a", encoding="utf-8") as f:
        f.write("14.1.2,Demographics - Second,ADSL,demography\n")

    first = dispatch(str(root), "preprocess", {})
    assert len(first["tasks"]) == 2
    assert first["changed_dependencies"] == {}

    # Modify only table 14.1.2's title in shell.docx
    doc2 = Document(shell_path)
    for p in doc2.paragraphs:
        if "14.1.2" in p.text:
            p.text = "Table 14.1.2 Demographics - Second Revised"
    doc2.save(shell_path)

    second = dispatch(str(root), "preprocess", {})
    # File-level diff lists shell.docx
    assert len(second["changed_inputs"]) == 1
    assert second["changed_inputs"][0]["kind"] == "shell"
    # Table-level diff invalidates ONLY 02_14_1_2 and preserves 01_14_1_1
    assert second["preserved_tasks"] == ["01_14_1_1"]
    assert second["invalidated_tasks"] == ["02_14_1_2"]
    assert second["changed_dependencies"] == {"02_14_1_2": ["shell"]}


def test_supplemental_evidence_preserves_approval_hash_and_outputs(tmp_path):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    tfl_id = spec["tfl_id"]

    saved = dispatch(str(root), "save-spec", {"tfl_id": tfl_id, "spec": spec})
    approved = dispatch(str(root), "approve-spec", {"tfl_id": tfl_id, "spec_hash": saved["spec_hash"]})
    assert approved["state"] == "SPEC_APPROVED"

    # Simulate an existing published output artifact
    out_r = root / "output" / "code" / "R" / f"{tfl_id}.R"
    out_r.write_text("# validated output\n", encoding="utf-8")

    # Add supplemental evidence without modifying any calculation/display field
    enriched = deepcopy(spec)
    extra_source = {"field": "analysis.methods", "source": "USER", "location": "Sponsor email 2026-12-06", "quote": "Confirmed N/mean/SD."}
    enriched["sources"].append(extra_source)

    res = dispatch(str(root), "save-spec", {"tfl_id": tfl_id, "spec": enriched})
    assert res["approval_preserved"] is True
    assert res["spec_hash"] == saved["spec_hash"]
    assert res["state"] == "SPEC_APPROVED"
    assert res["supplemental_evidence_added"] == [extra_source]
    assert out_r.is_file()

    # Subsequent get-task exposes supplemental_evidence and keeps approval intact
    pkg = dispatch(str(root), "get-task", {"tfl_id": tfl_id, "detail": "annotation"})
    assert pkg["state"] == "SPEC_APPROVED"
    assert pkg["spec_hash"] == saved["spec_hash"]
    assert pkg["supplemental_evidence"] == [extra_source]
