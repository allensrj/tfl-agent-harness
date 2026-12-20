"""Synthetic positive and counterexamples for shared acceptance guards."""
from types import SimpleNamespace

import pandas as pd
import pyreadstat
import pytest

from harness import rule_checks
from harness.common import HarnessError
from harness.reused.display_diagnostics import display_diagnostics, parameter_digits
from harness.reused.program_header import validate_program_header
from harness.reused.report_pdf import title_lines
from harness.reused.sas_reports import (
    static_sas, validate_programming_note_change_blocks, validate_programming_note_parameters,
)
from harness.reused.shell_parser import output_kind
from harness.reused.statistical_checks import check_statistical_relationships
from harness.review_page import render_rule_checks
from scripts.create_demo import demo_program


def shell(note="", *, headers=("Term", "Active"), stubs=1, rows=()):
    return {"programming_note": note, "table": {
        "column_count": len(headers), "row_label_columns": stubs,
        "columns": [{"header": h} for h in headers], "rows": [{"cells": row} for row in rows],
    }}


def test_group_variables_scope_and_counter():
    text = "data agg; set source; by descending code timepoint; if first.visit then x=0; if last.visit then output; run;"
    errors = static_sas(text)
    assert any("FIRST.VISIT" in x and "TIMEPOINT" in x for x in errors)
    assert any("LAST.VISIT" in x for x in errors)
    assert not static_sas(text.replace(".visit", ".timepoint") + """
        data out; set first.source; by visit notsorted; if last.visit then output;
        note='first.code;'; /* if first.other; */ * if first.bar; run;
        data x; set y; by &key; if first.visit then output; run;
    """)
    assert not static_sas("data a; set b; by visit; if first.visit then n=0; n+1; rowid=n; run;")
    bad = "data a; n=0; set b; by visit; n+1; rowid=n; run; proc sort data=a nodupkey; by rowid arm; run;"
    assert any("恒为 1" in x for x in static_sas(bad))
    assert not static_sas(bad.replace("n=0", "retain n 0"))


@pytest.mark.parametrize("lang", ["sas", "r"])
def test_header_keeps_effort_when_host_identified(lang):
    code = demo_program("run;" if lang == "sas" else "print(1)", lang)
    assert not validate_program_header(code, lang)
    model = "GPT-6 (high)"
    assert any(model in x["message"] for x in validate_program_header(code, lang, expected_model=model))
    assert not validate_program_header(code.replace("GPT-6", model), lang, expected_model=model)


def test_ratio_upper_bound_uses_subject_scope():
    def check(value, check_subjects=True, label="Responders"):
        return check_statistical_relationships({"S": [label], "T": [value]}, ["S", "T"], shell(),
                                               {"check_subject_counts": check_subjects}, group_limits={"T": 8})
    with pytest.raises(ValueError, match="T 第 1 行.*80.*N=8"):
        check("2/80 (2.5)")
    with pytest.raises(ValueError, match="1/0"):
        check("1/0 (NE)")
    assert check("0/0 (NE)") and check("2/4 (50.0)")
    assert check("2/80 (2.5)", False) and check("2/80 (2.5)", label="Total events")


def test_severity_only_when_mutually_exclusive():
    data = {"term": ["Any AE", "  Mild", " Moderate", "Severe"], "drug": ["9", "6", "4", "2"]}
    for note in ("Determine maximum AESEV per subject.", "Worst severity"):
        with pytest.raises(ValueError, match="drug.*9.*12.*NODUPKEY"):
            display_diagnostics(data, list(data), shell(note), {}, None)
    assert not display_diagnostics(data, list(data), shell("Report all severities."), {}, None)
    data["drug"][0] = "12"
    assert not display_diagnostics(data, list(data), shell("Maximum severity"), {}, None)


def test_arm_coverage_and_nonblocking_signal():
    data = {"term": list("abcde"), "A": ["1/5 (20.0)"] * 5, "B": [""] * 5}
    spec = shell(headers=("Term", "A", "B"), rows=[["Any", "xx (xx.x)", "xx/xx (xx.x)"]])
    with pytest.raises(ValueError, match="B.*整列为空"):
        display_diagnostics(data, list(data), spec, {"check_subject_counts": True}, {"A": 5, "B": 3})
    for n in (None, 0):
        assert "完全相同" in display_diagnostics(data, list(data), spec, {"check_subject_counts": True},
                                                {"A": 5, "B": n})[0]
    assert not display_diagnostics(data, list(data), spec, {"allow_all_zero": True}, None)


def test_explicit_listing_title_and_integer_day_only():
    spec = shell(headers=("Subject", "Date (Study Day)", "Dose"))
    spec.update(table_number="42.9", tfl_type="Listing")
    report = SimpleNamespace(title="Listing 42.9 - Exposure", parameter=None, analysis_method=None)
    assert title_lines(report, spec) == ["Listing 42.9", "Exposure"]
    data = {"id": ["001"], "when": ["2022-05-03 (-2E3)*"], "mg": ["1.25 (2.5)"]}
    with pytest.raises(ValueError, match="Study Day.*best32"):
        display_diagnostics(data, list(data), spec, {}, None)
    data["when"] = ["2022-05-03 (-2050)* / 2022-05-04 (-2049)"]
    assert not display_diagnostics(data, list(data), spec, {}, None)
    assert output_kind({"tfl_type": "Table", "title": "Listing comparison"}) == "Table"


def test_precision_from_exact_catalog_labels():
    params = [("AA", "First (mg)"), ("AB", "Next"), ("K", "Last")]
    schemas = {"DATA": {"analysis_catalog": {"parameters": {"values": [
        {"PARAMCD": code, "PARAM": name} for code, name in params]}}}}
    note = "Show AA, AB and K in this order. Set d = 2 for AA, 1 for AB and 0 for the other listed tests."
    spec = shell(note, stubs=2, headers=("Test", "Statistic", "Drug"))
    data = {"P": ["First", "", "", "Next", "", "K", ""],
            "S": ["n", "Mean (SD)", "Min, Max", "n", "Median", "n", "Median"],
            "A": ["4", "2.000 (0.300)", "1.00, 3.00", "4", "2.00", "4", "2.0"]}
    assert validate_programming_note_parameters(data, list(data), spec, schemas) == 3
    data["A"][1] = "2.0 (0.3)"
    with pytest.raises(ValueError, match=r"AA 第 2 行 A.*d=2.*3 位"):
        validate_programming_note_parameters(data, list(data), spec, schemas)
    assert parameter_digits("Set d = 1 for AA and K, 2 for all other listed tests.", params) == {"AA": 1, "K": 1, "AB": 2}
    assert not parameter_digits("Set d = 1 for AA, 2 for AA.", params)
    assert not parameter_digits("Set d = 1 for AK and 2 for other parameters.", params)


@pytest.mark.parametrize("stacked", [True, False])
def test_no_substitution_between_visits(stacked):
    visits = ["Week 1", "Week 2", "Week 10"]
    change, pct = "Change from Baseline", "Percent Change from Baseline"
    spec = shell("Include Baseline, Weeks 1, 2 and 10.", rows=[[change], [pct]])
    labels = ([*visits, change, *visits, pct, *visits] if stacked
              else [f"{v} {k}" for v in visits for k in ("", change, pct)])
    data = {"V": labels, "D": ["1"]*len(labels)}
    assert validate_programming_note_change_blocks(data, list(data), spec) == 3
    labels[-1] = labels[-1].replace("Week 10", "Week 1")
    with pytest.raises(ValueError, match="Percent.*缺少 Week 10"):
        validate_programming_note_change_blocks(data, list(data), spec)


def test_approved_category_coverage_and_counts(tmp_path):
    source = tmp_path / "events.xpt"
    pyreadstat.write_xport(pd.DataFrame({"ID": list("abcdefabac"), "TERM": list("AACCDDBBAB"),
                                         "FLAG": list("YYYYYYYNYY")}), source, file_format_version=5)
    raw = {"cohorts": {"all": {"dataset": "DS"}, "active": {"dataset": "DS", "filters": {"FLAG": ["Y"]}}},
           "categories": [{"cohort": "active", "variable": "TERM", "column": 1,
                           "min_percent": 33.3, "denominator_ref": "all"}]}
    analysis = {"datasets": ["DS"], "subject_key": "ID", "qc_rules": raw}
    spec = shell(rows=[["Term 1", "xx"]])
    payload = {"shell": spec, "schemas": {"DS": {"variables": [{"name": x} for x in ("ID", "TERM", "FLAG")]}}}
    rules = rule_checks.rules_for({"analysis": analysis}, payload)
    assert "未舍入发生率" in render_rule_checks(analysis, spec)
    counts = rule_checks.compute(rules, "ID", {"DS": source})
    assert counts["categories", 0] == {"A": 2, "B": 2, "C": 2, "D": 2}
    data = {"S": ["A", "B", "C"], "D": ["2", "2", "2"]}
    with pytest.raises(ValueError, match="缺少 1 个"):
        rule_checks.verify(rules, counts, "primary", data, list(data), {}, spec)
    data["S"].append("D")
    data["D"].append("4")
    with pytest.raises(ValueError, match="第 4 行.*应为 2"):
        rule_checks.verify(rules, counts, "primary", data, list(data), {}, spec)
    data["D"][-1] = "2"
    output = tmp_path / "out.xpt"
    pyreadstat.write_xport(pd.DataFrame(data), output, file_format_version=5)
    result = {"status": "pass", "issues": []}
    rule_checks.audit(rules, counts, [("primary", output, None)], spec, result)
    assert result["approved_rule_checks"]["levels_checked"] == 4
    assert result["approved_rule_checks"]["cells_not_run"] == 0
    rules.categories[0].min_percent = 33.34
    assert not rule_checks.compute(rules, "ID", {"DS": source})["categories", 0]
    raw["categories"][0]["variable"] = "INVALID"
    with pytest.raises(HarnessError, match="分类变量"):
        rule_checks.rules_for({"analysis": analysis}, payload)


def test_format_overrides_are_review_hints():
    from harness.reused.sas_data_steps import formatting_warnings

    code = """if FLAG='Y' then do; shown=strip(FLAG)||' details'; end; else shown='';
              %tfl_fmt_npct(n=K,dn=D,out=X); if k=0 then x='0';"""
    note = "Display GRADE, FLAG and DESCRIPTION as stored."
    assert len(formatting_warnings(code, note)) == 2
    assert not formatting_warnings(code.replace("shown=''", "shown=FLAG").replace("if k=0", "if d>0 and k=0"), note)
    assert not formatting_warnings(code.split("%")[0], "Display only positive flags.")


def test_zero_shift_and_extra_visit_are_warnings_only():
    data = {"V": ["Week 1", "Week 2", "End of Treatment"], "S": ["Total"]*3, "D": ["10", "0", "11"]}
    spec = shell("Shift table. Include Baseline, Weeks 1, 2 and 4.", headers=("Visit", "Category", "Arm"), stubs=2)
    warnings = display_diagnostics(data, list(data), spec, {}, None)
    assert any("Total 全零" in w for w in warnings)
    assert any("end of treatment" in w for w in warnings)
    data["D"] = ["10", "10", "10"]
    data["V"][-1] = "Week 4"
    assert not display_diagnostics(data, list(data), spec, {}, None)


def test_change_scope_by_parameter_and_explicit_exception():
    spec = shell("Include Baseline, Weeks 1, 2 and 3. Show Change from Baseline only at Week 2.",
                 headers=("Parameter", "Visit", "Active"), stubs=2, rows=[["Lab", "Change from Baseline"]])
    labels = ["Baseline", "Week 1", "Week 2", "Week 2 Change from Baseline", "Week 3"]
    data = {"P": ["Alpha"] + [""]*4 + ["Beta"] + [""]*4, "V": labels * 2, "D": ["1"]*10}
    assert validate_programming_note_change_blocks(data, list(data), spec) == 3
    data["V"][-2] = "Week 3 Change from Baseline"
    with pytest.raises(ValueError, match="Beta.*缺少 Week 2"):
        validate_programming_note_change_blocks(data, list(data), spec)


def test_dynamic_truncation_warning_is_scoped():
    from harness.reused.r_static import run_static_r_checks

    spec = shell(rows=[["Preferred Term 1", "xx"]])
    def check(code):
        issues = run_static_r_checks(code, report_spec_mode=True, task_payload={"shell": spec})["issues"]
        return [i["severity"] for i in issues if i["category"] == "statistical_review"]
    assert check("terms <- head(names(freq), 4L)") == ["warning"]
    assert check("terms <- names(freq) # head(x)") == []
    spec["programming_note"] = "Display the top 4 terms."
    assert check("terms <- head(names(freq), 4L)") == []


def test_compact_batch_surfaces_error_before_warnings(tmp_path, monkeypatch):
    import json
    from harness.mcp_server import TflMcpServer

    server = TflMcpServer(default_study=str(tmp_path))
    def submit(root, action, payload):
        assert action == "submit"
        return {"ok": True, "result": {
            "status": "AUTO_CHECK_FAILED", "failure_stage": "outputs",
            "static": {"issues": [{"severity": "warning", "message": "review"}]*5},
            "output_check": {"issues": [{"severity": "error", "report_id": "part", "message": "wrong count"}]},
        }}
    monkeypatch.setattr(server, "_call_core", submit)
    response = server.call_tool("tfl_submit_batch", {"language": "r", "submissions": [{"tfl_id": "synthetic"}]})
    issues = json.loads(response["content"][0]["text"])["result"]["results"][0]["issues"]
    assert len(issues) == 4 and issues[0] == {"severity": "error", "report_id": "part", "message": "wrong count"}
