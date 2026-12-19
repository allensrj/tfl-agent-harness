"""Mutate valid synthetic reports, including same-language and bilingual blind spots."""
from pathlib import Path

import pytest

from harness import rule_checks
from harness.common import HarnessError, read_json
from harness.diagnostics import ValidationIssue, output_issue
from harness.reused.comparison_plan import table_plan
from harness.reused.display_diagnostics import display_diagnostics, parameter_digits
from harness.reused.rounding_rules import validate_cell_by_rounding_rule
from harness.reused.sas_reports import DisplayMismatch, validate_display_row_labels, validate_summary_blocks_by_columns
from harness.reused.statistical_checks import check_statistical_relationships
from harness.runner import sas_note_diagnostics
from harness.specs import extract_programming_note_parameters
from test_qc_workflow import pipeline


def shell(*headers, listing=False, stubs=1):
    return {"tfl_type": "Listing" if listing else "Table",
            "table": {"columns": [{"header": h} for h in headers], "column_count": len(headers),
                      "row_label_columns": stubs, "rows": []}}


@pytest.mark.parametrize("label", ["n", "N1", "Number of subjects"])
def test_total_mutation_and_overlapping_groups(label):
    data = {"row": [label], "a": ["600"], "b": ["500"], "all": ["1,100"]}
    def check(n):
        return check_statistical_relationships(data, list(data), shell("Statistic", "A", "B", "Overall"),
                                               {"check_subject_counts": True},
                                               group_limits={"a": 700, "b": 600, "all": n})
    assert check(1300) > 0
    data["all"] = ["1,200"]
    with pytest.raises(ValidationIssue) as caught:
        check(1300)
    issue = output_issue(caught.value)
    assert issue["code"] == "GROUP_TOTAL_MISMATCH" and issue["expected"] == 1100
    assert issue["actual"] == 1200 and issue["components"] == [600, 500]
    data["all"] = ["900"]
    check(1000)  # overlapping groups


@pytest.mark.parametrize("value", ["0", "8", "100", "1,200", "12,000,000"])
def test_grouped_count(value):
    assert not validate_cell_by_rounding_rule(value, ["Events"], "A", ["x,xxx"])


@pytest.mark.parametrize("value", ["1,23", "-2,-1", "1.2,3.4", "1,2", "0,008", ""])
def test_grouped_count_mutations(value):
    assert validate_cell_by_rounding_rule(value, ["Events"], "A", ["x,xxx"])


@pytest.mark.parametrize("index,mutation", [
    (1, "3.0 (-1.0)"), (1, "8.6 (1.0)"), (2, "1.0"), (3, "4.0, 2.0"), (4, "7, 1"),
])
def test_order_mutations(index, mutation):
    data = {"row": ["n", "Mean (SD)", "Median", "Q1, Q3", "Min, Max"],
            "arm": ["4", "3.0 (1.0)", "3.0", "2.0, 4.0", "1, 5"]}
    check = lambda: validate_summary_blocks_by_columns(data, list(data), {})
    assert check()
    data["arm"][index] = mutation
    with pytest.raises(ValidationIssue, match="统计块"):
        check()


def test_disparate_precision_and_negative_bounds():
    data = {"row": ["n", "Mean", "Median", "Min, Max"], "arm": [2, "-1.3", "-1.3", "-1, -1"]}
    assert validate_summary_blocks_by_columns(data, list(data), {})
    data["arm"] = [2, "-1.3", "-1.3", "-2, -1"]
    assert validate_summary_blocks_by_columns(data, list(data), {})


def test_partition_gate_and_optional_children():
    data = {"label": ["Status", "  Present", "  Absent"], "arm": ["8", "0", "0"]}
    cfg = {"required_row_blocks": {"Status": ["Present", "Absent"]}}
    def check():
        return display_diagnostics(data, list(data), shell("Status", "Group"), cfg, {})
    assert "全零" in check()[0]
    data["arm"][1] = "5"
    assert not check()  # overlapping or incomplete categories are legal by default
    cfg["exhaustive_row_blocks"] = ["Status"]
    with pytest.raises(ValidationIssue, match="互斥"):
        check()
    data["arm"][2] = "3"
    assert not check()


def test_listing_legal_identifiers_grouped_blanks_and_required_data():
    spec = shell("Participant ID", "Treatment", "Screening", listing=True, stubs=2)
    spec["table"]["rows"] = [{"cells": ["SITE1-001", "Missing", "xx"]}]
    data = {"id": ["SITE7-017", ""], "group": ["Active", ""], "test": ["", "2"]}
    assert validate_display_row_labels(data, list(data), spec) == 0
    check = lambda config: display_diagnostics(data, list(data), spec, config, {})
    assert not check({})
    data["test"][1] = ""
    assert check({})
    with pytest.raises(ValidationIssue, match="必填列"):
        check({"required_listing_columns": [3]})
    data["id"][0] = "."
    with pytest.raises(ValidationIssue, match="标识列"):
        check({})


def test_listing_dates_and_duplicate_key_are_review_signals():
    spec = shell("Subject ID", "AESEQ", "Date (Study Day)", listing=True)
    data = {"key": ["U", ""], "event": ["1", "2"], "date": ["2021-01-02 (1)", "2021-01-01 (-1)"]}
    assert not display_diagnostics(data, list(data), spec, {}, {})
    data["date"][1] = "2011-01-01 (-1)"
    data["event"][1] = "1"
    assert len(display_diagnostics(data, list(data), spec, {}, {})) == 2


def test_approved_record_projection_catches_loss_duplicates_and_wrong_key(monkeypatch):
    raw = {"ID": ["A", "A", "B"], "SEQ": [1.0, 2.0, 1.0], "VAL": ["L", "R", "R"]}
    monkeypatch.setattr(rule_checks, "dataset_reader", lambda path: lambda *a, **k: (raw, None))
    rules = rule_checks.RuleSet.model_validate({
        "cohorts": {"events": {"dataset": "events"}},
        "records": [{"cohort": "events", "variables": list(raw), "columns": [1, 2, 3],
                     "carry": [1], "detail_column": 2}]})
    counts = rule_checks.compute(rules, "ID", {"events": "synthetic"})
    spec = shell("Participant ID", "Sequence", "Result", listing=True)
    display = {"k": ["A", "", "", "B", ""], "seq": ["", 1, 2, "", 1], "value": ["", "L", "R", "", "R"]}
    def check(data):
        rule_checks.verify(rules, counts, "primary", data, list(data), {}, spec)
    check(display)
    for bad in [dict(display, k=["A", "", "", "C", ""]), dict(display, value=[""]*5),
                {k: v[:-1] for k, v in display.items()}, {k: v + [v[-1]] for k, v in display.items()}]:
        with pytest.raises(ValueError, match="记录核验"):
            check(bad)


def test_listing_reordering_and_missing_keys_preserve_strict_comparison():
    headers = ["Subject ID", "Event number", "Severity"]
    spec = shell(*headers, listing=True)
    left = [("hidden", 1, "mild"), ("hidden", 2, "severe")]
    def compare(rows):
        def section(body):
            return [{"section": "primary", "headers": headers, "rows": body}]
        return table_plan(section(left), section(rows), spec, 1)[0]
    result = compare(left[::-1])
    assert result["status"] == "different"
    aligned = result["alignment"]["primary"]
    assert aligned["order_changed"] and not aligned["different_cells"]
    assert compare([("", 1, "mild")])["alignment"]["primary"]["status"] == "unalignable"
    assert "hidden" not in str(compare([left[0]])["examples"])
    assert compare(left + [left[0]])["alignment"]["primary"]["ambiguous_keys"] == 1


def test_programming_note_catalog_and_multiple_precision_assignments():
    schemas = {"X": {"analysis_catalog": {"parameters": {"values": [
        {"PARAMCD": "X", "PARAM": "Mass"}, {"PARAMCD": "Y", "PARAM": "Temp"}]},
        "visits": {"values": [{"AVISITN": 4, "AVISIT": "Day 8"}, {"AVISITN": 5, "AVISIT": "Day 9"}]}}}}
    params = extract_programming_note_parameters("PARAMCD in this order (X,Y)", schemas)
    assert parameter_digits("d=1 for X; d=3 for Y.", params) == {"X": 1, "Y": 3}
    assert not parameter_digits("d=1 for X; d=3 for X.", params)
    spec = dict(shell("Visit", "Group"), programming_note="AVISITN between 4 and 5")
    assert display_diagnostics({"v": ["Day 8"], "a": ["1"]}, ["v", "a"], spec, {}, {}, schemas=schemas)


def test_sas_notes_no_raw_values_or_source_echo():
    notes = sas_note_diagnostics("""42 put 'NOTE: Invalid numeric data';
NOTE: Invalid numeric data, 'secret'
NOTE: key=secret _ERROR_=1 _N_=1
NOTE: Variable FLAG is uninitialized.
NOTE: Missing values were generated
NOTE: MERGE statement has more than one data set with repeats of BY values.
NOTE: Character values have been converted to numeric values
""")
    assert [n["severity"] for n in notes] == ["error"]*3 + ["warning"]*3
    assert "secret" not in str(notes)
    issue = output_issue(DisplayMismatch(["secret"], [{"actual": "secret", "column": "F"}]), listing=True)
    assert "secret" not in str(issue) and issue["cells"][0]["column"] == "F"


def test_finalize_partial_stale_and_tampered(pipeline, monkeypatch):
    op, send, calls, tid = pipeline
    assert op("finalize")["pending_by_reason"] == {"NOT_ATTEMPTED": 2}
    r = send()
    partial = op("finalize")
    assert partial["status"] == "INCOMPLETE" and list(partial["bundles"]) == ["r"]
    assert partial["pending"][0]["language"] == "sas"
    assert op("finalize", target_languages=["r"])["status"] == "DRAFT_COMPLETE"
    send("sas")
    report = op("finalize", compare_pdf=True)
    assert read_json(Path(report["report"])) == report
    assert report["status"] == "DRAFT_COMPLETE"
    assert set(report["bundles"]) == {"r", "sas"}
    op("merge", language="r")
    assert not Path(report["report"]).exists()
    Path(r["artifacts"]["xpt"]["path"]).write_bytes(b"changed")
    assert op("finalize")["pending_by_reason"] == {"ARTIFACT_CHANGED": 1}
    monkeypatch.setattr("harness.service.VALIDATOR_VERSION", "future")
    stale = op("finalize")
    assert not stale["bundles"] and stale["pending_by_reason"] == {"VALIDATOR_CHANGED": 2}
    assert calls == ["r", "sas"]
    with pytest.raises(HarnessError):
        op("finalize", target_languages=["sas"], compare_pdf=True)


def test_composite_category_and_distinct_projection(monkeypatch):
    raw = {"ID": ["U", "U", "V"], "CODE": ["A", "A", "B"], "UNIT": ["mg", "mg", "kg"]}
    monkeypatch.setattr(rule_checks, "dataset_reader", lambda path: lambda *a, **k: (raw, None))
    spec = shell("Parameter", "Count")
    analysis = {"subject_key": "ID", "datasets": ["X"], "qc_rules": {
        "cohorts": {"all": {"dataset": "X"}},
        "categories": [{"cohort": "all", "variable": "CODE", "label_variables": ["UNIT"], "column": 1}],
        "records": [{"cohort": "all", "variables": ["ID"], "columns": [1], "distinct": True,
                     "section": "subjects"}]}}
    payload = {"shell": spec, "schemas": {"X": {"variables": [{"name": v} for v in raw]}}}
    rules = rule_checks.rules_for({"analysis": analysis}, payload)
    counts = rule_checks.compute(rules, "ID", {"X": "synthetic"})
    output = {"term": ["A / mg", "B / kg"], "n": ["1", "1"]}
    rule_checks.verify(rules, counts, "primary", output, list(output), {}, spec)
    rule_checks.verify(rules, counts, "subjects", {"id": ["V", "U"]}, ["id"], {}, spec)
    output["term"][1] = "B / mg"
    with pytest.raises(ValueError, match="缺少"):
        rule_checks.verify(rules, counts, "primary", output, list(output), {}, spec)
    analysis["qc_rules"]["records"][0]["columns"] = [4]
    with pytest.raises(HarnessError, match="展示列"):
        rule_checks.rules_for({"analysis": analysis}, payload)


def test_percent_change_paired_counts():
    data = {"row": ["Mass", "  Baseline", "    n", "  Week 8", "    n",
                    "    Percent Change from Baseline", "      n"],
            "arm": ["", "", 4, "", 7, "", 5]}
    with pytest.raises(ValueError, match="Baseline"):
        validate_summary_blocks_by_columns(data, list(data), {})
    data["arm"][-1] = 4
    validate_summary_blocks_by_columns(data, list(data), {})


def test_format_only_remains_a_difference():
    def section(value):
        return [{"section": "p", "headers": ["Stat", "Arm"], "rows": [("Mean", value)]}]
    report = table_plan(section("9.0"), section("9.00"), {}, 1)[0]
    assert report["status"] == "different" and report["counts"] == {"format": 1}


@pytest.mark.parametrize("rc,log,expected", [
    (0, "NOTE: Invalid numeric data, 'secret'.\nNOTE: VAL=secret _ERROR_=1", "failed"),
    (0, "NOTE: Character values have been converted to numeric values", "passed"),
    (1, "ERROR: PROC TRANSPOSE: The ID value occurs twice", "failed"),
    (0, "X=secret _ERROR_=1 _N_=2", "failed"),
    (137, "", "failed"),
])
def test_execution_classification_and_container_cleanup(tmp_path, monkeypatch, rc, log, expected):
    from types import SimpleNamespace
    from harness import runner

    seen = []
    monkeypatch.setattr(runner, "sandbox_command", lambda *a, **kw: (["docker", "run"], "synthetic"))

    class Process:
        def __init__(self, cmd, stdout, **kwargs):
            stdout.write(log)

        def poll(self):
            return rc

        def wait(self, **kwargs):
            return rc

    def docker(cmd, **kwargs):
        seen.append(cmd[1])
        return SimpleNamespace(returncode=0, stdout="false")

    monkeypatch.setattr(runner.subprocess, "Popen", Process)
    monkeypatch.setattr(runner.subprocess, "run", docker)
    project = SimpleNamespace(config={"execution": {"timeout_seconds": 30}})
    result = runner.execute(project, tmp_path, {"id": "fake"}, tmp_path, tmp_path, language="sas")
    assert result["status"] == expected and "secret" not in str(result)
    if rc == 137:
        assert result["oom_killed"] is False and seen == ["inspect", "rm"]
    else:
        assert result["diagnostics"] and seen == ["rm"]


def test_batch_preserves_structured_locations_and_all_failures(tmp_path, monkeypatch):
    import json
    from harness.mcp_server import TflMcpServer

    server = TflMcpServer(default_study=str(tmp_path))
    errors = [{"severity": "error", "code": "GROUP_TOTAL_MISMATCH", "row": i,
               "cells": [{"output_row": i, "column": "V"}]} for i in range(1, 7)]
    monkeypatch.setattr(server, "_call_core", lambda *args: {"ok": True, "result": {
        "status": "AUTO_CHECK_FAILED", "output_check": {"issues": errors},
        "run": {"errors": ["failure 1", "failure 2"]}}})
    batch = server.call_tool("tfl_submit_batch", {"language": "sas", "submissions": [{"tfl_id": "synthetic"}]})
    item = json.loads(batch["content"][0]["text"])["result"]["results"][0]
    assert item["issue_count"] == 8 and (item["issues"] + item["additional_issues"])[:6] == errors


def test_optional_severity_categories_signal_without_hard_block():
    spec = dict(shell("Term", "Group"), programming_note="Highest grade per patient")
    data = {"label": ["Any event", "Grade 1", "Grade 2"], "v": ["9", "0", "0"]}
    assert any("全零" in warning for warning in display_diagnostics(data, list(data), spec, {}, None))
    data["v"][1] = "1"
    assert not display_diagnostics(data, list(data), spec, {}, None)


def test_latest_failure_cannot_silently_displace_accepted_version(pipeline):
    op, send, _, tid = pipeline
    good = send()
    send("sas")
    bad = send(bad=True)
    assert bad["status"] == "AUTO_CHECK_FAILED"
    result = op("finalize")
    assert result["status"] == "REVIEW_REQUIRED"
    assert result["bundles"]["r"]["versions"][tid] == good["attempt_id"]
    assert {"tfl_id": tid, "language": "r", "code": "USING_PREVIOUS_PASS"} in result["risks"]


def test_no_evidence_is_not_a_pass():
    from harness.finalization import validation_coverage

    check = validation_coverage({"output_check": {"reports": {"primary": {
        "paired_count_checks": {"checked": 0, "unverified": 3}}}}})
    assert check["source_checks"] == check["relationships"] == "not_checked"
    assert check["paired_unverified"] == 3
    assert check["statistical_acceptance"] == "not_configured"
