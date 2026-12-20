"""Integration tests use the synthetic study fixture and simulated sandbox outputs."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import shutil

import pandas as pd
import pyreadstat
import pytest
from pypdf import PdfReader

from harness import rule_checks
from harness.common import HarnessError, read_json
from harness.comparison import compare_sections
from harness.mcp_server import TflMcpServer
from harness.reused.sas_reports import (ReportSpec, DisplayMismatch, validate_cell_patterns,
                                         validate_summary_blocks_by_columns, render_report)
from harness.reused.statistical_checks import check_statistical_relationships
from harness.service import dispatch, summarize_progress
from scripts.create_demo import create_demo, demo_program
from test_p0_p1_guards import shift_table
from test_workflow import demo_r_report


def test_spacers_and_duplicate_labels_preserve_forbidden_cells():
    shell = {"table": {"rows": [{"cells": c} for c in [
        ["Other", "", "xx"], ["", "", ""], ["Investigator’s Decision", "xx", "xx"],
        ["Other", "xx", "xx"]]]}}
    data = {"ROW": ["Other", "Investigator's Decision", "Other"], "P": ["0", "1", "1"], "O": ["1"]*3}
    with pytest.raises(DisplayMismatch) as err:
        validate_cell_patterns(data, list(data), shell)
    assert err.value.cells == [{"row_id": "row_0", "output_row": 1, "column": "P",
                                "expected": [""], "actual": "0"}]
    data["P"][0] = ""
    assert validate_cell_patterns(data, list(data), shell) == 5


def test_count_only_shell_no_synthetic_header(tmp_path):
    frame = pd.DataFrame({"ROW": ["Screened", "Failures"], "P": ["", ""], "O": ["8", "2"]})
    path = tmp_path / "display.xpt"
    pyreadstat.write_xport(frame, path, file_format_version=5)
    header = ["Disposition", "Placebo n (%)", "Overall n (%)"]
    table = {"column_count": 3, "row_label_columns": 1, "header_rows": 1,
             "columns": [{"header": x} for x in header],
             "rows": [{"is_header": True, "cells": header}, {"cells": ["Screened", "", "xx"]},
                      {"cells": ["Failures", "", "xx"]}]}
    spec = ReportSpec(title="Disposition", columns=[{"name": c, "label": h} for c, h in zip(frame, header)])
    out = tmp_path / "test.pdf"
    render_report(path, spec, out, shell={"table": table}, display={"check_subject_counts": True})
    assert "N=" not in PdfReader(out).pages[0].extract_text()


@pytest.mark.parametrize("baseline,change", [(0, 32), (2, 32), (32, 32)])
def test_paired_n_is_per_parameter_and_arm(baseline, change):
    data = {"ROW": ["BP", "  Baseline", "    n", "    Mean (SD)", "  Day 1", "    n", "    Mean (SD)",
                    "    Change from Baseline", "      n", "      Mean (SD)"],
            "P": ["", "", str(baseline), "1.0 (2.0)" if baseline else "NE", "", "32", "1.0 (2.0)", "", str(change), "1.0 (2.0)"],
            "K": ["", "", "32", "1.0 (2.0)", "", "32", "1.0 (2.0)", "", "32", "1.0 (2.0)"]}
    if baseline < change:
        with pytest.raises(ValueError, match="Baseline"):
            validate_summary_blocks_by_columns(data, list(data), {})
    else:
        assert validate_summary_blocks_by_columns(data, list(data), {}) == 6


def test_predose_by_day_and_observed_bound():
    data = {"ROW": ["Pulse", " Day 3 - Predose", "  n", " Day 3 - 2 h", "  n", " Change from Predose [1]", "  n"],
            "O": ["", "", "3", "", "4", "", "4"]}
    with pytest.raises(ValueError, match="Predose"):
        validate_summary_blocks_by_columns(data, list(data), {})
    data["ROW"][3] = " Day 7 - 2 h"
    validate_summary_blocks_by_columns(data, list(data), {})
    data["O"][4] = "3"
    with pytest.raises(ValueError, match="Observed"):
        validate_summary_blocks_by_columns(data, list(data), {})


def test_shift_totals_and_percentages():
    shell, cols, _ = shift_table(("Low", "Normal", "High", "Total"), matrix=True)
    shell["table"]["rows"] = [{"cells": ["Total"]+["xx (xx.x)"]*12}]
    data = {"ROW": ["Day 1", "Low", "Normal", "High", "Total"]}
    for col, n in zip(cols[1:], [1, 1, 1, 3]*2+[2, 2, 2, 6]):
        data[col] = ["", f"{n} (50.0)", f"{n} (50.0)", "0", f"{2*n} (100)"]
    check_statistical_relationships(data, cols, shell, {})
    data["P0"][4] = ""
    with pytest.raises(ValueError, match="Total 缺失"):
        check_statistical_relationships(data, cols, shell, {})
    data["P0"][4] = "3 (100)"
    with pytest.raises(ValueError, match="分类合计"):
        check_statistical_relationships(data, cols, shell, {})
    data["P0"][4] = "2 (100)"
    data["P0"][1] = "1 (30.0)"
    with pytest.raises(ValueError, match="百分比"):
        check_statistical_relationships(data, cols, shell, {})


def test_subject_union_and_event_counts(tmp_path):
    demo = {"ADSL": {"ID": ["A", "B", "C"], "T1": ["P", "L", "H"], "T2": ["P", "H", "L"]},
            "AE": {"ID": ["A", "B", "B", "C"], "TE": ["Y", "Y", "Y", "N"]}}
    paths = {}
    for ds, frame in demo.items():
        paths[ds] = tmp_path / (ds+".xpt")
        pyreadstat.write_xport(pd.DataFrame(frame), paths[ds], file_format_version=5)
    rules = rule_checks.RuleSet.model_validate({
        "cohorts": {"active": {"dataset": "ADSL", "treatment_variables": ["T1", "T2"],
                               "treatment_values": ["L", "H"]},
                    "events": {"dataset": "AE", "within": "active", "filters": {"TE": ["Y"]}}},
        "cells": [{"column": 1, "format": "header_n", "denominator_ref": "active"},
                  {"column": 1, "row_id": "row_0", "format": "n_pct_events",
                   "numerator": "events", "denominator_ref": "active"}]})
    counts = rule_checks.compute(rules, "ID", paths)
    assert counts == {"active": (2, 2), "events": (1, 2)}
    data = {"ROW": ["Event"], "X": ["1 (50.0) [2]"]}
    shell = {"table": {"rows": [{"cells": ["Event", "xx (xx.x) [xx]"]}]}}
    def check(n):
        return rule_checks.verify(rules, counts, "primary", data, list(data), {"X": n}, shell)
    assert check(2) == 2
    with pytest.raises(ValueError, match="分母"):
        check(3)
    data["X"] = ["1 (33.3) [2]"]
    with pytest.raises(ValueError, match="百分比"):
        check(2)
    data["X"] = ["1 (50.0) [1]"]
    with pytest.raises(ValueError, match="事件数"):
        check(2)


def test_comparison_classifies_mismatches():
    a = [("primary", [None, 32], [("Subject’s", "23 (71.9) [341]"), ("Mean", "108.62")])]
    b = [("primary", [None, 24], [("Subject's", "23 (95.8) [341]"), ("Mean", "108.63")])]
    assert compare_sections(a, b, 1)["counts"] == {"denominator": 1, "value": 1, "last_digit": 1}
    assert compare_sections(a, a, 1)["status"] == "matched"


def test_language_coverage():
    task = {"id": "t", "state": "AUTO_VALIDATED", "languages": {
        "r": {"latest_attempt": "a", "validated_attempt": None},
        "sas": {"latest_attempt": "b", "validated_attempt": "b"}}}
    result = summarize_progress([task])
    assert result["coverage"]["r"]["missing"] == ["t"] and result["next_action"] != "merge"
    assert task["state"] == "PARTIALLY_VALIDATED"
    assert summarize_progress([task], ["sas"])["complete"]


def test_host_context_draft_role_and_cancel(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_THREAD_ID", "parent")
    monkeypatch.setenv("OPENCODE_SESSION_ID", "child")
    monkeypatch.delenv("TFL_HOST_SESSION_ID", raising=False)
    server = TflMcpServer(locked_study=str(tmp_path), host_name="opencode")
    assert server._host_context()["host_session_id"] == "child"
    monkeypatch.delenv("OPENCODE_SESSION_ID")
    assert "host_session_id" not in server._host_context()
    draft = TflMcpServer(locked_study=str(tmp_path), draft_only=True)
    assert draft.call_tool("tfl_submit_r", {})["isError"]
    calls = []
    def fake(root, operation, payload):
        calls.append(payload)
        server.handle_jsonrpc({"method": "notifications/cancelled", "params": {"requestId": 7}})
        return {"ok": True, "result": {"status": "AUTO_VALIDATED"}}
    monkeypatch.setattr(server, "_call_core", fake)
    msg = {"id": 7, "method": "tools/call", "params": {"name": "tfl_submit_batch", "arguments": {
        "language": "r", "submissions": [{"tfl_id": n} for n in ("one", "two", "three")]}}}
    batch = json.loads(server.handle_jsonrpc(msg)["result"]["content"][0]["text"])["result"]
    assert len(calls) == 1 and batch["stopped_reason"]["code"] == "CANCELLED"
    assert [t["status"] for t in batch["results"][1:]] == ["NOT_RUN"]*2
    assert batch["not_run"] == 2 and batch["failed"] == 0
    assert calls[0]["host_context"]["batch_id"] == batch["batch_id"]


@pytest.mark.skipif(not shutil.which("Rscript"), reason="R not installed")
def test_display_helpers():
    subprocess.run(["Rscript", "--vanilla", "-e", """
        source("R/tfl_io.R")
        stopifnot(tfl_n_subjects(c("a","b","b"), c(FALSE,TRUE,TRUE))==1L)
        stopifnot(identical(tfl_round_display(c(108.625,-4.125,-.0001),2), c(108.63,-4.13,0)))
        stopifnot(sprintf("%.2f", tfl_round_display(-.0001,2))=="0.00")
    """], check=True)


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    root = create_demo(tmp_path / "demo")
    def op(name, **kw):
        return dispatch(str(root), name, kw)
    op("preprocess")
    spec = read_json(root / "demo-shell_annotation.json")
    spec["analysis"]["qc_rules"] = {
        "cohorts": {"p": {"dataset": "ADSL", "filters": {"SAFFL": ["Y"], "TRT01A": ["Placebo"]}}},
        "cells": [{"column": 1, "denominator_ref": "p", "format": "header_n"},
                  {"column": 1, "row_id": "row_1", "numerator": "p", "format": "count_only"}]}
    tid = spec["tfl_id"]
    saved = op("save-spec", spec=spec, tfl_id=tid, validate_review=True)
    version = {"tfl_id": tid, "spec_hash": saved["spec_hash"]}
    op("approve-spec", **version)
    assert all(r["row_id"] for r in op("get-task", tfl_id=tid)["spec"]["row_definitions"])
    calls = []
    monkeypatch.setattr("harness.runner.image_info", lambda *a, **k: {"id": "test"})
    def simulate(language, directory):
        calls.append(language)
        path = directory / "outputs" / ("output.xpt" if language == "r" else "data/final.xpt")
        path.parent.mkdir(parents=True)
        program = (directory / ("program.R" if language == "r" else "program.sas")).read_text()
        frame = pd.DataFrame({
            "ROW": ["n", "Mean (SD)", "Median", "Min, Max"],
            "G1": ["4", "4.0 (1.0)", "4.0", "2, 5"],
            "G2": ["4", "5.0 (2.0)", "5.0", "3, 6"],
            "N1": [8 if "bad" in program else 4]*4, "N2": [4]*4})
        pyreadstat.write_xport(frame, path, file_format_version=5)
        return {"status": "passed", "returncode": 0, "warning_count": 0, "errors": []}
    monkeypatch.setattr("harness.runner.execute_r", lambda project, directory, *args: simulate("r", directory))
    monkeypatch.setattr("harness.runner.execute", lambda project, directory, *args, **kwargs: simulate("sas", directory))
    def send(lang="r", bad=False, report=None, **kwargs):
        name = "bad" if bad else "demo"
        code = f"tfl_export_xpt({name})" if lang == "r" else f"data work.{name}; x=1; run;"
        return op("submit", language=lang, code=demo_program(code, lang), report_spec=report or demo_r_report(), **version, **kwargs)
    return op, send, calls, tid


def test_both_languages_wrong_same_denominator_are_blocked(pipeline):
    op, send, calls, tid = pipeline
    for lang in ("r", "sas"):
        result = send(lang, True)
        assert result["failure_stage"] == "outputs", result
        assert result["output_check"]["approved_rule_checks"]["status"] == "failed"
        assert "artifacts" not in result
    assert calls == ["r", "sas"]
    assert op("compare")["summary"] == {"incomplete": 1}


def test_matching_and_versioned_merge(pipeline, monkeypatch):
    op, send, calls, tid = pipeline
    r = send()
    assert r["status"] == "AUTO_VALIDATED", r
    assert op("status", target_languages=["r", "sas"])["complete"] is False
    assert op("get-task", tfl_id=tid, detail="annotation", target_languages=["r", "sas"])["state"] == "PARTIALLY_VALIDATED"
    assert op("get-task", tfl_id=tid, target_languages=["sas"])["state"] == "INCOMPLETE"
    with pytest.raises(HarnessError, match="双语言"):
        op("merge", require_match=True)
    sas = send("sas")
    assert sas["status"] == "AUTO_VALIDATED", sas
    assert op("compare")["summary"] == {"matched": 1}
    assert op("merge", require_match=True)["coverage"]["complete"]
    monkeypatch.setattr("harness.service.VALIDATOR_VERSION", "later")
    assert not op("status")["complete"]
    item = op("compare-pdf")["tables"][0]
    assert item["status"] == "revalidation_required"
    assert item["reasons"] == {"r": "VALIDATOR_CHANGED", "sas": "VALIDATOR_CHANGED"}
    with pytest.raises(HarnessError) as error:
        op("merge")
    assert error.value.code == "REVALIDATION_REQUIRED"
    assert op("revalidate", tfl_id=tid, language="r")["status"] == "AUTO_VALIDATED"
    assert calls == ["r", "sas", "r"]


def test_preflight_and_cache_preserve_execution_budget(pipeline):
    op, send, calls, tid = pipeline
    spec = demo_r_report()
    spec["columns"][1]["label"] = "Placebo"
    assert send(report=spec, preflight_only=True)["status"] == "PREFLIGHT_FAILED"
    assert op("attempts", tfl_id=tid)["attempts"] == []
    assert send(report=spec)["remaining_attempts"] == 5
    assert calls == []
    spec["columns"][1]["label"] = "Placebo (N={N})"
    spec["columns"][1]["header_n"]["column"] = "WRONG"
    first = send(report=spec)
    assert first["failure_stage"] == "outputs"
    second = send()
    assert second["status"] == "AUTO_VALIDATED", second
    assert second["render_source"] == first["attempt_id"] and calls == ["r"]
    assert op("status")["tasks"][0]["languages"]["r"]["remaining_attempts"] == 4
    # A changed file cannot be reused.
    (Path(first["attempt_directory"]) / "outputs/output.xpt").write_bytes(b"changed")
    spec = demo_r_report()
    spec["columns"][0]["label"] = "Description"
    assert send(report=spec)["render_source"] is None and calls == ["r", "r"]


def test_pdf_continuation_repeats_parent(tmp_path):
    from harness.reused.report_pdf import render_tfl_pdf
    rows = ["Blood pressure", "  Day 1"] + ["    Change from Baseline", "      n", "      Mean (SD)"]*35
    data = {"ROW": rows, "X": ["", ""]+["", "8", "1.0 (2.0)"]*35}
    path = tmp_path / "continuation.pdf"
    spec = ReportSpec(title="Vitals", columns=[{"name": "ROW", "label": "Parameter"}, {"name": "X", "label": "Arm"}])
    render_tfl_pdf(data, spec, ["Parameter", "Arm"], path)
    pages = PdfReader(path).pages
    assert len(pages) > 2
    assert all("Blood pressure / Day 1" in p.extract_text() and "(Continued)" in p.extract_text() for p in pages[1:])


def test_unordered_cohorts_and_ambiguous_expansions():
    raw = {
        "cohorts": {"ae": {"dataset": "AE", "within": "safety"}, "safety": {"dataset": "ADSL"}},
        "cells": [{"format": "count_only", "column": 1, "row_id": "row_0", "numerator": "ae",
                   "preceding_labels": ["Day 2", "Worst"]}]}
    payload = {"shell": {"table": {"column_count": 2, "rows": [{"cells": ["n", "xx"]}]}},
               "schemas": {x: {"variables": [{"name": "ID"}]} for x in ["ADSL", "AE"]}}
    spec = {"analysis": {"datasets": ["AE", "ADSL"], "subject_key": "ID", "qc_rules": raw}}
    rules = rule_checks.rules_for(spec, payload)
    assert list(rules.cohorts) == ["safety", "ae"]
    frame = {"ROW": ["Day 1", "Worst", "n", "Day 2", "Worst", "n"], "C": ["", "", "5", "", "", "4"]}
    def verify():
        return rule_checks.verify(rules, {"ae": (4, 15)}, "primary", frame, list(frame), {}, payload["shell"])
    assert verify() == 1
    frame["ROW"][0] = "Day 2"
    with pytest.raises(ValueError, match="唯一定位"):
        verify()
    raw["cohorts"]["safety"]["within"] = "ae"
    with pytest.raises(HarnessError, match="独立核验规则格式错误"):
        rule_checks.rules_for(spec, payload)


def test_conflict_is_not_infrastructure_or_code_failure(pipeline, monkeypatch):
    op, send, calls, tid = pipeline
    def conflict(*args):
        raise ValueError("分子人群不属于指定分母")
    monkeypatch.setattr(rule_checks, "compute", conflict)
    report = send()
    assert not calls and report["failure_stage"] == "approved_rules"
    assert report["error"]["code"] == "QC_RULE_CONFLICT"
    assert report["remaining_attempts"] == 5
    repair = op("get-task", tfl_id=tid, detail="repair", language="r")
    assert "送审" in repair["next_action"]
    assert repair["language_status"]["remaining_attempts"] == 5
    closed = op("finalize")
    assert closed["resume"] == {"r": [], "sas": [tid]}
    assert closed["pending"][0]["next_action"] == "review_approved_rules"


def test_stale_counterpart_blocks_strict_merge_only(pipeline):
    op, send, calls, tid = pipeline
    assert send()["status"] == "AUTO_VALIDATED"
    assert send("sas", bad=True)["status"] == "AUTO_CHECK_FAILED"
    assert op("get-task", tfl_id=tid)["state"] == "PARTIALLY_VALIDATED"
    result = send("sas")
    assert result["status"] == "AUTO_VALIDATED"
    Path(result["artifacts"]["sas"]["path"]).write_text("* edited;")
    assert op("compare")["summary"] == {"unavailable": 1}
    with pytest.raises(HarnessError, match="双语言"):
        op("merge", language="r", require_match=True)
    assert op("merge", language="r")["comparison"]["tables"][0]["status"] == "unavailable"


def test_empty_baseline_stats_do_not_reset_the_comparison():
    from harness.reused.statistical_checks import check_paired_counts
    data = {"ROW": ["Pulse", "Baseline", "n", "Mean (SD)", "Median", "Min, Max",
                    "Day 1", "n", "Change from Baseline", "n"],
            "P": ["", "", "0", "", "", "", "", "32", "", "32"]}
    with pytest.raises(ValueError, match="Baseline"):
        check_paired_counts(data, list(data), 1)


def test_merged_header_n_is_required_without_flattened_columns():
    from harness.reused.sas_reports import validate_report_shell
    spec = demo_r_report()
    spec["columns"][2].pop("header_n")
    spec["columns"][2]["label"] = "High"
    shell = {"table": {"header_spans": [{"col": 1, "colspan": 2, "text": "Active (N=xx)"}]}}
    with pytest.raises(ValueError, match="第 3 列"):
        validate_report_shell(ReportSpec.model_validate(spec), shell)


def test_row_ids_cannot_exchange_distinct_labels():
    from harness.row_definitions import bind_new_rows
    payload = {"shell": {"table": {"rows": [{"cells": ["n", "xx"]}, {"cells": ["Mean", "xx.x"]}]}}}
    spec = {"row_definitions": [{"row_id": "row_1", "row_label": "n"}, {"row_id": "row_0", "row_label": "Mean"}]}
    with pytest.raises(HarnessError, match="row_1"):
        bind_new_rows(spec, payload)


def test_reporter_n_aligns_to_merged_or_partial_headers():
    from types import SimpleNamespace
    from harness.runner import _extract_pdf_header_ns
    table = {"header_spans": [{"col": 2, "colspan": 2, "text": "Active (N=xx)"}]}
    def read(text):
        reader = SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda **kwargs: text)])
        return _extract_pdf_header_ns(reader, ["Label", "Screened", "A", "B"], 1, table)[1]
    assert read("Screened   Active") == {}
    assert read("Screened   Active (N=4)") == {"A": 4, "B": 4}


@pytest.mark.parametrize("direct_reporter", [True, False])
def test_count_only_and_forbidden_zero_have_same_rules_on_both_paths(direct_reporter):
    shell = {"table": {"rows": [{"cells": ["Screened", "", "xx"]}]}}
    data = {"ROW": ["Screened"], "A": ["0"], "B": ["8 (100)"]}
    with pytest.raises(DisplayMismatch) as error:
        validate_cell_patterns(data, list(data), shell, direct_reporter=direct_reporter)
    assert [x["column"] for x in error.value.cells] == ["A", "B"]
    data.update(A=[""], B=[8.0])
    assert validate_cell_patterns(data, list(data), shell, direct_reporter=direct_reporter) == 1
    data["B"] = [8.5]
    with pytest.raises(DisplayMismatch):
        validate_cell_patterns(data, list(data), shell, direct_reporter=direct_reporter)


def test_changed_deleted_and_invalid_reference_in_both_comparisons(pipeline, tmp_path):
    op, send, _, tid = pipeline
    reference = tmp_path / "demo" / "intermediate" / "analysis_acceptance" / "r" / f"{tid}.json"
    reference.parent.mkdir(parents=True, exist_ok=True)
    reference.write_text(json.dumps({"schema_version": 1, "reference": "synthetic",
                                     "reports": {"primary": {"header_n": {"G1": 4}}}}))
    for lang in ("r", "sas"):
        assert send(lang)["status"] == "AUTO_VALIDATED"
    assert op("compare-pdf")["summary"] == {"matched": 1}
    reference.unlink()
    for reason in ("ACCEPTANCE_CHANGED", "ACCEPTANCE_INVALID"):
        if reason == "ACCEPTANCE_INVALID":
            reference.write_text("{bad")
        item = op("compare")["tables"][0]
        assert item["status"] == "revalidation_required" and item["reasons"] == {"r": reason}
        assert op("compare-pdf")["tables"] == [item]
        with pytest.raises(HarnessError, match="双语言"):
            op("merge", require_match=True)


def test_method_mismatch_blocks_strict_merge_and_replacement_invalidates_batch(pipeline):
    op, send, _, _ = pipeline
    r = {**demo_r_report(), "analysis_method": "OC"}
    sas = {**demo_r_report(), "analysis_method": "LOCF"}
    assert send(report=r)["status"] == "AUTO_VALIDATED"
    assert send("sas", report=sas)["status"] == "AUTO_VALIDATED"
    item = op("compare")["tables"][0]
    assert item["counts"] == {"analysis_method": 1, "title": 1}
    pdf = op("compare-pdf")
    assert pdf["tables"][0]["counts"] == item["counts"]
    assert "DIFFERENT" in PdfReader(pdf["tables"][0]["compare_pdf"]).pages[0].extract_text()
    with pytest.raises(HarnessError, match="双语言"):
        op("merge", require_match=True)
    assert send("sas", report=r)["status"] == "AUTO_VALIDATED"
    assert not Path(pdf["summary_json"]).exists()
    assert not Path(pdf["bundle_pdf"]).exists()
    assert not Path(pdf["tables"][0]["compare_pdf"]).exists()
    assert op("merge", require_match=True)["coverage"]["complete"]


def test_failed_revalidation_even_with_unchanged_reference(pipeline, monkeypatch):
    op, send, _, tid = pipeline
    for lang in ("r", "sas"):
        assert send(lang)["status"] == "AUTO_VALIDATED"
    previous = op("compare-pdf")
    bundles = {lang: Path(op("merge", language=lang)["path"]) for lang in ("r", "sas")}
    with monkeypatch.context() as m:
        m.setattr("harness.runner.execute_r", lambda *args: {"status": "failed", "returncode": 1})
        assert op("revalidate", tfl_id=tid, language="r")["status"] == "AUTO_CHECK_FAILED"
    assert not Path(previous["bundle_pdf"]).exists()
    for lang, path in bundles.items():
        assert path.exists() == path.with_suffix(".manifest.json").exists() == (lang == "sas")
    item = op("compare")["tables"][0]
    assert item["reasons"] == {"r": "REVALIDATION_FAILED"}
    assert op("compare-pdf")["tables"] == [item]
    assert not op("status")["complete"]
    with pytest.raises(HarnessError, match="复验失败"):
        op("merge", language="r")
    assert op("revalidate", tfl_id=tid, language="r")["status"] == "AUTO_VALIDATED"
    assert op("compare")["summary"] == {"matched": 1}


def test_merge_includes_filter_and_section_warnings(pipeline, monkeypatch):
    from harness import sas_workflow
    op, send, _, tid = pipeline
    prepare, check = sas_workflow.prepare, sas_workflow.check

    def with_filter(*args, **kwargs):
        static, reports = prepare(*args, **kwargs)
        static["issues"].append({"severity": "warning", "check": "character_filter", "message": "partial"})
        return static, reports

    def with_pdf(*args, **kwargs):
        result, sources = check(*args, **kwargs)
        result["reports"]["primary"]["pdf_warnings"] = [{"message": "section warning"}]
        return result, sources

    monkeypatch.setattr(sas_workflow, "prepare", with_filter)
    monkeypatch.setattr(sas_workflow, "check", with_pdf)
    assert send("sas")["status"] == "AUTO_VALIDATED"
    bundle = op("merge", language="sas")
    assert {"partial", "section warning"} <= set(bundle["entries"][0]["statistical_warnings"])
    result = op("finalize", target_languages=["sas"])
    assert result["status"] == "REVIEW_REQUIRED"
    assert result["bundles"]["sas"]["review_pending"]["statistical_warnings"] == [tid]


def test_exact_filter_trims_both_sides_and_categories_keep_case(tmp_path):
    source = tmp_path / "synthetic.xpt"
    pyreadstat.write_xport(pd.DataFrame({"ID": ["X", "Y"], "FLAG": [" Y", "Y"], "CAT": ["A", "a"]}),
                          source, file_format_version=5)
    rules = rule_checks.RuleSet.model_validate({
        "cohorts": {"all": {"dataset": "DS", "filters": {"FLAG": [" Y "]}}},
        "categories": [{"cohort": "all", "variable": "CAT", "column": 1}]})
    counts = rule_checks.compute(rules, "ID", {"DS": source})
    assert counts["categories", 0] == {"A": 1, "a": 1}
    data = {"S": ["A", "a"], "N": ["1", "1"]}
    rule_checks.verify(rules, counts, "primary", data, list(data), {}, {"table": {"rows": []}})


def test_batch_bounds_details_and_stops_on_study_failure(tmp_path, monkeypatch):
    server = TflMcpServer(locked_study=str(tmp_path))
    error = {"code": "SANDBOX_UNAVAILABLE", "message": "no sandbox"}
    monkeypatch.setattr(server, "_call_core", lambda *args: {"ok": True, "result": {
        "error": error, "status": "AUTO_CHECK_FAILED", "run": {"errors": ["x"] * 30}}})
    out = server.call_tool("tfl_submit_batch", {"language": "r", "submissions": [{"tfl_id": "a"}, {"tfl_id": "b"}]})
    first, last = json.loads(out["content"][0]["text"])["result"]["results"]
    assert first["issue_count"] == 31 and len(first["additional_issues"]) == 16
    assert last["status"] == "NOT_RUN" and last["reason"] == error


def test_consolidation_detects_truncation(tmp_path, monkeypatch):
    from harness.sas_workflow import consolidate_sections
    sections = []
    for name in ("primary", "extra"):
        source = tmp_path / f"{name}.xpt"
        pyreadstat.write_xport(pd.DataFrame({"ROW": ["Long text"]}), source, file_format_version=5)
        sections.append((name, tmp_path / "unused.pdf", source))
    write = pyreadstat.write_xport
    monkeypatch.setattr(pyreadstat, "write_xport", lambda data, *a, **kw: write(data.assign(ROW="Lo"), *a, **kw))
    with pytest.raises(ValueError, match="合并 XPT 回读"):
        consolidate_sections(tmp_path, sections)


def test_missing_glyph_warning(tmp_path):
    path = tmp_path / "summary.xpt"
    pyreadstat.write_xport(pd.DataFrame({"ROW": ["Age"], "A": ["1"]}), path, file_format_version=5)
    spec = ReportSpec(title="Summary \U0010fffd", columns=[{"name": "ROW", "label": "Statistic"},
                                                          {"name": "A", "label": "Active"}])
    result = render_report(path, spec, tmp_path / "summary.pdf")
    assert "U+10FFFD" in str(result["statistical_warnings"])
