from pathlib import Path

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from harness.common import HarnessError, atomic_json, read_json
from harness.project import Project
from harness.reused.sas_reports import ReportSpec, validate_display_row_labels, validate_report_shell
from harness.reused.shell_parser import parse_shell_docx, record_to_dict
from harness.service import dispatch
from harness.specs import shell_for_display, validate_spec
from harness.store import Store
from scripts.create_demo import create_demo


def add_table(doc, number, rows, *, merged=(), repeat=0):
    doc.add_paragraph(f"Table {number} Example of a grouped table")
    table = doc.add_table(rows=len(rows), cols=len(rows[0]))
    for i, row in enumerate(rows):
        for j, value in enumerate(row):
            table.cell(i, j).text = value
    for row, start, end in merged:
        table.cell(row, start).merge(table.cell(row, end))
    for row in table.rows[:repeat]:
        row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    doc.add_paragraph("Source data: ADSL")
    return table


def test_docx_mixed_width_and_grouped_headers(tmp_path):
    doc = Document()
    add_table(doc, "14.1.1", [
        ["", "Control n (%)", "Active n (%)", "Overall n (%)"],
        ["Any event", "xx", "xx", "xx"],
    ])
    add_table(doc, "14.3.1.1", [
        ["", "", "Active", "", "", "", ""],
        ["Event", "Control", "50 mg", "100 mg", "150 mg", "Total", "Overall"],
        ["", *(["(N = xx)"] * 6)],
        ["", *(["n (%) [e]"] * 6)],
        ["Any event", *(["xx ( xx.x) [xx]"] * 6)],
    ], merged=[(0, 2, 5)])
    add_table(doc, "14.3.4.1", [
        ["", "Baseline", "", "", ""],
        ["Visit", "Control", "", "Active", ""],
        ["", *(["(N = xx)"] * 4)],
        ["", "Low", "High", "Low", "High"],
        ["Result", *(["n (%)"] * 4)],
        ["", "", "", "", ""],
        ["Week 1", *(["xx (xx.x)"] * 4)],
    ], merged=[(0, 1, 4), (1, 1, 2), (1, 3, 4)])
    marked = add_table(doc, "14.3.5", [
        ["Parameter", "Control", "Active"], ["Visit", "Value", "Value"], ["Week 1", "xx", "xx"],
    ], repeat=2)
    # OOXML can omit a leading grid position, rather than contain an empty cell.
    first_row = marked.rows[0]._tr
    before = OxmlElement("w:gridBefore")
    before.set(qn("w:val"), "1")
    first_row.trPr.append(before)
    first_row.remove(first_row.tc_lst[0])
    path = tmp_path / "mixed.docx"
    doc.save(path)
    records = parse_shell_docx(path)
    assert [(r.column_count, r.header_rows, r.row_label_columns) for r in records] == [
        (4, 1, 1), (7, 4, 1), (5, 5, 1), (3, 2, 1)]
    assert records[-1].matrix[0] == ["", "Control", "Active"]
    grouped = record_to_dict(records[1])
    assert grouped["table"]["rows"][3]["is_header"]
    assert grouped["table"]["rows"][4]["row_labels"] == ["Any event"]
    assert [col["validation_label"] for col in grouped["table"]["columns"][1:]] == [
        "Control", "50 mg", "100 mg", "150 mg", "Total", "Overall"]
    assert record_to_dict(records[2])["table"]["columns"][1]["validation_label"] == "Control Low"
    columns = [{"name": "ROW", "label": "Event"}] + [
        {"name": f"C{i}", "label": f"{col['validation_label']} (N={{N}})", "header_n": {"column": f"N{i}"}}
        for i, col in enumerate(grouped["table"]["columns"][1:], 1)
    ]
    validate_report_shell(ReportSpec(title="Grouped", columns=columns), grouped)
    columns[2], columns[3] = columns[3], columns[2]
    with pytest.raises(ValueError, match="50 mg"):
        validate_report_shell(ReportSpec(title="Grouped", columns=columns), grouped)


def test_preprocess_repairs_legacy_shell_payload_without_changing_approval(tmp_path):
    root = create_demo(tmp_path / "study")
    initial = dispatch(str(root), "preprocess", {})
    snapshot = initial["snapshot"]
    spec = read_json(root / "demo-shell_annotation.json")
    task_id = spec["tfl_id"]
    saved = dispatch(str(root), "save-spec", {"tfl_id": task_id, "spec": spec})
    approval = dispatch(str(root), "approve-spec", {"tfl_id": task_id, "spec_hash": saved["spec_hash"]})
    archive = approval["shell_annotation_archive"]
    project = Project(root)
    manifest_path = project.state / "snapshots" / snapshot / "manifest.json"
    manifest = read_json(manifest_path)
    manifest.pop("shell_layout_version")
    manifest["tasks"][0]["shell"]["table"]["row_label_columns"] = 3
    atomic_json(manifest_path, manifest)
    store = Store(project.state)
    try:
        store.replace_tasks(snapshot, manifest["tasks"])
        old_task = store.task(task_id)
    finally:
        store.close()
    assert dispatch(str(root), "get-task", {"tfl_id": task_id})["task"]["shell"]["table"]["row_label_columns"] == 3
    refreshed = dispatch(str(root), "preprocess", {})
    task = dispatch(str(root), "get-task", {"tfl_id": task_id})
    assert refreshed["snapshot"] == snapshot and task["spec_hash"] == saved["spec_hash"]
    assert task["state"] == old_task["state"] == "SPEC_APPROVED"
    assert task["shell_annotation_archive"] == archive
    assert task["task"]["shell"]["table"]["row_label_columns"] == 1
    assert read_json(Path(task["shell_artifacts"]["json"]["path"]))["table"]["row_label_columns"] == 1


def test_row_label_override_requires_user_source_and_preserves_shell(tmp_path):
    root = create_demo(tmp_path / "study")
    spec = read_json(root / "demo-shell_annotation.json")
    dispatch(str(root), "preprocess", {})
    task = dispatch(str(root), "get-task", {"tfl_id": spec["tfl_id"]})["task"]
    display = spec["display"]
    display["row_label_overrides"] = {"n": "Evaluable n"}
    with pytest.raises(HarnessError) as error:
        validate_spec(spec, task)
    assert "USER" in " ".join(error.value.details["errors"])
    spec["sources"].append({"field": "display.row_label_overrides", "source": "USER", "location": "review decision"})
    validate_spec(spec, task)
    effective = shell_for_display(task["shell"], display)
    assert task["shell"]["table"]["matrix"][1][0] == "n"
    assert effective["table"]["matrix"][1][0] == "Evaluable n"
    rows = {"ROW": ["Evaluable n", "Mean (SD)", "Median", "Min, Max"]}
    assert validate_display_row_labels(rows, ["ROW"], effective) == 4
    with pytest.raises(ValueError, match="evaluable n"):
        validate_display_row_labels({**rows, "ROW": ["n", *rows["ROW"][1:]]}, ["ROW"], effective)


def test_layout_only_refresh_refuses_semantic_changes(tmp_path):
    root = create_demo(tmp_path / "study")
    snapshot = dispatch(str(root), "preprocess", {})["snapshot"]
    path = Project(root).state / "snapshots" / snapshot / "manifest.json"
    manifest = read_json(path)
    manifest.pop("shell_layout_version")
    manifest["tasks"][0]["shell"]["source"]["datasets"].append("ADAE")
    atomic_json(path, manifest)
    with pytest.raises(HarnessError) as err:
        dispatch(str(root), "preprocess", {})
    assert err.value.code == "SHELL_SEMANTICS_CHANGED"
    assert read_json(path) == manifest
