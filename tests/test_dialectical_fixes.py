"""Regression coverage for the review fixes using synthetic study material."""
from copy import deepcopy
import json
from pathlib import Path

import pandas as pd
import pyreadstat
import pytest
from docx import Document
from openpyxl import Workbook
from reportlab.pdfgen import canvas

from harness import sas_workflow
from harness.annotation_archive import current_archive
from harness.common import HarnessError, atomic_json, read_json
from harness.mcp_server import _tool_definitions
from harness.project import HARNESS_ROOT, Project, SAS_IMAGE, initialize
from harness.reused.sas_reports import static_sas
from harness.runner import _redact_diagnostic, check_outputs
from harness.service import dispatch
from harness.store import Store
from scripts.create_demo import create_demo, demo_program
from scripts.extend_attempts import extend


@pytest.fixture
def proposed(tmp_path):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    draft = dispatch(str(root), "save-spec", {"tfl_id": spec["tfl_id"], "spec": spec})
    return root, spec, {"tfl_id": spec["tfl_id"], "spec_hash": draft["spec_hash"]}


@pytest.fixture
def approved(proposed):
    root, _, version = proposed
    dispatch(str(root), "approve-spec", version)
    return root, version


def test_mcp_report_schema_matches_models_and_is_shared_by_batch():
    tools = {tool["name"]: tool["inputSchema"] for tool in _tool_definitions(include_project_root=True)}
    direct = tools["tfl_submit_r"]["properties"]
    batch = tools["tfl_submit_batch"]["properties"]["submissions"]["items"]
    assert batch["properties"] == {name: schema for name, schema in direct.items() if name != "project_root"}
    spec = direct["report_spec"]
    extra = direct["additional_reports"]["items"]
    assert set(extra["properties"]) == {"id", "xpt", "title", "report_spec", "analysis_method", "parameter", "allow_all_zero"}
    assert {"analysis_method", "parameter", "allow_all_zero"} <= spec["properties"].keys()
    assert spec["required"] == ["columns"]
    column = spec["properties"]["columns"]["items"]
    assert set(column["properties"]) == {"name", "label", "header_n"}
    assert all(schema["additionalProperties"] is False for schema in (spec, extra, column))
    assert "$ref" not in str(spec) + str(extra) and "$defs" not in str(spec) + str(extra)


@pytest.mark.parametrize("payload", [
    {"report_spec": []}, {"report_spec": '{}'}, {"report_spec": {"columns": [{"name": "ROW", "header": "Row"}]}},
    {"additional_reports": {}}, {"additional_reports": None}, {"additional_reports": "[]"},
    {"additional_reports": [{"id": "section", "xpt_filename": "part.xpt", "libref": "OUT", "title": "Title"}]},
    {"report_spec": {"columns": [{"name": "ROW", "label": "Row"}], "subtitle": "Sub"}},
    {"report_spec": {"columns": [{"name": "ROW", "label": "Row"}], "footnotes": None}},
    {"language": "sas"},
])
def test_schema_error_does_not_use_attempt_or_enter_budget_gate(approved, monkeypatch, payload):
    root, version = approved

    def called(*args, **kwargs):
        pytest.fail("Malformed reports reached attempt budget or sandbox")

    with monkeypatch.context() as patch:
        patch.setattr("harness.service.attempt_limit", called)
        patch.setattr("harness.runner.image_info", called)
        patch.setattr(Store, "begin_attempt", called)
        with pytest.raises(HarnessError) as error:
            dispatch(str(root), "submit", {**version, "code": "print(1)", **payload})
    assert error.value.code == "INVALID_REPORT_CONFIG"
    assert error.value.details["errors"]
    assert dispatch(str(root), "attempts", version)["attempts"] == []


def test_privacy_exclusions_precede_codelists_and_preserve_clinical_categories(tmp_path):
    from harness.materials import dataset_schema

    frame = pd.DataFrame({
        "PARAMCD": ["NOTE", "NOTE", "ECG", "ECG", "ECG", "LAB", "LAB", "CUSTOM", "CUSTOM",
                    "IDS", "IDS", "OTHER", "OTHER", "TEXT", "TEXT", "EXAM", "EXAM"],
        "AVALC": ["personal one", "personal two", "Normal", "AB, CS", "Abnormal, NCS", "LOW", "HIGH",
                  "secret name", "another person", "2024-01-02", "SYN-001-002",
                  "hidden", "hidden", "hidden", "hidden", "Controlled category", "Controlled category"],
    })
    frame["BASEC"] = frame["AVALC"]
    denied = ["TRTSDT", "TRTEDT", "TRTSDTM", "TRTDY", "USUBJID", "AETERM"]
    allowed = ["TRT01A", "TRT01P", "TRTA", "TRTP", "ARM", "ACTARM", "CQ01NAM", "SMQ02NAM"]
    for column in denied + allowed:
        frame[column] = "Level"
    path = tmp_path / "adeg.xpt"
    pyreadstat.write_xport(frame, path, file_format_version=5)
    schema = dataset_schema(path, "sha", codelist_vars=set(denied))
    assert {v["name"] for v in schema["variables"] if "profile" in v} == set(allowed) | {"PARAMCD"}
    for column in ("AVALC", "BASEC"):
        allowed_values = schema["analysis_catalog"][f"parameter_{column.lower()}"]["values"]
        assert {item[column] for item in allowed_values} == {
            "Normal", "AB, CS", "Abnormal, NCS", "LOW", "HIGH", "Controlled category",
        }


def test_diagnostic_redacts_numeric_and_quoted_ids_without_touching_dates_or_rows():
    sample = ("row 17 2024-12-12T13:02:01+08:00 USUBJID=12345678 SUBJID: 001002 "
              "USUBJID = '81234567' PATID=PAT-999 SITEID=01 SYN-01-02 row 28")
    redacted = _redact_diagnostic(sample)
    assert redacted.count("<ID_REDACTED>") == 6
    assert "row 17 2024-12-12T13:02:01+08:00" in redacted and redacted.endswith("row 28")
    assert "12345678" not in redacted and "001002" not in redacted


@pytest.mark.parametrize("reports", [
    {"primary": {}, "locf": {}}, {"primary": {"analysis_method": "OC"}}, {"primary": {"parameter": "AGE"}},
])
def test_direct_r_requires_renderer_for_acceptance_variants(approved, monkeypatch, reports):
    root, version = approved
    path = sas_workflow.acceptance_path(Project(root), version["tfl_id"], language="r")
    atomic_json(path, {"schema_version": 1, "reference": "synthetic QC", "reports": reports})
    monkeypatch.setattr("harness.runner.image_info", lambda *a, **kw: pytest.fail("Direct R reached sandbox"))
    report = dispatch(str(root), "submit", {**version, "code": demo_program("print(25)")})
    assert report["failure_stage"] == "static"
    assert any(issue.get("check") == "r_report_spec" for issue in report["static"]["issues"])


def report_config(**updates):
    return {"columns": [
        {"name": "ROW", "label": "Statistic"},
        {"name": "A", "label": "Arm A (N={N})", "header_n": {"column": "N1"}},
    ], **updates}


def report_task(**display):
    return {
        "payload": {"shell": {"table_number": "14.3.1.8", "analysis_population": "Safety Set",
                              "table": {"row_label_columns": 1, "column_count": 2}},
                    "tracker": {"original": {}}},
        "spec": {"display": {"title": "Summary of AESI", **display}},
    }


def make_xpt(path, value, label="Event"):
    path.parent.mkdir(parents=True, exist_ok=True)
    pyreadstat.write_xport(pd.DataFrame({"ROW": [label], "A": [value], "N1": [8]}), path, file_format_version=5)


@pytest.mark.parametrize(("label", "value", "passes"), [
    ("Event", "7 (87.5) [12]", True), ("Screen Failure", "4 (66.7)", True), ("Event", "9 (90.0)", False),
    ("Event", "9 (112.5)", False), ("Event", "-1 (10.0)", False), ("Event", "5 (105.0)", False),
    ("Number of TEAEs", "12 (100)", True), ("Baseline - Mean (SD)", "12.0 (1.2)", True),
])
def test_subject_bounds_apply_in_both_output_paths(tmp_path, label, value, passes):
    task = report_task(check_subject_counts=True)
    errors, reports = sas_workflow.prepare_report_spec({"report_spec": report_config()}, task, None)
    assert not errors
    output = tmp_path / "outputs"
    make_xpt(output / "data/final.xpt", value, label)
    rendered, _ = sas_workflow.check(tmp_path, task, reports, None)
    assert (rendered["status"] == "pass") is passes, rendered
    if not passes:
        assert "0–N=8" in rendered["issues"][0]["message"] or "0–100" in rendered["issues"][0]["message"]

    pyreadstat.write_xport(pd.DataFrame({"ROW": [label], "A": [value]}),
                           output / "output.xpt", file_format_version=5)
    pdf = canvas.Canvas(str(output / "output.pdf"), pagesize=(792, 612))
    pdf.drawString(50, 540, "Summary of AESI")
    pdf.drawString(300, 510, "Arm A (N=8)")
    pdf.drawString(50, 480, label)
    pdf.drawString(300, 480, value)
    pdf.save()
    direct = check_outputs(tmp_path, task["payload"], task["spec"])
    assert (direct["status"] == "pass") is passes, direct
    if passes:
        assert direct["statistical_acceptance"]["section_ids"] == ["primary"]


def test_titles_and_footnotes_default_and_preserve_the_approved_contract():
    task = report_task(footnotes=["MedDRA version XX.X used.\nResults are descriptive.", "Approved note", "Note to programming: check logs"])
    config = {"report_spec": report_config(), "additional_reports": [
        {"id": "orthostasis", "xpt": "ortho.xpt", "title": "Table 14.3.1.8 Summary of AESI Safety Set Category: Orthostasis"},
        {"id": "dili", "xpt": "dili.xpt", "report_spec": report_config(
            title="Summary of AESI — PARAM - LOCF", analysis_method="LOCF", parameter="PARAM",
            footnotes=["Site detail", "MedDRA version 2024.03 used. Results are descriptive.", "Approved note"])},
    ]}
    errors, reports = sas_workflow.prepare_report_spec(config, task, None)
    assert not errors, errors
    assert reports[0][2].title == "Summary of AESI"
    assert reports[0][2].footnotes == reports[1][2].footnotes == task["spec"]["display"]["footnotes"][:2]
    approved = reports[0][2].footnotes
    for update in ({"title": "Other title"}, {"footnotes": []}, {"footnotes": approved[:1]}, {"footnotes": approved[::-1]}):
        errors, _ = sas_workflow.prepare_report_spec({"report_spec": report_config(**update)}, task, None)
        assert errors and ("获批标题" in errors[0] or "获批脚注" in errors[0])


@pytest.mark.parametrize(("main", "opt_in", "passes"), [
    ("7 (87.5)", True, True), ("7 (87.5)", False, False), ("0/8 (0.0)", True, False),
])
def test_zero_continuation_requires_per_section_opt_in_and_nonzero_table(tmp_path, main, opt_in, passes):
    task = report_task()
    task["payload"]["shell"]["programming_note"] = "Start a new page and continue with 'Category: Orthostasis'"
    cfg = {"report_spec": report_config(title="Summary of AESI Category: All AESI"), "additional_reports": [
        {"id": "orthostasis", "xpt": "ortho.xpt", "title": "Summary of AESI Category: Orthostasis", "allow_all_zero": opt_in},
    ]}
    errors, reports = sas_workflow.prepare_report_spec(cfg, task, None)
    assert not errors
    output = tmp_path / "outputs"
    make_xpt(output / "output.xpt", main)
    make_xpt(output / "ortho.xpt", "0")
    result, sources = sas_workflow.check(tmp_path, task, reports, None, xpt_dir=output, primary_xpt="output.xpt")
    assert (result["status"] == "pass") is passes, result
    if passes:
        assert result["reports"]["primary"]["source_xpt"] == "output.xpt"
        assert result["reports"]["orthostasis"]["source_xpt"] == "ortho.xpt"
        assert result["statistical_acceptance"]["section_ids"] == ["primary", "orthostasis"]
        warning, = result["reports"]["orthostasis"]["pdf_warnings"]
        assert (warning["check"], warning["severity"]) == ("all_zero_table", "warning")
        assert set(sources) == {"pdf", "xpt"}


@pytest.mark.parametrize(("allowed", "value", "passes"), [(True, "", True), (True, "2", False), (False, "", False)])
def test_conditional_no_data_does_not_require_first_literal_shell_row(tmp_path, allowed, value, passes):
    task = report_task(allow_all_zero=allowed, required_row_labels=["Fixed subject count"])
    task["payload"]["shell"]["table"]["rows"] = [{"cells": ["Fixed subject count", "xx"]}]
    task["payload"]["shell"]["programming_note"] = 'If no records exist, display "No Data".'
    errors, reports = sas_workflow.prepare_report_spec({"report_spec": report_config()}, task, None)
    assert not errors
    make_xpt(tmp_path / "outputs/data/final.xpt", value, "No data available")
    result, sources = sas_workflow.check(tmp_path, task, reports, None)
    assert (result["status"] == "pass") is passes, result
    assert bool(sources) is passes


def test_ars_groups_encode_raw_values_or_use_data_driven_groups(proposed):
    from harness.ars_view import build_study_ars_bundle

    root, spec, version = proposed
    with_store = Store(Project(root).state)
    try:
        task = with_store.task(version["tfl_id"])
    finally:
        with_store.close()
    task["spec"] = spec
    treatment = spec["analysis"]["treatment"]
    treatment["selection"] = {"display_labels": {"P": "Placebo", "P2": "Placebo", "A": "Active"}}

    def grouping():
        factors = build_study_ars_bundle("synthetic", [task])["reporting_event"]["analysisGroupings"]
        return next(f for f in factors if f["groupingVariable"] == "TRT01A")

    factor = grouping()
    placebo = next(group for group in factor["groups"] if group["name"] == "Placebo")
    assert placebo["condition"]["value"] == ["P", "P2"] and placebo["condition"]["comparator"] == "IN"
    del treatment["selection"]
    assert {v for group in grouping()["groups"] for v in group["condition"]["value"]} == {"Active", "Placebo"}
    task["payload"]["schemas"]["ADSL"]["variables"] = []
    assert grouping()["dataDriven"] is True


def test_snapshot_rollback_restores_manifest_membership_and_resets_approval(approved):
    root, version = approved
    task_id = version["tfl_id"]
    initial = dispatch(str(root), "status", {})["tasks"][0]["snapshot"]
    previous = dispatch(str(root), "submit", {**version, "code": demo_program('system("invalid")')})
    extend(Project(root), task_id, "r", version["spec_hash"], 8)
    docx = root / "shell/shell.docx"
    csv = root / "tracker/tracker.csv"
    originals = [(path, path.read_bytes()) for path in (docx, csv)]
    alternate = Document(docx)
    alternate.paragraphs[0].text = "Table 14.1.2 Demographics - Age"
    alternate.save(docx)
    csv.write_text(csv.read_text().replace("14.1.1", "14.1.2"))
    assert dispatch(str(root), "preprocess", {})["removed_tasks"] == [task_id]
    for path, content in originals:
        path.write_bytes(content)

    rolled_back = dispatch(str(root), "preprocess", {})
    assert rolled_back["snapshot"] == initial
    tasks = dispatch(str(root), "tasks", {})["tasks"]
    assert [task["id"] for task in tasks] == [task["id"] for task in rolled_back["tasks"]] == [task_id]
    task, = tasks
    assert task["state"] == "NEEDS_SPEC" and task["latest_attempt"] is None and task["approved_at"] is None
    assert dispatch(str(root), "attempts", version)["attempts"][0]["id"] == previous["attempt_id"]
    with pytest.raises(HarnessError, match=task_id) as blocked:
        dispatch(str(root), "merge", {})
    assert blocked.value.code == "BUNDLE_BLOCKED"
    spec = read_json(root / "demo-shell_annotation.json")
    assert dispatch(str(root), "save-spec", {"tfl_id": task_id, "spec": spec})["spec_hash"] == version["spec_hash"]
    dispatch(str(root), "approve-spec", version)
    restored = dispatch(str(root), "tasks", {})["tasks"][0]["languages"]["r"]
    assert restored["latest_attempt"] is None and restored["remaining_attempts"] == 5


@pytest.mark.parametrize("code", ["SHELL_ROW_COVERAGE", "TREATMENT_SELECTION_INVALID"])
def test_review_post_preserves_form_on_actionable_errors(proposed, monkeypatch, code):
    from email.message import Message
    from io import BytesIO
    from urllib.parse import urlencode

    from harness.review import handler_for

    root, _, version = proposed
    origin = "http://127.0.0.1:12345"
    path = "/review/synthetic"
    handler = handler_for(Project(root), {version["tfl_id"]: version["spec_hash"]}, path, origin)
    request = handler.__new__(handler)
    request.path = path
    request.headers = Message()
    request.headers["Host"] = "127.0.0.1:12345"
    request.headers["Origin"] = origin
    request.headers["Content-Type"] = "application/x-www-form-urlencoded"
    data = {"task_id": version["tfl_id"], "decision": "approve", "comment": "Preserve this edit"}
    body = urlencode(data).encode()
    request.headers["Content-Length"] = str(len(body))
    request.rfile = BytesIO(body)

    def reject(*args):
        raise HarnessError(code, "Actionable error", errors=["Details"])

    response = {}
    request.page = lambda status, message, **kwargs: response.update(status=status, message=message, **kwargs)
    monkeypatch.setattr("harness.review.dispatch", reject)
    request.do_POST()
    assert response["status"] == 422
    assert response["form_errors"] == ["Details"] and response["form_values"] == data


@pytest.mark.parametrize("edit_all", [False, True])
def test_inline_row_identity_survives_duplicate_labels_and_rejects_forgery(proposed, edit_all):
    from harness.review import review_edits
    from harness.review_page import edit_collection
    from harness.row_definitions import shell_rows_with_ids
    from harness.shell_annotation import review_revision

    root, spec, version = proposed
    store = Store(Project(root).state)
    try:
        task = store.task(version["tfl_id"])
    finally:
        store.close()
    frozen = shell_rows_with_ids(task["payload"]["shell"])
    rows = spec["row_definitions"]
    for row, original in zip(rows, frozen):
        row.update(row_id=original["row_id"], row_label="Repeated label")
    task["spec"] = spec
    html, _ = edit_collection("form", "row_definitions", rows,
                              [("row_label", "Label"), ("condition", "Condition"), ("variables", "Variables")], None)
    form = {"edit_fields": "1", "edit.table_summary": spec["table_summary"]}
    form.update({f"edit.counting_method.{key}": value for key, value in spec["counting_method"].items()})
    for collection in ("source_datasets", "column_variables", "row_definitions", "filter_variables"):
        for index, row in enumerate(spec[collection]):
            for key, value in row.items():
                form[f"edit.{collection}.{index}.{key}"] = json.dumps(value) if isinstance(value, (dict, list)) else value
            if collection == "row_definitions":
                assert f'name="edit.row_definitions.{index}.row_id" form="form" value="{row["row_id"]}"' in html
                if edit_all or index == 1:
                    form[f"edit.row_definitions.{index}.variables"] = "AGE, SAFFL"
                    form[f"edit.row_definitions.{index}.condition"] = '{"op":"eq","variable":"SAFFL","value":"Y"}'
    result = review_revision(task, review_edits(form))["spec"]["row_definitions"]
    assert [row["row_id"] for row in result] == [row["row_id"] for row in rows]
    assert result[1]["variables"] == ["AGE", "SAFFL"]
    assert result[1]["condition"] == {"op": "eq", "variable": "SAFFL", "value": "Y"}
    assert result[0]["variables"] == (["AGE", "SAFFL"] if edit_all else ["AGE"])
    for forged in ("row_99", rows[0]["row_id"], ""):
        edits = review_edits({**form, "edit.row_definitions.1.row_id": forged})
        with pytest.raises(HarnessError) as invalid:
            review_revision(task, edits)
        assert invalid.value.code == "SHELL_ROW_COVERAGE"


@pytest.mark.parametrize("critical", [True, False])
def test_sas_critical_warnings_block_checks_and_publication(approved, monkeypatch, critical):
    root, version = approved
    monkeypatch.setattr("harness.runner.image_info", lambda *a, **kw: {"id": "test"})
    config = report_config(title="Demographics - Age")
    config["columns"].append({"name": "B", "label": "Arm B (N={N})", "header_n": {"column": "N2"}})
    config["columns"][1]["label"] = "Placebo (N={N})"
    config["columns"][2]["label"] = "Active (N={N})"

    def fake_run(*args, **kwargs):
        warning = "WARNING: Variable AGE is uninitialized." if critical else "WARNING: Routine engine diagnostic."
        return {"status": "passed", "returncode": 0, "warning_count": 1,
                "warnings": [warning], "critical_warnings": [warning] if critical else []}

    def fake_check(directory, *args, **kwargs):
        assert not critical, "SAS output check ran after a critical warning"
        paths = {key: directory / f"result.{key}" for key in ("pdf", "xpt")}
        for path in paths.values():
            path.write_text("synthetic")
        return {"status": "pass"}, paths

    monkeypatch.setattr("harness.runner.execute", fake_run)
    monkeypatch.setattr("harness.sas_workflow.check", fake_check)
    result = dispatch(str(root), "submit", {**version, "language": "sas", "code": demo_program("data work.demo; x=1; run;", "sas"),
                                          "report_spec": config, "compact": True})
    if critical:
        assert result["failure_stage"] == "sas_warning", result
        assert "uninitialized" in result["run"]["critical_warnings"][0]
        assert "critical_warnings" in result["next_action"] and "artifacts" not in result
    else:
        assert result["status"] == "AUTO_VALIDATED" and "pdf" in result["artifacts"], result


def test_approved_archive_detects_modification_and_missing_bytes(approved):
    root, version = approved

    def archive():
        item, = dispatch(str(root), "approved-archives", {})["archives"]
        return item["shell_annotation_archive"]

    original = archive()
    assert original["integrity"] == "verified"
    target = Path(original["path"])
    target.write_text("tampered")
    modified = archive()
    assert modified["integrity"] == "modified" and modified["current_sha256"] != modified["recorded_sha256"]
    store = Store(Project(root).state)
    try:
        assert current_archive(Project(root), store.task(version["tfl_id"]))["integrity"] == "unrecorded"
    finally:
        store.close()
    target.unlink()
    missing = archive()
    assert missing["integrity"] == "missing" and missing["current_sha256"] is None
    assert missing["recorded_sha256"] == original["recorded_sha256"]


def test_execution_config_locks_and_approval_budget_survives_default_change(approved):
    from harness.mcp_server import TflMcpServer

    root, version = approved
    project = Project(root)
    for key, value in {"max_attempts": 9, "image": "new-r", "sas_image": "new-sas"}.items():
        with pytest.raises(HarnessError) as error:
            initialize(str(root), execution={key: value})
        assert error.value.code == "EXECUTION_LOCKED" and key in error.value.details["fields"]
        assert error.value.details["operator_script"].endswith("extend_attempts.py")
    response = TflMcpServer(locked_study=str(root)).call_tool(
        "tfl_project", {"action": "configure", "execution": {"max_attempts": 9}},
    )
    assert json.loads(response["content"][0]["text"])["error"]["code"] == "EXECUTION_LOCKED"
    initialize(str(root), execution={"image": project.config["execution"]["image"], "timeout_seconds": 45})
    store = Store(project.state)
    try:
        assert store.approval_record(store.task(version["tfl_id"]))["base_max_attempts"] == 5
    finally:
        store.close()
    config = read_json(project.config_path)
    config["execution"]["max_attempts"] = 9
    atomic_json(project.config_path, config)
    extend(Project(root), version["tfl_id"], "sas", version["spec_hash"], 7)
    languages = dispatch(str(root), "tasks", {})["tasks"][0]["languages"]
    assert languages["r"]["remaining_attempts"] == 5 and languages["sas"]["remaining_attempts"] == 7


def test_tracker_sheet_change_requires_confirmation_and_csv_rejects_a_sheet(tmp_path):
    root = create_demo(tmp_path / "study")
    with pytest.raises(HarnessError, match="CSV"):
        initialize(str(root), tracker_sheet="TFL")
    workbook = Workbook()
    workbook.active.title = "First"
    workbook.create_sheet("Second")
    for sheet in workbook:
        sheet.append(["Table Number", "Table Title", "Source", "category"])
        sheet.append(["14.1.1", "Demographics - Age", "ADSL", "demography"])
    workbook.save(root / "tracker/tracker.xlsx")
    (root / "tracker/tracker.csv").unlink()
    initialize(str(root), tracker_sheet="First")
    first = dispatch(str(root), "preprocess", {"require_revision": True})
    initialize(str(root), tracker_sheet="Second")
    delta, = dispatch(str(root), "status", {})["input_status"]["changed_inputs"]
    assert (delta["previous_sheet"], delta["current_sheet"]) == ("First", "Second")
    with pytest.raises(HarnessError) as error:
        dispatch(str(root), "preprocess", {"require_revision": True})
    assert error.value.code == "INPUT_REVISION_REQUIRED"
    next_version = dispatch(str(root), "preprocess", {"require_revision": True,
                            "accepted_input_revision": error.value.details["input_revision"]})
    assert next_version["snapshot"] != first["snapshot"]
    assert next_version["preserved_tasks"] == [first["tasks"][0]["id"]]


def test_treatment_change_checks_the_last_approved_variable_even_after_a_draft(approved):
    root, version = approved
    spec = read_json(root / "demo-shell_annotation.json")
    changed = deepcopy(spec)
    changed["analysis"]["treatment"]["variable"] = "SEX"
    changed["column_variables"][0]["variable"] = "SEX"

    def save(annotation):
        return dispatch(str(root), "save-spec", {"tfl_id": version["tfl_id"], "spec": annotation})

    with pytest.raises(HarnessError) as error:
        save(changed)
    assert error.value.code == "TREATMENT_SELECTION_INVALID"
    changed["analysis"]["treatment"]["selection"] = {"change_reason": "Synthetic change for regression coverage."}
    save(changed)
    original_again = save(spec)
    assert original_again["spec_hash"] == version["spec_hash"]
    del changed["analysis"]["treatment"]["selection"]
    with pytest.raises(HarnessError, match="校验") as error:
        save(changed)
    assert "TRT01A" in error.value.details["errors"][0]


@pytest.mark.parametrize("saved_success", [False, True])
def test_recovery_removes_only_transient_attempt_data(approved, monkeypatch, saved_success):
    root, version = approved
    project = Project(root)
    directory = project.state / "attempts" / version["tfl_id"] / "a_interrupted"
    (directory / "data").mkdir(parents=True)
    (directory / "data/transient.xpt").write_text("synthetic copy")
    (directory / "stdout.log").write_text("audit evidence")
    reaped = []
    monkeypatch.setattr("harness.runner.reap_interrupted", reaped.append)
    store = Store(project.state)
    try:
        store.begin_attempt(directory.name, version["tfl_id"], "fp", "hash", directory)
        if saved_success:
            atomic_json(directory / "report.json", {"status": "AUTO_VALIDATED", "artifacts": {}})
        store.recover()
        store.recover()
        assert reaped == [directory] and not (directory / "data").exists()
        assert (directory / "stdout.log").read_text() == "audit evidence"
        report = read_json(directory / "report.json")
        assert report["status"] == ("AUTO_VALIDATED" if saved_success else "INTERRUPTED")
        assert list((project.state / "snapshots").glob("*/data/adsl.xpt"))
    finally:
        store.close()


def test_recovery_records_cleanup_failure_as_an_audit_event(approved, monkeypatch):
    root, version = approved
    project = Project(root)
    directory = project.state / "attempts" / version["tfl_id"] / "a_cleanup_failed"
    (directory / "data").mkdir(parents=True)
    monkeypatch.setattr("harness.runner.reap_interrupted", lambda _: None)

    def deny_cleanup(path):
        assert path == directory / "data"
        raise PermissionError(13, "Synthetic filesystem restriction")

    store = Store(project.state)
    try:
        store.begin_attempt(directory.name, version["tfl_id"], "fp", "hash", directory)
        with monkeypatch.context() as patch:
            patch.setattr("harness.store.shutil.rmtree", deny_cleanup)
            store.recover()
        event, = store.db.execute("SELECT payload FROM event WHERE kind='attempt_data_cleanup_failed'")
        assert json.loads(event[0]) == {"attempt_id": directory.name, "error": "PermissionError", "errno": 13}
        assert store.attempts(version["tfl_id"])[0]["state"] == "INTERRUPTED"
    finally:
        store.close()


def test_opensas_091_version_checksums_and_statistical_procedures():
    assert SAS_IMAGE == "tfl-sas-sandbox:0.9.1"
    dockerfile = (HARNESS_ROOT / "sandbox/sas/Dockerfile").read_text()
    assert "/releases/download/v0.9.1/opensas-v0.9.1-" in dockerfile
    assert '"amd","d62c068f47161ba16a8f1965558ef8d552578b5575c4b97f773aedfc8fa61a42"' in dockerfile
    assert '"arm","9c28b39d6a0e1e36401d4e63cb103083a4fc4c171ae10bf4e14cf9d6272207a3"' in dockerfile
    assert static_sas("proc lifetest data=input; time time*status(0); run;\n"
                      "proc reg data=input; model y=x; run;\n"
                      "proc logistic data=input; model y=x; run;") == []
    reference = (HARNESS_ROOT / "references/sas/common/compatibility.md").read_text()
    assert all(term in reference for term in ("OpenSAS 0.9.1", "LINESIZE=MAX", "YEARCUTOFF=1940", "ORDER BY"))


def test_approved_footnotes_ignore_note_to_programmer_and_normalize_smart_quotes():
    from harness.reused.sas_reports import report_set

    shell = {"table_number": "14.1.4", "analysis_population": "Safety Set", "table": {"column_count": 2, "row_label_columns": 1}}
    display = {
        "title": "Demographics and Baseline Characteristics",
        "footnotes": [
            "After the subject’s last dose – MedDRA version x.x.",
            "Note to Programmer: Round original value of BMI to 1 decimal place.",
        ],
    }
    primary = {
        "title": "Demographics and Baseline Characteristics",
        "columns": [{"name": "ROW", "label": "Statistic"}, {"name": "G1", "label": "Placebo"}],
        "footnotes": ["After the subject's last dose - MedDRA version 26.1."],
    }
    reports = report_set(primary, [], shell=shell, display=display)
    assert len(reports) == 1
    assert reports[0][2].footnotes == primary["footnotes"]
