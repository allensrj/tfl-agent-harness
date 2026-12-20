"""Regression tests for verified audit fixes across tfl-agent-harness."""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from pypdf import PdfReader
from reportlab.pdfgen import canvas
import pandas as pd
import pyreadstat
import pytest

from harness.annotation_archive import publish_reviews, prepare_review
from harness.ars_view import _infer_method_profile
from harness.common import HarnessError, atomic_json, read_json
from harness.host_guard import _check_write_path
from harness.launcher import _sync_kimi_config, prepare_for_agent
from harness.materials import preprocess
from harness.mcp_server import _verified_shell_png
from harness.project import Project, initialize
from harness.publication import comparison_paths
from harness.reused.annotation_schema import normalize_annotation, sanitize_annotation_payload
from harness.reused.bundle_pdf import build_bundle_pdf
from harness.reused.character_filters import character_filter_issues
from harness.reused.compare_pdf import render_section_compare_pdf
from harness.reused.comparison_plan import table_plan
from harness.reused.define_parser import parse_define
from harness.reused.r_static import run_static_r_checks
from harness.reused.report_pdf import render_tfl_pdf
from harness.reused.rounding_rules import validate_cell_by_rounding_rule
from harness.reused.sas_data_steps import data_step_errors
from harness.reused.sas_reports import ReportSpec, _validate_required_row_labels, report_set
from harness.reused.shell_parser import SHELL_LAYOUT_VERSION, parse_shell_docx
from harness.reused.statistical_checks import check_paired_counts
from harness.review import review_edits
from harness.review_page import edit_collection, render_task
from harness.row_definitions import _draft_path
from harness.rule_checks import RuleSet, compute
from harness.service import dispatch, validation_state
from harness.shell_annotation import review_revision
from harness.snapshots import retention
from harness.specs import flag_coding_errors
from harness.store import Store
from harness.work_context import _shell_layout_cues
from scripts.create_demo import create_demo


def _make_simple_pdf(path: Path, pages: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pdf = canvas.Canvas(str(path), pagesize=(792, 612))
    for i in range(pages):
        pdf.drawString(40, 550, f"Synthetic page {i + 1}")
        pdf.showPage()
    pdf.save()


def test_listing_last_digit_and_unmatched_keys_are_both_reported():
    def part(rows):
        return [{"section": "primary", "headers": ["Subject ID", "Value"], "rows": rows}]

    result, _ = table_plan(
        part([("SUBJ-1", "10.0"), ("SUBJ-2", "20.0")]),
        part([("SUBJ-1", "10.1"), ("SUBJ-3", "20.0")]),
        {"tfl_type": "Listing"},
        1,
    )
    assert result["status"] == "different"
    assert result["counts"].get("last_digit") == 1
    assert result["counts"].get("listing_keys") == 2
    assert not result.get("last_digit_only")


def test_compare_pdf_banner_includes_footnotes_and_listing_keys(tmp_path):
    spec_r = ReportSpec(
        title="Comparison Banner Test",
        columns=[{"name": "ROW", "label": "Statistic"}, {"name": "A", "label": "Arm A"}],
        footnotes=["v1"],
    )
    spec_sas = ReportSpec(
        title="Comparison Banner Test",
        columns=[{"name": "ROW", "label": "Statistic"}, {"name": "A", "label": "Arm A"}],
        footnotes=["v2"],
    )
    _, sections = table_plan(
        [{"section": "primary", "spec": spec_r, "headers": ["Statistic", "Arm A"], "rows": [("Row 1", "1")]}],
        [{"section": "primary", "spec": spec_sas, "headers": ["Statistic", "Arm A"], "rows": [("Row 1", "1")]}],
        None,
        1,
    )
    plan = sections[0]["plan"]
    plan["counts"]["listing_keys"] = 2
    out = tmp_path / "diff.pdf"
    render_section_compare_pdf(
        section_id="primary",
        spec=spec_r,
        r_headers=["Statistic", "Arm A"],
        sas_headers=["Statistic", "Arm A"],
        r_rows=[("Row 1", "1")],
        sas_rows=[("Row 1", "1")],
        shell=None,
        study_id="SYN",
        output_pdf=out,
        plan=plan,
    )
    text = " ".join(PdfReader(str(out)).pages[0].extract_text().split())
    assert "footnotes: 1" in text
    assert "listing_keys: 2" in text


def test_bundle_pdf_creates_parent_and_uses_actual_page_counts(tmp_path):
    p1 = tmp_path / "t1.pdf"
    p2 = tmp_path / "t2.pdf"
    _make_simple_pdf(p1, pages=3)
    _make_simple_pdf(p2, pages=1)
    target = tmp_path / "nested" / "dir" / "bundle.pdf"
    info = build_bundle_pdf(
        target,
        study_id="SYN",
        title="Bundle",
        subtitle="Test",
        entries=[
            {"tfl_id": "01", "table_number": "14.1.1", "title": "First", "population": "SAF",
             "status": "AUTO_VALIDATED", "pages": 1, "pdf_path": p1, "bookmark_label": "14.1.1 First"},
            {"tfl_id": "02", "table_number": "14.1.2", "title": "Second", "population": "SAF",
             "status": "AUTO_VALIDATED", "pages": 9, "pdf_path": p2, "bookmark_label": "14.1.2 Second"},
        ],
    )
    assert target.is_file()
    assert info["total_pages"] == info["toc_pages"] + 4
    assert info["entry_start_pages"] == [info["toc_pages"] + 1, info["toc_pages"] + 4]


def test_report_pdf_caps_deep_left_indent(tmp_path):
    spec = ReportSpec(
        title="Deep Indent",
        columns=[{"name": "ROW", "label": "Label"}, {"name": "A", "label": "Arm A"}],
    )
    data = {"ROW": [(" " * 80) + "Nested Row"], "A": ["4 (50.0)"]}
    out = tmp_path / "deep.pdf"
    result = render_tfl_pdf(data, spec, ["Label", "Arm A"], out, study_id="SYN")
    assert out.is_file() and result["pages"] >= 1


def test_project_rejects_bool_timeout_and_symlink_input(tmp_path):
    with pytest.raises(HarnessError) as exc:
        initialize(str(tmp_path / "study_bool"), execution={"timeout_seconds": True})
    assert exc.value.code == "CONFIG_INVALID"

    root = create_demo(tmp_path / "study_sym")
    outside = tmp_path / "outside.xpt"
    outside.write_bytes(b"synthetic")
    (root / "data" / "linked.xpt").symlink_to(outside)
    project = Project(root)
    with pytest.raises(HarnessError) as exc:
        project.inventory()
    assert exc.value.code == "SYMLINK_INPUT"


def test_verified_shell_png_rejects_symlink_and_non_png(tmp_path):
    study = tmp_path / "study"
    pic_dir = study / ".tfl" / "snapshots" / ("a" * 64) / "shell_picture"
    pic_dir.mkdir(parents=True)
    outside = tmp_path / "secret.png"
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"0" * 40
    outside.write_bytes(png_bytes)
    linked = pic_dir / "linked.png"
    linked.symlink_to(outside)
    meta = {
        "shell_artifacts": {
            "picture": {"status": "available", "path": str(linked), "sha256": sha256(png_bytes).hexdigest()}
        }
    }
    assert _verified_shell_png(str(study), meta) is None

    fake = pic_dir / "fake.png"
    fake_bytes = b"NOT-A-PNG-PAYLOAD"
    fake.write_bytes(fake_bytes)
    meta_fake = {
        "shell_artifacts": {
            "picture": {"status": "available", "path": str(fake), "sha256": sha256(fake_bytes).hexdigest()}
        }
    }
    assert _verified_shell_png(str(study), meta_fake) is None

    valid = pic_dir / "valid.png"
    valid.write_bytes(png_bytes)
    meta_ok = {
        "shell_artifacts": {
            "picture": {"status": "available", "path": str(valid), "sha256": sha256(png_bytes).hexdigest()}
        }
    }
    assert _verified_shell_png(str(study), meta_ok) == png_bytes


def test_layout_migration_updates_table_fingerprint(tmp_path):
    root = create_demo(tmp_path / "study")
    project = Project(root)
    first = preprocess(project)
    manifest_path = project.state / "snapshots" / first["snapshot"] / "manifest.json"
    manifest = read_json(manifest_path)
    manifest["shell_layout_version"] = SHELL_LAYOUT_VERSION - 1
    manifest["tasks"][0]["table_fingerprint"] = "0" * 64
    atomic_json(manifest_path, manifest)

    preprocess(project)
    updated = read_json(manifest_path)
    assert updated["shell_layout_version"] == SHELL_LAYOUT_VERSION
    assert updated["tasks"][0]["table_fingerprint"] != "0" * 64


def test_removed_task_does_not_pin_obsolete_snapshot(tmp_path):
    root = create_demo(tmp_path / "study")
    project = Project(root)
    first = dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    saved = dispatch(str(root), "save-spec", {"tfl_id": spec["tfl_id"], "spec": spec})
    dispatch(str(root), "approve-spec", saved)

    with closing(Store(project.state)) as store:
        with store.db:
            store.db.execute("UPDATE task SET state='REMOVED', annotation_state='REMOVED' WHERE id=?", (spec["tfl_id"],))

    tracker = root / "tracker/tracker.csv"
    tracker.write_text(tracker.read_text() + "\n")
    second = dispatch(str(root), "preprocess", {})
    # Write a fresh snapshot marker so first is beyond keep=1
    plan = retention(project, keep=1)
    assert second["snapshot"] in plan["retained"]
    assert first["snapshot"] in plan["remove"]


def test_comparison_paths_keeps_orphan_table_pdf(tmp_path):
    root = create_demo(tmp_path / "study")
    project = Project(root)
    cmp_dir = project.paths["pdf_compare"]
    cmp_dir.mkdir(parents=True, exist_ok=True)
    atomic_json(cmp_dir / "comparison_summary.json", {"tables": [{"tfl_id": "02_14_1_2"}]})
    bundle = cmp_dir / "tfl_compare_bundle.pdf"
    bundle.write_bytes(b"bundle")
    orphan = cmp_dir / "01_14_1_1_compare.pdf"
    orphan.write_bytes(b"orphan")

    paths = comparison_paths(project, "01_14_1_1")
    assert paths == {orphan}


def test_runner_execute_removes_container_after_wait_timeout(tmp_path, monkeypatch):
    from harness import runner

    root = create_demo(tmp_path / "study")
    project = Project(root)
    project.config["execution"]["timeout_seconds"] = 0
    job = tmp_path / "job"
    job.mkdir()
    inputs = job / "inputs"
    inputs.mkdir()
    (job / "program.R").write_text("# test")

    removed = []

    class FakeProc:
        def __init__(self, *args, **kwargs):
            self.returncode = None

        def poll(self):
            return None

        def kill(self):
            return None

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired("docker", timeout or 10)

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["docker", "rm", "-f"]:
            removed.append(cmd[3])
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(runner.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    monkeypatch.setattr(runner, "sandbox_command", lambda *a, **k: ["docker", "run"])
    with pytest.raises(subprocess.TimeoutExpired):
        runner.execute(project, job, {"id": "sha256:test"}, inputs, None, language="r")
    assert len(removed) == 1


def test_validation_state_ignores_failed_replay_for_reverted_acceptance(tmp_path, monkeypatch):
    from harness import sas_workflow

    root = create_demo(tmp_path / "study")
    project = Project(root)
    monkeypatch.setattr(sas_workflow, "load_acceptance", lambda *a, **k: (None, "hash-original"))
    passed = {
        "attempt_id": "a_pass",
        "status": "AUTO_VALIDATED",
        "validator_version": "2.9",
        "acceptance_sha256": "hash-original",
    }
    failed_other = {
        "attempt_id": "a_fail",
        "source_run_id": "a_pass",
        "status": "AUTO_CHECK_FAILED",
        "validator_version": "2.9",
        "acceptance_sha256": "hash-broken",
    }
    accepted, _, stale = validation_state(project, "01_14_1_1", "r", [passed, failed_other])
    assert accepted is passed and stale is None

    failed_same = {**failed_other, "acceptance_sha256": "hash-original"}
    _, _, stale_same = validation_state(project, "01_14_1_1", "r", [passed, failed_same])
    assert stale_same == "REVALIDATION_FAILED"


def test_r_static_security_and_margins_units():
    code = """
library("curl")
require('processx')
x <- curl:::curl_fetch_memory("https://example.invalid")
"""
    result = run_static_r_checks(code, report_spec_mode=True)
    sec_errors = [i for i in result["issues"] if i["category"] == "security" and i["severity"] == "error"]
    assert len(sec_errors) == 3

    margins_code = """
library(reporter)
create_report(tfl_pdf_path(), output_type = "PDF", orientation = "landscape", units = "cm", paper_size = "letter") %>%
  set_margins(right = 1.0, top = 1.0, left = 1.0)
create_table(df) %>%
  define(a, width = 12.0) %>%
  define(b, width = 14.5)
write_report(rpt)
"""
    cm_result = run_static_r_checks(margins_code, report_spec_mode=False)
    layout_errors = [i for i in cm_result["issues"] if i["category"] == "layout" and i["severity"] == "error"]
    assert layout_errors and "厘米" in layout_errors[0]["message"]


def test_sas_data_step_catches_counter_reset_without_by():
    sas = """
proc sort data=work.a out=work.b nodupkey;
  by row_id;
run;
data work.c;
  i = 0;
  set work.b;
  i + 1;
  row_id = i;
run;
"""
    errors = data_step_errors(sas)
    assert any("重置 i=0" in msg for msg in errors)


def test_shell_parser_preserves_third_stub_xml_indent(tmp_path):
    doc = Document()
    doc.add_paragraph("Table 14.1.1 Three Stub Table")
    tbl = doc.add_table(rows=3, cols=4)
    for col, label in enumerate(("Group", "Parameter", "Statistic", "Arm A (N=xx)")):
        tbl.cell(0, col).text = label
    tbl.cell(1, 0).text = "Vital Signs"
    tbl.cell(1, 1).text = "SBP"
    tbl.cell(1, 2).text = "Baseline"
    tbl.cell(1, 3).text = "xx"
    tbl.cell(2, 2).text = "Mean (SD)"
    p_pr = tbl.cell(2, 2).paragraphs[0]._p.get_or_add_pPr()
    ind = OxmlElement("w:ind")
    ind.set(qn("w:left"), "440")
    p_pr.append(ind)
    tbl.cell(2, 3).text = "xx.x (xx.x)"
    path = tmp_path / "three_stub.docx"
    doc.save(path)

    rec, = parse_shell_docx(path)
    assert rec.row_label_columns == 3
    assert rec.matrix[2][2].startswith(" ")
    assert rec.row_indents[2] >= 1


def test_define_parser_reads_v20_class_attribute(tmp_path):
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" xmlns:def="http://www.cdisc.org/ns/def/v2.0">
  <Study OID="S1"><MetaDataVersion OID="M1" Name="MDV" def:DefineVersion="2.0.0">
    <ItemGroupDef OID="IG.ADSL" Name="ADSL" def:Class="SUBJECT LEVEL ANALYSIS DATASET">
      <ItemRef ItemOID="IT.USUBJID" Mandatory="Yes"/>
    </ItemGroupDef>
    <ItemDef OID="IT.USUBJID" Name="USUBJID" DataType="text" Length="20"/>
  </MetaDataVersion></Study>
</ODM>"""
    path = tmp_path / "define.xml"
    path.write_text(xml, encoding="utf-8")
    parsed = parse_define(path)
    assert parsed["datasets"][0]["class"] == "SUBJECT LEVEL ANALYSIS DATASET"


def test_annotation_schema_sanitizes_filter_condition():
    raw_col = {"variable": "TRT01A", "dataset": "ADSL", "usage": "group", "label": None}
    payload = {
        "column_variables": [raw_col],
        "filter_variables": [
            {"variable": "SAFFL", "dataset": "ADSL", "condition": '{"op":"eq","variable":"SAFFL","value":"Y"}'}
        ],
    }
    sanitized = sanitize_annotation_payload(payload)
    assert sanitized["filter_variables"][0]["condition"] == {"op": "eq", "variable": "SAFFL", "value": "Y"}
    assert sanitized["column_variables"][0]["label"] == ""
    normalized = normalize_annotation({"column_variables": [{"variable": "TRT01A", "label": None}]})
    assert normalized["column_variables"][0]["label"] == ""


def test_character_filter_supports_trimws_toupper_self_assignment():
    task = {
        "schemas": {"ADSL": {"variables": [{"name": "DCSREAS", "type": "string", "profile": None}]}},
        "shell": {"table": {"column_count": 2, "rows": []}},
    }
    code = 'd$DCSREAS <- trimws(toupper(d$DCSREAS))\nF7 <- d$DCSREAS == "COMPLETED"'
    assert character_filter_issues(code, task, "r") == []


def test_rounding_rules_negative_zero_ignores_identifier_codes():
    assert validate_cell_by_rounding_rule("TRT-0", ["Code"], "Arm", []) is None
    assert validate_cell_by_rounding_rule("A-0", ["Code"], "Arm", []) is None
    assert validate_cell_by_rounding_rule("-0.0", ["Mean"], "Arm", ["xx.x"]) == "Negative zero is invalid."
    assert validate_cell_by_rounding_rule("(-0.0)", ["CI"], "Arm", ["(xx.x)"]) == "Negative zero is invalid."


def test_check_paired_counts_retains_baseline_across_named_visits():
    data = {
        "ROW": ["Weight", "  Baseline", "    n", "  Follow-up", "    n", "    Change from Baseline", "      n"],
        "A": ["", "", "4", "", "5", "", "5"],
    }
    with pytest.raises(ValueError, match="Baseline"):
        check_paired_counts(data, ["ROW", "A"], 1, source="displayed")
    data["A"][-1] = "4"
    check_paired_counts(data, ["ROW", "A"], 1, source="displayed")


def test_sas_reports_case_insensitive_method_and_no_none_error():
    primary = {
        "title": "Age - OC",
        "analysis_method": "oc",
        "columns": [{"name": "ROW", "label": "Statistic"}, {"name": "A", "label": "Arm A"}],
    }
    extra = [{"id": "locf", "xpt": "locf.xpt", "title": "Age - LOCF", "analysis_method": "locf"}]
    reports = report_set(primary, extra, display={"title": "Age - OC and LOCF"})
    assert len(reports) == 2

    raw_actual = ["Group A", "  Stat", "Group B", "  Stat"]
    actual = ["group a", "stat", "group b", "stat"]
    required = ["Group A", "Group B", "  Stat", "  Stat"]
    required_norm = ["group a", "group b", "stat", "stat"]
    with pytest.raises(ValueError) as exc:
        _validate_required_row_labels(raw_actual, actual, required, required_norm)
    assert "None" not in str(exc.value)


def test_rule_checks_strips_treatment_values_and_specs_checks_shared_var(tmp_path):
    xpt = tmp_path / "adsl.xpt"
    pyreadstat.write_xport(
        pd.DataFrame({"USUBJID": ["S1", "S2"], "TRT01A": ["Placebo", "Active"]}),
        xpt,
        file_format_version=5,
    )
    rules = RuleSet.model_validate({
        "cohorts": {"arm": {"dataset": "ADSL", "treatment_variables": ["TRT01A"], "treatment_values": [" Placebo "]}},
        "cells": [{"column": 1, "format": "header_n", "denominator_ref": "arm"}],
    })
    assert compute(rules, "USUBJID", {"ADSL": xpt}) == {"arm": (1, 1)}

    shared_schemas = {
        "ADSL": {"variables": [{"name": "SAFFL", "profile": {"levels": ["Y", "N"]}}]},
        "ADAE": {"variables": [{"name": "SAFFL", "profile": {"levels": ["Y", "N"]}}]},
    }
    spec = {
        "analysis": {"datasets": ["ADSL", "ADAE"]},
        "row_definitions": [{"row_label": "Safety", "condition": {"op": "eq", "variable": "SAFFL", "value": "Yes"}}],
    }
    errors = flag_coding_errors(spec, shared_schemas)
    assert errors and "Y" in errors[0]


def test_publish_reviews_clears_row_draft_and_cleans_treatment_selection(tmp_path):
    root = create_demo(tmp_path / "study")
    project = Project(root)
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    spec["analysis"]["treatment"]["selection"] = {
        "basis": "actual",
        "display_labels": {"Placebo": "Placebo", "Active": "Active"},
        "evidence": [{"source": "SAP", "location": "Sec 1"}],
    }
    tid = spec["tfl_id"]
    saved = dispatch(str(root), "save-spec", {"tfl_id": tid, "spec": spec})

    with closing(Store(project.state)) as store:
        task = store.task(tid)
    rev = review_revision(task, {
        "column_variables": [{**spec["column_variables"][0], "variable": "SEX"}],
    })
    assert "basis" not in rev["spec"]["analysis"]["treatment"].get("selection", {})
    assert "display_labels" not in rev["spec"]["analysis"]["treatment"].get("selection", {})

    draft_file = _draft_path(project, tid)
    draft_file.parent.mkdir(parents=True, exist_ok=True)
    draft_file.write_text('{"rows": {}}', encoding="utf-8")
    with closing(Store(project.state)) as store:
        task = store.task(tid)
        review = prepare_review(project, store, task, "approve", "ok", None)
        publish_reviews(project, store, [review], "reviewer")
    assert not draft_file.exists()


def test_review_page_hides_add_remove_for_row_ids_and_wraps_display_blocks(tmp_path):
    html, _ = edit_collection(
        "form",
        "row_definitions",
        [{"row_id": "row_1", "row_label": "n", "row_kind": "stat", "variables": ["AGE"], "condition": None}],
        [("row_label", "Label"), ("variables", "Variables"), ("condition", "Condition")],
        None,
    )
    assert "data-add-row" not in html
    assert "data-remove-row" not in html
    assert 'name="edit.row_definitions.0.row_id" form="form" value="row_1"' in html

    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    spec["display"]["exhaustive_row_blocks"] = ["n"]
    project = Project(root)
    with closing(Store(project.state)) as store:
        task = store.task(spec["tfl_id"])
    task["spec"] = spec
    rendered = render_task(task, {"reason": "none"})
    assert '<p class="muted" style="margin:0">n</p>' in rendered


def test_ars_view_and_work_context_support_multi_stub_tables():
    shell = {
        "table": {
            "row_label_columns": 2,
            "rows": [
                {"is_header": True, "cells": ["Parameter", "Statistic", "Arm A (N=xx)"]},
                {"is_header": False, "cells": ["Age", "Mean (SD)", "xx.x"]},
                {"is_header": False, "cells": ["", "  Median", "xx.x"]},
            ],
        },
        "title": {"text": "Continuous Table"},
    }
    assert _infer_method_profile(shell, {})["key"] == "METH_CONT_DESC"
    assert _shell_layout_cues(shell["table"])["has_stub_indentation"] is True


def test_launcher_kimi_timeout_scope_and_workbuddy_no_sync_with_install_global(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text("[other]\ntool_call_timeout_ms = 5000\n\n[mcp.client]\ntool_call_timeout_ms = 1000\n", encoding="utf-8")
    _sync_kimi_config(cfg, timeout_ms=660000)
    text = cfg.read_text(encoding="utf-8")
    assert "[other]\ntool_call_timeout_ms = 5000" in text
    assert "[mcp.client]\ntool_call_timeout_ms = 660000" in text

    study = create_demo(tmp_path / "wb_study")
    wb_mcp = tmp_path / "wb_global_mcp.json"
    info = prepare_for_agent(
        "workbuddy",
        study,
        open_browser=False,
        sync_workbuddy_mcp=False,
        install_global=True,
        workbuddy_mcp_path=wb_mcp,
    )
    assert info["workbuddy_global_mcp_json"] is None
    assert not wb_mcp.exists()


def test_host_guard_macos_case_insensitive_write(tmp_path, monkeypatch):
    study = create_demo(tmp_path / "CaseStudy")
    monkeypatch.setattr(sys, "platform", "darwin")
    lower_path = str(study / "work" / "r" / "draft.R")
    decision = _check_write_path(lower_path, study, study)
    assert decision.allowed, decision.reason


def test_review_edits_reports_accurate_visible_row_index():
    form = {
        "edit_fields": "1",
        "edit.table_summary": "Summary",
        "edit.counting_method.subject_key": "USUBJID",
        "edit.counting_method.numerator": "Subjects",
        "edit.counting_method.denominator": "ADSL",
        "edit.counting_method.overall": "All",
        "edit.row_definitions.10.condition": "{invalid",
        "edit.row_definitions.2.row_label": "First",
    }
    with pytest.raises(HarnessError) as exc:
        review_edits(form)
    assert "第 2 行" in exc.value.details["errors"][0]
