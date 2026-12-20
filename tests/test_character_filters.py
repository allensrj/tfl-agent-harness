"""Synthetic checks for display labels, literal comparisons and independent counts."""
import pandas as pd
import pyreadstat
import pytest

from harness import rule_checks
from harness.common import HarnessError
from harness.reused.character_filters import character_filter_issues
from harness.reused.r_static import run_static_r_checks
from harness.reused.sas_reports import _strip_sas_comments
from harness.specs import flag_coding_errors


def payload(name="DCSREAS", profile=None):
    fields = [{"name": name, "type": "string", "profile": profile}, {"name": "ID"}, {"name": "AGE", "type": "double"}]
    return {"schemas": {"ADSL": {"variables": fields}}, "shell": {"table": {"column_count": 2, "rows": []}}}


def issues(language, code, task):
    if language == "sas":
        return character_filter_issues(_strip_sas_comments(code), task, language)
    result = run_static_r_checks(code, report_spec_mode=True, task_payload=task)
    return [i for i in result["issues"] if i["category"] in ("character_filter", "observed_catalog")]


@pytest.mark.parametrize("language,code", [
    ("sas", "F7 = (DCSREAS = 'Completed');"),
    ("sas", "where a.dcsreas ne 'Completed';"),
    ("sas", "if 'Completed' eq dcsreas then output;"),
    ("sas", "if DCSREAS not in ('Completed', '');"),
    ("sas", "if upcase(strip(dcsreas))='Completed';"),
    ("r", 'd$F7 <- d$DCSREAS == "Completed"'),
    ("r", 'filter(d, trimws(DCSREAS) != "Completed")'),
    ("r", 'filter(d, "Completed" == d$DCSREAS)'),
    ("r", 'd[["DCSREAS"]] %in% c("Completed", "")'),
    ("r", 'toupper(trimws(as.character(d$DCSREAS))) %in% "Completed"'),
])
@pytest.mark.parametrize("profile", [None, {"levels": ["COMPLETED"]}, {"levels": ["PRIVATE"], "values_omitted": True}])
def test_disposition_filter_is_not_a_display_label(language, code, profile):
    [issue] = issues(language, "\n" + code, payload(profile=profile))
    assert issue["severity"] == "error" and issue["line"] == 2
    assert "DCSREAS" in issue["message"] and "PRIVATE" not in str(issue)
    assert ("upcase(strip(" if language == "sas" else "toupper(trimws(") in issue["suggestion"]


def test_comments_labels_assignments_blanks_and_normalized_filters():
    assert not issues("sas", """
/* F7=(DCSREAS='Completed'); */
* if DCSREAS='Completed';
label DCSREAS='Completed'; DCSREAS='Completed'; ROW="DCSREAS='Completed'";
if DCSREAS ne '' and upcase(strip(DCSREAS)) in ('COMPLETED', 'OTHER');
if lowcase(strip(dcsreas)) = 'completed' then ROW='Completed';
""", payload())
    assert not issues("r", """
# DCSREAS == 'Completed'
label <- "DCSREAS == 'Completed'"
flag <- toupper(trimws(as.character(d$DCSREAS))) %in% c("COMPLETED", "OTHER")
label <- ifelse(d$DCSREAS != "" & flag, "Completed", "")
""", payload())


@pytest.mark.parametrize("lang,template", [("sas", "if a.custom = '{}';"), ("r", "d$CUSTOM == '{}'")])
def test_profiled_custom_category_only_blocks_proven_mismatch(lang, template):
    task = payload("CUSTOM", {"levels": ["ANSWER"]})
    assert issues(lang, template.format(" Answer"), task)
    for valid in ("ANSWER", "UNOBSERVED"):
        assert not issues(lang, template.format(valid), task)
    assert not issues(lang, template.format("Answer"), payload("CUSTOM", {"levels": ["ANSWER"], "truncated": True}))


@pytest.mark.parametrize("op", ["eq", "in", "ne", "not_in"])
def test_annotation_preserves_label_but_requires_actual_code(op):
    schemas = payload(profile={"levels": ["COMPLETED"]})["schemas"]
    condition = {"op": op, "variable": "DCSREAS"}

    def check(value):
        condition.update({"values": [value]} if op.endswith("in") else {"value": value})
        return flag_coding_errors({"analysis": {"datasets": ["ADSL"]}, "row_definitions": [
            {"row_label": "Completed", "condition": {"op": "not", "condition": condition}}]}, schemas)

    assert "COMPLETED" in check(" Completed ")[0]
    assert not check("COMPLETED")


def test_qc_normalizes_only_declared_character_filters_and_preserves_keys(tmp_path):
    source = tmp_path / "synthetic.xpt"
    pyreadstat.write_xport(pd.DataFrame({
        "ID": ["a", "A", "b", "b", "c", "d"],
        "DCSREAS": ["COMPLETED", " completed", "cOmPlEtEd", "COMPLETED", "", "OTHER"],
    }), source, file_format_version=5)
    exact = {"dataset": "ADSL", "filters": {"DCSREAS": ["Completed"]}}
    folded = {"dataset": "ADSL", "filters": {"DCSREAS": [" Completed "]}, "case_insensitive_filters": ["DCSREAS"]}
    raw = {"cohorts": {"exact": exact, "folded": folded},
           "cells": [{"column": 1, "format": "header_n", "denominator_ref": "folded"}]}
    spec = {"analysis": {"datasets": ["ADSL"], "subject_key": "ID", "qc_rules": raw}}
    rules = rule_checks.rules_for(spec, payload())
    counts = rule_checks.compute(rules, "ID", {"ADSL": source})
    assert counts == {"exact": (0, 0), "folded": (3, 4)}
    for key, values in [("ID", ["a"]), ("AGE", ["30"]), ("DCSREAS", [1]), ("absent", [])]:
        folded["case_insensitive_filters"] = [key]
        folded["filters"] = {key: values} if values else {}
        with pytest.raises(HarnessError) as err:
            rule_checks.rules_for(spec, payload())
        assert err.value.code == "QC_RULE_INVALID"


@pytest.mark.parametrize("lang,raw,normalized", [
    ("sas", "if DCSREAS='COMPLETED';", "if upcase(strip(DCSREAS))='COMPLETED';"),
    ("r", 'DCSREAS == "COMPLETED"', 'toupper(trimws(DCSREAS)) == "COMPLETED"'),
])
def test_exact_match_with_other_spellings_prompts_review(lang, raw, normalized):
    task = payload(profile={"levels": ["Completed", "COMPLETED", " completed"]})
    [partial] = issues(lang, raw, task)
    assert partial["severity"] == "warning"
    assert not issues(lang, normalized, task)
    [impossible] = issues(lang, normalized.replace("COMPLETED", "Completed"), payload(profile={"levels": ["OTHER"]}))
    assert impossible["severity"] == "error"


@pytest.mark.parametrize("ref", ["DCSREAS", "d$DCSREAS"])
def test_1411_normalized_self_assignment(ref):
    assignment = f"{ref} <- toupper(trimws({ref}))"
    test = f'F7 <- {ref} == "COMPLETED"'
    assert not issues("r", assignment + "\n" + test, payload())
    assert not issues("r", assignment + "; " + test, payload())
    assert issues("r", assignment + "\n" + test.replace("COMPLETED", "Completed"), payload())
    assert issues("r", assignment + f"\n{ref} <- old\n" + test, payload())
    assert issues("r", assignment + "\nother$DCSREAS == 'COMPLETED'", payload())


def test_disposition_approved_count_rejects_shared_zero(tmp_path):
    source = tmp_path / "adsl.xpt"
    pyreadstat.write_xport(pd.DataFrame({"ID": ["1", "2", "3", "4"],
        "DCSREAS": ["COMPLETED", "Completed", " completed ", ""]}), source, file_format_version=5)
    rules = rule_checks.RuleSet.model_validate({
        "cohorts": {"done": {"dataset": "ADSL", "filters": {"DCSREAS": ["COMPLETED"]},
                             "case_insensitive_filters": ["DCSREAS"]}},
        "cells": [{"row_id": "row_0", "column": 1, "format": "count_only", "numerator": "done"}]})
    counts = rule_checks.compute(rules, "ID", {"ADSL": source})
    shell = {"table": {"rows": [{"cells": ["Completed", "xx"]}]}}
    data = {"ROW": ["Completed"], "A": ["3"]}
    rule_checks.verify(rules, counts, "primary", data, list(data), {}, shell)
    data["A"] = ["0"]
    with pytest.raises(ValueError):
        rule_checks.verify(rules, counts, "primary", data, list(data), {}, shell)
