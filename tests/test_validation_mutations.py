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


def test_composite_evaluable_counts_require_proven_partition():
    data = {"row": ["Day 8 – Protein, evaluable (N2) [1]"], "a": ["5"], "b": ["3"], "all": ["8"]}
    def check(n):
        return check_statistical_relationships(data, list(data), shell("Test", "A", "B", "Total"),
                                               {"check_subject_counts": True},
                                               group_limits={"a": 7, "b": 4, "all": n})
    assert check(11)
    data["all"] = ["6"]
    with pytest.raises(ValidationIssue, match="互斥"):
        check(11)
    check(9)  # overlapping arms
    data["row"] = ["Visits evaluable (N2)"]
    check(11)
    data["row"] = ["Evaluable subjects (N1)"]
    data["a"] = ["8"]
    with pytest.raises(ValidationIssue, match="超过"):
        check(11)


def test_catalog_visit_parentheses_and_composite_headings():
    schemas = {"LAB": {"analysis_catalog": {"visits": {"values": [
        {"AVISITN": n, "AVISIT": f"Day {n}"} for n in [1, 10, 12]]}}}}
    spec = dict(shell("Visit", "Group"), programming_note="at each AVISITN (1, 10, 12)")
    data = {"v": ["Day 10 – Calcium", "Day 12 / Calcium"], "a": ["2", "1"]}
    def warnings():
        return display_diagnostics(data, list(data), spec, {}, {}, schemas=schemas)
    assert "[1]" in warnings()[0]
    data["v"].append("Day 1 - Calcium")
    data["a"].append("1")
    assert not warnings()
    data["v"].pop()
    spec["programming_note"] = "AVISITN not in (1, 10, 12)"
    assert not warnings()


@pytest.mark.parametrize("header", ["AE No.", "Adverse Event Number", "Event Seq [2]", "AESEQ"])
def test_numeric_event_keys_preserve_strict_format_and_ambiguity(header):
    headers = ["Participant ID", header, "Result"]
    spec = shell(*headers, listing=True)
    def compare(keys):
        def section(values):
            return [{"section": "primary", "headers": headers,
                     "rows": [("private" if i == 0 else "", k, "low") for i, k in enumerate(values)]}]
        return table_plan(section(["1", "2"]), section(keys), spec, 1)[0]
    result = compare(["01", "02"])
    assert result["status"] == "different" and "private" not in str(result)
    aligned = result["alignment"]["primary"]
    assert aligned["status"] == "aligned" and aligned["common"] == 2 and not aligned["different_cells"]
    assert compare(["01", "1"])["alignment"]["primary"]["ambiguous_keys"] == 1
    assert compare(["01", "."])["alignment"]["primary"]["unkeyed_rows"]["sas"] == 1
    headers[2] = "Event number"
    assert compare(["1", "2"])["alignment"]["primary"]["status"] == "unalignable"


def test_listing_date_column_displacement_and_missing_study_day():
    spec = shell("Subject ID", "Start Date (Study Day)", "End Date", listing=True)
    spec["table"]["rows"] = [{"cells": ["xx", "YYYY-MM-DD (xxx)", "YYYY-MM-DD"]}]
    data = {"id": ["AA", "BB"], "start": ["2022-04-06 (1)", ""], "end": ["Ongoing", "Unknown"]}
    check = lambda: display_diagnostics(data, list(data), spec, {}, {})
    assert not check()
    data["start"] = ["2022-04-06", "2022-04-07"]
    assert "Study Day" in check()[0]
    data["start"] = ["2022-04", "2022"]
    assert len(check()) == 1
    data["start"], data["end"] = ["low", "very high"], ["Red", "Blue"]
    with pytest.raises(ValidationIssue) as caught:
        check()
    assert caught.value.details["code"] == "LISTING_DATE_COLUMN"
    assert "Red" not in str(caught.value)


def test_event_warning_is_not_a_statistical_rejection():
    data = {"row": ["At least one AE", "Number of AEs [3]"], "a": ["2 (50.0)", "2"], "b": ["1 (25.0)", "1"]}
    check = lambda: display_diagnostics(data, list(data), shell("Event", "A", "B"), {}, {})
    assert "event_key" in check()[0]
    data["a"][1] = "3"
    assert not check()
    data["row"][0] = "At least one TEAE"
    data["a"][1] = "2"
    assert not check()


def test_event_count_distinguishes_subjects_records_and_unique_pairs(monkeypatch):
    source = {"ID": ["A", "A", "A", "B", "C"], "SEQ": [1, 1, 2, 1, None], "FLAG": ["Y"]*4 + ["N"]}
    monkeypatch.setattr(rule_checks, "dataset_reader", lambda path: lambda *a, **k: (source, None))
    rules = rule_checks.RuleSet.model_validate({
        "cohorts": {"events": {"dataset": "X", "event_key": ["SEQ"], "filters": {"FLAG": ["Y"]}},
                    "rows": {"dataset": "X", "filters": {"FLAG": ["Y"]}}},
        "cells": [{"column": 1, "row_id": "row_0", "format": "event_count", "numerator": "events"}]})
    counts = rule_checks.compute(rules, "ID", {"X": "synthetic"})
    assert counts == {"events": (2, 3), "rows": (2, 4)}
    data = {"row": ["Episodes"], "arm": ["3"]}
    spec = {"table": {"rows": [{"cells": ["Episodes", "xxx"]}]}}
    check = lambda: rule_checks.verify(rules, counts, "primary", data, list(data), {}, spec)
    assert check() == 1
    for bad in ["2", "4", "3 (100)", "3 [3]"]:
        data["arm"] = [bad]
        with pytest.raises(ValueError, match="事件数"):
            check()
    source["FLAG"][-1] = "Y"
    with pytest.raises(ValueError, match="空事件键"):
        rule_checks.compute(rules, "ID", {"X": "synthetic"})


def test_sas_optional_variable_downgrade_requires_dead_branch():
    code = "data work.out; score=1; if missing(opt) then do; marker=1; end; keep score; run;"
    note = "NOTE: Variable opt is uninitialized.\n"
    issue, = sas_note_diagnostics(note * 2, code)
    assert issue["severity"] == "warning" and issue["occurrences"] == 2
    assert issue["variables"] == ["OPT"] and "OPT" in issue["message"]
    for mutated in [code.replace("marker", "score"), code.replace("keep score;", ""),
                    code.replace("keep score", "keep score marker"), code.replace("marker=1", "delete"),
                    code.replace("keep", "score=marker; keep"), code + "data y; value=opt; run;",
                    code + "%dynamic;", code.replace("score=1", "score=opt")]:
        assert sas_note_diagnostics(note, mutated)[0]["severity"] == "error"
    combined = sas_note_diagnostics(note + "NOTE: Variable bad is uninitialized.\n", code)[0]
    assert combined["severity"] == "error" and combined["variables"] == ["BAD", "OPT"]


def test_xport_bindings_and_actionable_finalize(pipeline):
    from harness.sas_workflow import xport_inputs
    schema = {"X": {"file": "Mixed.XpT", "sas_member": "TRIAL"}, "Y": {"file": "Other.xpt"},
              "Z": {"file": "unmounted.xpt"}, "BAD": {"file": "a&b.xpt"}}
    hints = xport_inputs({"schemas": schema}, {"analysis": {"datasets": ["X", "Y", "BAD"]}})
    assert list(hints) == ["X", "Y"] and hints["Y"]["member"] == "src2.Y"
    assert hints["X"]["member"] == "src1.TRIAL" and "/Mixed.XpT" in hints["X"]["libname"]
    op, send, _, tid = pipeline
    assert "ADSL" in op("get-task", tfl_id=tid)["sas_contract"]["xport_inputs"]
    send()
    result = op("finalize")
    assert result["resume_count"] == 1 and result["resume"] == {"r": [], "sas": [tid]}
    assert not op("finalize", target_languages=["r"])["resume_count"]


def test_row_order_diagnostic_locates_prior_hit_and_missing_child():
    spec = shell("Parameter", "Arm")
    spec["table"]["rows"] = [{"cells": [v, "xx"]} for v in ["Visit A", "Positive", "Visit B", "Positive"]]
    data = {"label": ["Visit A", "Visit B", "Positive"], "arm": ["4", "5", "1"]}
    with pytest.raises(ValidationIssue) as caught:
        validate_display_row_labels(data, list(data), spec)
    assert caught.value.details["code"] == "ROW_ORDER"
    assert caught.value.details["earlier_rows"] == [2]
    assert caught.value.details["search_from"] == 4
    assert "positive" in str(caught.value)
    data["label"][1] = "unapproved"
    with pytest.raises(ValidationIssue) as missing:
        validate_display_row_labels(data, list(data), spec)
    assert missing.value.details["code"] == "ROW_MISSING"
    assert "unapproved" not in str(missing.value)


def test_failed_replay_after_upgrade_does_not_loop(pipeline, monkeypatch):
    op, send, _, tid = pipeline
    send()
    monkeypatch.setattr("harness.service.VALIDATOR_VERSION", "next")
    def pending():
        return op("finalize", target_languages=["r"])["pending"][0]
    assert pending()["next_action"] == "tfl_revalidate"
    monkeypatch.setattr("harness.runner.execute_r", lambda *a: {"status": "failed", "returncode": 1})
    assert op("revalidate", tfl_id=tid, language="r")["status"] == "AUTO_CHECK_FAILED"
    assert pending()["next_action"] == "tfl_task:repair"
    monkeypatch.setattr("harness.service.VALIDATOR_VERSION", "later")
    assert pending()["next_action"] == "tfl_revalidate"


def test_continuous_repair_distinguishes_missing_and_inconsistent_precision():
    def issue(value):
        return validate_cell_by_rounding_rule(value, ["Mean (SD)"], "", [])
    assert "n=0" in issue("NaN (NA)")
    assert "d+1" in issue("5.6 (1.23)") and "R tfl_fmt_num" in issue("5.6 (1.23)")
    data = {"label": ["n", "Mean (SD)", "Min, Max"], "arm": ["3", "2.00 (1.00)", "1, 3"]}
    with pytest.raises(ValidationIssue) as caught:
        validate_summary_blocks_by_columns(data, list(data), {})
    assert caught.value.details["inferred_digits"] == [0, 1]


def test_listing_keys_are_strict_but_table_labels_are_not():
    def part(key):
        return [{"section": "primary", "headers": ["Subject ID", "Value"], "rows": [(key, "2")]}]
    for a, b in [("SynA", "SYNA"), ("001", "1"), ("A-B", "A–B")]:
        result, _ = table_plan(part(a), part(b), {"tfl_type": "Listing"}, 1)
        assert result["status"] == "different" and result["counts"]
        assert all("r" not in item and "sas" not in item for item in result["examples"])
    assert table_plan(part("Sex"), part("SEX"), {"tfl_type": "Table"}, 1)[0]["status"] == "matched"


def test_footnotes_compare_actual_sources_only():
    from harness.reused.sas_reports import ReportSpec
    def part(note, source="report_spec"):
        spec = ReportSpec(title="Example", footnotes=[note], columns=[{"name": "ROW", "label": "Age"}])
        return [{"section": "primary", "spec": spec, "headers": ["Age"], "rows": [("n",)],
                 "footnotes_source": source}]
    left = part("Dictionary  v1")
    assert table_plan(left, part("Dictionary v1"), {}, 1)[0]["status"] == "matched"
    assert table_plan(left, part("Dictionary v2"), {}, 1)[0]["counts"] == {"footnotes": 1}
    assert table_plan(left, part("Dictionary xx", "annotation"), {}, 1)[0]["status"] == "matched"


def test_listing_generic_error_redaction_and_local_log(tmp_path):
    secret = "Synthetic    Narrative"
    for error in (ValueError(secret), ValidationIssue("SUMMARY_ORDER", secret, context=secret)):
        issue = output_issue(error, listing=True, directory=tmp_path)
        assert secret not in str(issue)
    assert secret in (tmp_path / "listing-validation.log").read_text()
    safe = output_issue(ValidationIssue("LISTING_ID_EMPTY", "empty", column="C1"), listing=True)
    assert safe["column"] == "C1" and safe["code"] == "LISTING_ID_EMPTY"


def test_param_catalog_checks_membership_and_no_frequency_exception():
    from harness.materials import analysis_catalog
    for col in ("AVALC", "BASEC"):
        data = {"PARAMCD": ["X"] * 5, col: ["HIGH", "LOW", "Private", "Private", "Controlled"]}
        for policy, expected in [(None, {"HIGH", "LOW"}), ({col: {"LOW", "Controlled"}}, {"LOW", "Controlled"})]:
            catalog = analysis_catalog(data, codelist_vars=policy)
            assert {v[col] for v in catalog["parameter_" + col.lower()]["values"]} == expected


def test_qc_review_binds_calculation_not_label(pipeline):
    from copy import deepcopy
    op, _, _, tid = pipeline
    before = op("get-task", tfl_id=tid)["spec"]
    after = deepcopy(before)
    after["row_definitions"][0]["row_label"] = "New wording"
    rule_checks.check_review_dependencies(before, after)
    for key in ("count_unit", "denominator", "total_rule", "datasets", "condition", "row_kind", "variables"):
        after = deepcopy(before)
        target = after["row_definitions"][0] if key in ("condition", "row_kind", "variables") else after["analysis"]
        target[key] = "changed"
        with pytest.raises(HarnessError) as err:
            rule_checks.check_review_dependencies(before, after)
        assert err.value.code == "QC_RULE_CONFLICT"


def test_mixed_source_and_tracker_header_normalization():
    from harness.reused.shell_parser import extract_dataset_names
    from harness.reused.tracker_reader import _records
    from harness.reused.sas_reports import report_set
    assert extract_dataset_names("ADaM DM ADAE ADSL DM", {"DM", "ADSL"}) == ["DM", "ADAE", "ADSL"]
    with pytest.raises(ValueError, match="重复列名"):
        _records(["Table Number", "Source", "source"], [["1", "ADSL", "ADAE"]])
    report = {"title": "Example", "columns": [{"name": "ROW", "label": "Age"}]}
    for key in ("Programming Note", "Programming_Note", "programming note"):
        with pytest.raises(ValueError, match="LOCF"):
            report_set(report, [], {key: "Produce separate Observed Case and LOCF reports"})


def test_ars_expression_remains_descriptive():
    from harness.ars_view import _dsl_to_where_clause
    text = "select last nonmissing value"
    for expr in (text, {"op": "expr", "text": text}):
        result = _dsl_to_where_clause(expr, dataset="ADSL", variable="AGE")
        assert result["description"] == text and "condition" not in result


def test_hidden_sensitive_columns_and_approved_listing_columns():
    from harness.materials import check_hidden_columns
    for field in ("SUBJID", "AETERM", "SITEID", "DCSREAS", "FREETXT"):
        with pytest.raises(ValueError, match="敏感列"):
            check_hidden_columns(["ROW", "ROWID", field], ["ROW"])
        check_hidden_columns(["ROW", "ROWID", field], ["ROW", field])


def test_unique_expectations():
    from harness.reused.statistical_acceptance import ExpectedReport, verify_expected_values
    row = {"where": {"ROW": "n"}, "cells": {"A": 2}}
    expected = ExpectedReport(rows=[row, row])
    assert verify_expected_values({"ROW": ["n"], "A": [2]}, {}, expected)["cells"] == 1


def test_archive_and_program_changes_are_visible(pipeline):
    op, send, _, tid = pipeline
    passed = send()
    archive = Path(op("get-task", tfl_id=tid)["shell_annotation_archive"]["path"])
    archive.write_text("modified")
    result = op("finalize", target_languages=["r"])
    assert result["status"] == "REVIEW_REQUIRED"
    assert {"code": "ANNOTATION_ARCHIVE_MODIFIED", "tfl_id": tid} in result["risks"]
    Path(passed["artifacts"]["r"]["path"]).unlink()
    assert not op("status", target_languages=["r"])["complete"]


def test_xport_alias_and_sas7bdat_hint(pipeline):
    from harness.sas_workflow import prepare, xport_inputs
    from test_workflow import demo_r_report
    op, _, _, tid = pipeline
    info = op("get-task", tfl_id=tid)
    task = dict(id=tid, payload=info["task"], spec=info["spec"])
    schema = task["payload"]["schemas"]["ADSL"]
    schema["file"] = "ADSL.XPORT"
    assert "ADSL.xpt" in xport_inputs(task["payload"], task["spec"])["ADSL"]["libname"]
    schema["file"] = "ADSL.sas7bdat"
    result, _ = prepare("data work.t; x=1; run;", {"report_spec": demo_r_report()}, task, None, require_header=False)
    assert any(i["severity"] == "error" and ".sas7bdat" in i["message"] for i in result["issues"])
