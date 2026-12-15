"""Synthetic counterexamples for approval, coverage and statistical guards."""
import pytest
import pandas as pd
import pyreadstat

from harness import rule_checks
from harness.common import HarnessError, read_json
from harness.materials import _should_profile_column
from harness.reused.sas_reports import validate_summary_blocks_by_columns
from harness.reused.statistical_checks import check_statistical_relationships
from harness.service import dispatch
from scripts.create_demo import create_demo


def test_population_binding_and_exception(tmp_path):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    cohort = {"dataset": "ADSL", "filters": {"SAFFL": ["Y"]}}
    spec["analysis"]["qc_rules"] = {"cohorts": {"p": cohort}, "cells": [
        {"format": "header_n", "column": 1, "denominator_ref": "p"}]}
    spec["analysis"]["population"]["values"] = ["Y", "N"]

    def save():
        return dispatch(str(root), "save-spec", {"tfl_id": spec["tfl_id"], "spec": spec})

    with pytest.raises(HarnessError, match="人群"):
        save()
    cohort["population_scope"] = "subset"
    save()
    spec["analysis"]["population"]["values"] = ["N"]
    with pytest.raises(HarnessError, match="人群"):
        save()
    cohort["population_scope"] = "independent"
    save()


def test_repeated_labels_and_coverage(tmp_path):
    data = {"ROW": ["Baseline", "n", "Day 3", "n"], "C": ["", "4", "", "2"]}
    shell = {"table": {"column_count": 2, "rows": [{"cells": [s, "xx"]} for s in data["ROW"]]}}
    rules = rule_checks.RuleSet.model_validate({
        "cohorts": {"p": {"dataset": "ADSL"}},
        "cells": [{"format": "count_only", "row_id": f"row_{i}", "column": 1, "numerator": "p",
                   "preceding_labels": ["Baseline"]} for i in (1, 3)]})
    with pytest.raises(ValueError, match="前置标签"):
        rule_checks.verify(rules, {"p": (4, 4)}, "primary", data, list(data), {}, shell)
    rules.cells[1].preceding_labels = ["Day 3"]
    path = tmp_path / "x.xpt"
    pyreadstat.write_xport(pd.DataFrame(data), path, file_format_version=5)
    result = {"status": "pass", "issues": []}
    rule_checks.audit(rules, {"p": (4, 4)}, [("primary", path, None)], shell, result)
    checks = result["approved_rule_checks"]
    assert checks["status"] == "failed"
    assert (checks["cells_checked"], checks["cells_failed"], checks["cells_not_run"]) == (1, 1, 0)
    data = {"ROW": ["Extra", "n", "Baseline", "n", "Day 3", "n"], "C": ["", "4"]*3}
    rules.cells[1].preceding_labels = ["n", "Baseline"]
    with pytest.raises(ValueError, match="重复"):
        rule_checks.verify(rules, {"p": (4, 4)}, "primary", data, list(data), {}, shell)


@pytest.mark.parametrize("label,value", [("Number of Subjects", "9"), ("n", "9"),
                                         ("Subjects with any TEAE", "7 (87.5) [1]"),
                                         ("Any event", "7 (10.0)")])
def test_subject_bounds(label, value):
    display = {"check_subject_counts": True, "percentage_denominator": "header_n"}

    def check(row, cell):
        check_statistical_relationships({"ROW": [row], "P": [cell]}, ["ROW", "P"], {}, display,
                                        group_limits={"P": 8})

    with pytest.raises(ValueError):
        check(label, value)
    check("Number of TEAEs", "12")
    check("Subjects with any TEAE", "7 (87.5) [12]")
    display.pop("percentage_denominator")
    check("Screen Failure", "4 (66.7)")


@pytest.mark.parametrize("heading", ["Baseline", "Baseline [1]", "Baseline (1)"])
def test_baseline_footnote_pairs(heading):
    data = {"ROW": [heading, "n", "Mean (SD)", "Day 1", "n", "Mean (SD)",
                    "Change from Baseline", "n", "Mean (SD)"],
            "P": ["", "2", "1.0 (2.0)", "", "4", "1.0 (2.0)", "", "4", "1.0 (2.0)"]}
    with pytest.raises(ValueError, match="Baseline"):
        validate_summary_blocks_by_columns(data, list(data), {})
    data["P"][-2] = "2"
    assert validate_summary_blocks_by_columns(data, list(data), {}) == 3


def test_free_text_not_profiled():
    for name in ("AEREAS", "TRT1TXT", "TRTDETAIL", "ARMOTHER", "DCTREAS"):
        assert not _should_profile_column(name)
    assert not _should_profile_column("TRT1TXT", {"TRT1TXT"})
    for name in ("TRT01A", "TRT01PN", "TRT03A", "TRTEMFL", "ARMCD", "ACTARM"):
        assert _should_profile_column(name)


@pytest.mark.parametrize("index", [0, 1, 2])
def test_required_visits_scoped_to_each_parameter(index):
    from harness.reused.sas_reports import required_row_label_order_errors, validate_display_row_labels
    required = ["A", "B", "C", "Baseline", "Post"]
    shell = {"table": {"column_count": 2, "row_label_columns": 1, "rows": []}}
    rows = [s for x in "ABC" for s in (x, "  Baseline", "  Post")]

    def check(rows, blocks=None):
        return validate_display_row_labels({"ROW": rows, "P": [""]*len(rows)}, ["ROW", "P"], shell,
                                           required_labels=required,
                                           annotation={"display": {"required_row_blocks": blocks}})

    assert check(rows)
    pos = 3*index + 1
    rows[pos:pos+2] = rows[pos:pos+2][::-1]
    with pytest.raises(ValueError, match="行序"):
        check(rows)
    conditional = ["A", "  Baseline", "  Post", "B", "  Baseline", "C", "  Baseline"]
    assert check(conditional, {"A": ["Baseline", "Post"], "B": ["Baseline"]})
    with pytest.raises(ValueError, match="Post"):
        check(conditional, {"B": ["Baseline", "Post"]})
    shell["table"]["rows"] = [{"cells": [label, ""]} for label in conditional]
    assert required_row_label_order_errors(shell, required) == []


def test_approved_analysis_identity():
    from harness.reused.sas_reports import report_set
    approved = {"title": "Age - OC"}
    primary = {"title": "Age - OC", "analysis_method": "OC", "columns": [{"name": "ROW", "label": ""}]}
    other = {"title": "Age - LOCF", "analysis_method": "LOCF"}
    with pytest.raises(ValueError, match="analysis_method"):
        report_set({**primary, **other}, [], display=approved)
    with pytest.raises(ValueError, match="analysis_method"):
        report_set({**primary, "analysis_method": None}, [], display=approved)
    with pytest.raises(ValueError, match="parameter"):
        report_set(primary, [], display={**approved, "parameter": "AGE"})
    extra = {"id": "locf", "xpt": "locf.xpt", **other}
    tracker = {"Programming Note": "Produce separate Observed Case and LOCF reports"}
    assert len(report_set(primary, [extra], tracker, display=approved)) == 2
    dual = {"title": "Age - OC and LOCF"}
    assert len(report_set(primary, [extra], display=dual)) == 2
    with pytest.raises(ValueError, match="两节"):
        report_set(primary, [], display=dual)


def test_text_canaries_in_all_projections_and_legacy_profiles(tmp_path, monkeypatch):
    from harness.materials import dataset_schema, load_legacy_flag_profiles

    write = pyreadstat.write_xport

    def with_canaries(frame, *args, **kwargs):
        return write(frame.assign(AEREAS="SENTINEL_REASON", TRT1TXT="SENTINEL_TEXT"), *args, **kwargs)

    monkeypatch.setattr(pyreadstat, "write_xport", with_canaries)
    root = create_demo(tmp_path / "synthetic")
    dispatch(str(root), "preprocess", {})
    tid = read_json(root / "demo-shell_annotation.json")["tfl_id"]
    for detail in ("annotation", "summary", "full"):
        result = dispatch(str(root), "get-task", {"tfl_id": tid, "detail": detail})
        assert "SENTINEL" not in str(result)
        if detail == "annotation":
            assert "Placebo" in str(result["variables_index"]["ADSL"])
    schema = {"profile_version": 2, "variables": [
        {"name": key, "profile": {"levels": ["SENTINEL"]}} for key in ("AEREAS", "TRT1TXT")]}
    load_legacy_flag_profiles(None, {"payload": {"schemas": {"ADSL": schema}}})
    assert "SENTINEL" not in str(schema)
    path = tmp_path / "coded.xpt"
    write(pd.DataFrame({"AEREAS": ["A", "SENTINEL"], "DCSREAS": ["A", "B"]}), path, file_format_version=5)
    coded = dataset_schema(path, "demo", codelist_vars={"AEREAS": {"A"}, "DCSREAS": {"A", "B"}})
    assert "SENTINEL" not in str(coded)
    assert coded["variables"][1]["profile"]["levels"] == ["A", "B"]


def test_dependency_edits_must_return_for_review(tmp_path):
    root = create_demo(tmp_path / "synthetic")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    spec["analysis"]["qc_rules"] = {
        "cohorts": {"p": {"dataset": "ADSL", "filters": {"SAFFL": ["Y"], "TRT01A": ["Placebo"]}}},
        "cells": [{"format": "header_n", "column": 1, "denominator_ref": "p"}]}
    tid = spec["tfl_id"]
    saved = dispatch(str(root), "save-spec", {"tfl_id": tid, "spec": spec})
    version = {"tfl_id": tid, "spec_hash": saved["spec_hash"]}
    change = {"column_variables": [{**spec["column_variables"][0], "variable": "SEX"}]}
    with pytest.raises(HarnessError, match="treatment"):
        dispatch(str(root), "review-spec", {**version, "edits": change, "decision": "approve"})
    new_pop = {"filter_variables": [{**spec["filter_variables"][0], "condition": {
        "op": "in", "variable": "SAFFL", "values": ["Y", "N"]}}]}
    returned = dispatch(str(root), "review-spec", {**version, "edits": new_pop, "decision": "request_changes",
                                                    "comment": "update population"})
    assert returned["state"] == "SPEC_CHANGES_REQUESTED"
    draft = dispatch(str(root), "get-task", {"tfl_id": tid})["spec"]
    assert draft["analysis"]["population"]["values"] == ["Y", "N"]
    with pytest.raises(HarnessError, match="人群"):
        dispatch(str(root), "save-spec", {"tfl_id": tid, "spec": draft})
    draft["analysis"]["qc_rules"]["cohorts"]["p"]["filters"]["SAFFL"] = ["N", "Y"]
    saved = dispatch(str(root), "save-spec", {"tfl_id": tid, "spec": draft})
    result = dispatch(str(root), "review-spec", {"tfl_id": tid, "spec_hash": saved["spec_hash"],
                      "edits": {"table_summary": "Description only"}, "decision": "approve"})
    assert result["state"] == "SPEC_APPROVED"


def test_missing_pairing_source_explicit_or_external():
    frame = {"ROW": ["Day 1", "n", "Change from Baseline", "n"], "P": ["", "5", "", "4"]}
    coverage = {}
    with pytest.raises(ValueError, match="无法定位 Baseline"):
        validate_summary_blocks_by_columns(frame, list(frame), {}, paired_source="displayed")
    validate_summary_blocks_by_columns(frame, list(frame), {}, paired_source="external", paired_coverage=coverage)
    assert coverage["unverified"] == 1 and "外部" in coverage["examples"][0]
    frame["P"][-1] = "6"
    with pytest.raises(ValueError, match="Observed"):
        validate_summary_blocks_by_columns(frame, list(frame), {}, paired_source="external")
