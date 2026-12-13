"""Regression tests for multi-stub-column (row_label_columns > 1) validation and PDF checks."""
from __future__ import annotations

import pytest

from harness.reused.pdf_checks import verify_pdf
from harness.reused.report_pdf import render_tfl_pdf
from harness.reused.sas_reports import (
    ReportSpec,
    required_row_label_order_errors,
    validate_display_row_labels,
)
from harness.reused.statistical_checks import check_paired_counts
from harness.specs import shell_for_display, validate_spec


def _two_stub_shell():
    return {
        "table_number": "14.3.4.1.1",
        "analysis_population": "Safety Population",
        "page_orientation": "landscape",
        "table": {
            "column_count": 4,
            "row_label_columns": 2,
            "columns": [
                {"header": "Parameter", "index": 0, "is_row_label": True},
                {"header": "Visit Statistics", "index": 1, "is_row_label": True},
                {"header": "KarXT (N=10)", "index": 2, "is_row_label": False},
                {"header": "Overall (N=10)", "index": 3, "is_row_label": False},
            ],
            "rows": [
                {"is_header": True, "cells": ["Parameter", "Visit Statistics", "KarXT (N=10)", "Overall (N=10)"]},
                {"is_header": False, "cells": ["Total Score", "Baseline", "", ""]},
                {"is_header": False, "cells": ["", "    n", "xx", "xx"]},
                {"is_header": False, "cells": ["", "    Mean (SD)", "xx.x (xx.xx)", "xx.x (xx.xx)"]},
                {"is_header": False, "cells": ["", "Day 7/Week 1", "", ""]},
                {"is_header": False, "cells": ["", "    n", "xx", "xx"]},
                {"is_header": False, "cells": ["", "    Mean (SD)", "xx.x (xx.xx)", "xx.x (xx.xx)"]},
                {"is_header": False, "cells": ["Subscale Score", "Baseline", "", ""]},
            ],
        },
    }


def test_clean_two_stub_table_passes_flat_and_hierarchical_required_labels():
    shell = _two_stub_shell()
    data = {
        "PARAM": ["Total Score", "", "", "", "", "", "Subscale Score", "", "", "", "", ""],
        "VSTAT": [
            "Baseline", "    n", "    Mean (SD)",
            "Day 7/Week 1", "    n", "    Mean (SD)",
            "Baseline", "    n", "    Mean (SD)",
            "Day 7/Week 1", "    n", "    Mean (SD)",
        ],
        "KARXT": ["", "10", "0.1 (0.50)", "", "9", "0.2 (0.60)", "", "10", "0.0 (0.10)", "", "9", "0.1 (0.20)"],
        "OVERALL": ["", "10", "0.1 (0.50)", "", "9", "0.2 (0.60)", "", "10", "0.0 (0.10)", "", "9", "0.1 (0.20)"],
    }
    required = ["Total Score", "Subscale Score", "Baseline", "Day 7/Week 1", "n", "Mean (SD)"]
    assert validate_display_row_labels(data, list(data), shell, required_labels=required) > 0

    # Inversion in col 1 inside a parameter block must be rejected
    bad_order = {
        **data,
        "VSTAT": [
            "Day 7/Week 1", "    n", "    Mean (SD)",
            "Baseline", "    n", "    Mean (SD)",
            "Baseline", "    n", "    Mean (SD)",
            "Day 7/Week 1", "    n", "    Mean (SD)",
        ],
    }
    with pytest.raises(ValueError, match="行序"):
        validate_display_row_labels(bad_order, list(bad_order), shell, required_labels=required)


def test_two_stub_composite_required_labels_and_reject_hacks():
    shell = _two_stub_shell()
    clean = {
        "PARAM": ["Total Score", "", "", "", "", "", "Subscale Score", "", ""],
        "VSTAT": ["Baseline", "    n", "    Mean (SD)", "Day 7/Week 1", "    n", "    Mean (SD)", "Baseline", "    n", "    Mean (SD)"],
        "KARXT": ["", "10", "0.1 (0.50)", "", "9", "0.2 (0.60)", "", "10", "0.0 (0.10)"],
        "OVERALL": ["", "10", "0.1 (0.50)", "", "9", "0.2 (0.60)", "", "10", "0.0 (0.10)"],
    }
    comp_required = ["Total Score / Baseline", "n", "Mean (SD)", "Subscale Score / Baseline"]
    assert validate_display_row_labels(clean, list(clean), shell, required_labels=comp_required) > 0

    # Reject duplicating col 0 heading into col 1 on a blank-data row
    dup_heading = {
        "PARAM": ["Total Score", "Total Score", "", "", "", "", "", "Subscale Score", "", ""],
        "VSTAT": ["Total Score", "Baseline", "    n", "    Mean (SD)", "Day 7/Week 1", "    n", "    Mean (SD)", "Baseline", "    n", "    Mean (SD)"],
        "KARXT": ["", "", "10", "0.1 (0.50)", "", "9", "0.2 (0.60)", "", "10", "0.0 (0.10)"],
        "OVERALL": ["", "", "10", "0.1 (0.50)", "", "9", "0.2 (0.60)", "", "10", "0.0 (0.10)"],
    }
    with pytest.raises(ValueError, match="重复写入右侧行标签列"):
        validate_display_row_labels(dup_heading, list(dup_heading), shell, required_labels=["Total Score", "Subscale Score"])

    # Reject stuffing "Col0 / Col1" into col 1
    slash_stuff = {
        "PARAM": ["Total Score", "", "", "", "", "", "Subscale Score", "", ""],
        "VSTAT": ["Total Score / Baseline", "    n", "    Mean (SD)", "Day 7/Week 1", "    n", "    Mean (SD)", "Baseline", "    n", "    Mean (SD)"],
        "KARXT": ["", "10", "0.1 (0.50)", "", "9", "0.2 (0.60)", "", "10", "0.0 (0.10)"],
        "OVERALL": ["", "10", "0.1 (0.50)", "", "9", "0.2 (0.60)", "", "10", "0.0 (0.10)"],
    }
    with pytest.raises(ValueError, match="拼接填入单列"):
        validate_display_row_labels(slash_stuff, list(slash_stuff), shell, required_labels=["Total Score / Baseline"])

    # Reject repeating leading grouping label on consecutive rows when Shell leaves continuation blank
    repeat_col0 = {
        "PARAM": ["Total Score", "Total Score", "Total Score", "", "", "", "Subscale Score", "Subscale Score", "Subscale Score"],
        "VSTAT": ["Baseline", "    n", "    Mean (SD)", "Day 7/Week 1", "    n", "    Mean (SD)", "Baseline", "    n", "    Mean (SD)"],
        "KARXT": ["", "10", "0.1 (0.50)", "", "9", "0.2 (0.60)", "", "10", "0.0 (0.10)"],
        "OVERALL": ["", "10", "0.1 (0.50)", "", "9", "0.2 (0.60)", "", "10", "0.0 (0.10)"],
    }
    with pytest.raises(ValueError, match="重复出现"):
        validate_display_row_labels(repeat_col0, list(repeat_col0), shell, required_labels=["Total Score", "Subscale Score"])


def test_three_stub_shift_table_with_docx_hyphen_wrap_and_composites():
    shell = {
        "table_number": "14.3.4.9.2",
        "analysis_population": "Safety Population",
        "page_orientation": "landscape",
        "table": {
            "column_count": 5,
            "row_label_columns": 3,
            "columns": [
                {"header": "Parameter Visit", "index": 0, "is_row_label": True},
                {"header": "Baseline Result", "index": 1, "is_row_label": True},
                {"header": "Post-Baseline Result", "index": 2, "is_row_label": True},
                {"header": "KarXT (N=10)", "index": 3, "is_row_label": False},
                {"header": "Overall (N=10)", "index": 4, "is_row_label": False},
            ],
            "rows": [
                {"is_header": True, "cells": ["Parameter Visit", "Baseline Result", "Post-Baseline Result", "KarXT (N=10)", "Overall (N=10)"]},
                {"is_header": False, "cells": ["Interpretation", "", "", "", ""]},
                {"is_header": False, "cells": ["  Worst Post-\n  Baseline [1]", "Normal", "Normal", "xx (xx.x)", "xx (xx.x)"]},
                {"is_header": False, "cells": ["", "", "Abnormal, NCS", "xx (xx.x)", "xx (xx.x)"]},
            ],
        },
    }
    data = {
        "PVISIT": ["Interpretation", "  Worst Post-Baseline [1]", ""],
        "BASRES": ["", "Normal", ""],
        "POSTRES": ["", "Normal", "Abnormal, NCS"],
        "KARXT": ["", "5 (50.0)", "5 (50.0)"],
        "OVERALL": ["", "5 (50.0)", "5 (50.0)"],
    }
    required = ["Interpretation", "Worst Post-Baseline [1]", "Normal", "Abnormal, NCS"]
    assert validate_display_row_labels(data, list(data), shell, required_labels=required) > 0
    assert required_row_label_order_errors(shell, required) == []


def test_pdf_checks_catches_repeated_col0_on_rendered_pdf(tmp_path):
    shell = _two_stub_shell()
    spec = ReportSpec.model_validate({
        "title": "Test Multi Stub",
        "columns": [
            {"name": "PARAM", "label": "Parameter"},
            {"name": "VSTAT", "label": "Visit Statistics"},
            {"name": "KARXT", "label": "KarXT (N=10)"},
            {"name": "OVERALL", "label": "Overall (N=10)"},
        ],
        "orientation": "landscape",
        "footnotes": [],
    })

    bad_data = {
        "PARAM": ["Total Score", "Total Score", "Total Score"],
        "VSTAT": ["Baseline", "    n", "    Mean (SD)"],
        "KARXT": ["", "10", "0.1 (0.50)"],
        "OVERALL": ["", "10", "0.1 (0.50)"],
    }
    bad_pdf = tmp_path / "bad.pdf"
    render_tfl_pdf(bad_data, spec, ["Parameter", "Visit Statistics", "KarXT (N=10)", "Overall (N=10)"], bad_pdf, shell=shell)
    bad_res = verify_pdf(bad_pdf, shell, direct_reporter=True)
    assert any(issue["check"] == "stub_label_repetition" for issue in bad_res["issues"])

    good_data = {
        "PARAM": ["Total Score", "", ""],
        "VSTAT": ["Baseline", "    n", "    Mean (SD)"],
        "KARXT": ["", "10", "0.1 (0.50)"],
        "OVERALL": ["", "10", "0.1 (0.50)"],
    }
    good_pdf = tmp_path / "good.pdf"
    render_tfl_pdf(good_data, spec, ["Parameter", "Visit Statistics", "KarXT (N=10)", "Overall (N=10)"], good_pdf, shell=shell)
    good_res = verify_pdf(good_pdf, shell, direct_reporter=True)
    assert not any(issue["check"] == "stub_label_repetition" for issue in good_res["issues"])


def test_specs_and_paired_counts_support_multi_stub_tables():
    shell = _two_stub_shell()
    overridden = shell_for_display(shell, {"row_label_overrides": {"Total Score": "PANSS Total"}})
    assert overridden["table"]["rows"][1]["cells"][0] == "PANSS Total"
    assert overridden["table"]["rows"][1]["row_labels"] == ["PANSS Total", "Baseline"]

    task = {
        "id": "13_14_3_4_1_1",
        "shell": shell,
        "schemas": {
            "ADSL": {
                "variables": [
                    {"name": "USUBJID"},
                    {"name": "SAFFL"},
                    {"name": "TRT01A"},
                ],
            },
        },
    }
    spec = {
        "schema_version": "1.0",
        "tfl_id": "13_14_3_4_1_1",
        "analysis": {
            "population": {"dataset": "ADSL", "variable": "SAFFL", "values": ["Y"]},
            "treatment": {"dataset": "ADSL", "variable": "TRT01A", "groups": ["KarXT", "Overall"]},
            "subject_key": "USUBJID",
            "datasets": ["ADSL"],
            "count_unit": "subjects",
            "denominator": "N",
            "methods": "Descriptive",
            "missing_rule": "Observed",
            "total_rule": "Overall",
        },
        "display": {
            "title": "Test",
            "footnotes": [],
            "required_row_labels": ["PANSS Total", "Baseline", "n", "Mean (SD)"],
            "required_row_blocks": {"PANSS Total": ["Baseline"]},
            "row_label_overrides": {"Total Score": "PANSS Total"},
            "orientation": "landscape",
        },
        "sources": [
            {"field": f, "source": "USER", "location": "Test", "quote": "Test"}
            for f in ("population", "treatment", "denominator", "methods", "missing_rule", "total_rule", "display.row_label_overrides")
        ],
        "questions": [],
    }
    assert validate_spec(spec, task)["display"]["row_label_overrides"] == {"Total Score": "PANSS Total"}

    from harness.common import HarnessError
    spec["display"]["required_row_blocks"] = {"PANSS Total / Baseline": ["Mean (SD)", "n"]}
    with pytest.raises(HarnessError) as exc:
        validate_spec(spec, task)
    assert "子行" in str(exc.value.details["errors"])
    spec["display"]["required_row_blocks"] = {"PANSS Total / Baseline": ["n", "Mean (SD)"]}
    validate_spec(spec, task)
    spec["display"]["required_row_labels"] = ["PANSS Total / Visit 1"]
    with pytest.raises(HarnessError) as exc:
        validate_spec(spec, task)
    assert "占位" in str(exc.value.details["errors"])

    # check_paired_counts resets baseline when col 0 parameter changes
    paired_data = {
        "PARAM": ["Param A", "", "", "", "", "", "Param B", "", ""],
        "VSTAT": ["Baseline", "n", "Day 7", "n", "Change from Baseline", "n", "Day 7", "Change from Baseline", "n"],
        "KARXT": ["", "10", "", "9", "", "9", "", "", "8"],
    }
    cov = {}
    check_paired_counts(paired_data, ["PARAM", "VSTAT", "KARXT"], 2, source=None, coverage=cov)
    assert cov["checked"] == 1
    assert cov["unverified"] == 1


def _layout(rows):
    width = len(rows[0])
    return {"table": {"row_label_columns": width-1, "column_count": width,
                      "rows": [{"is_header": False, "cells": list(row)} for row in rows]}}


def _check(rows, shell, **kwargs):
    data = {f"C{i}": list(col) for i, col in enumerate(zip(*rows))}
    return validate_display_row_labels(data, list(data), shell, **kwargs)


def test_fixed_visit_cannot_move_to_another_parent_even_if_each_column_is_ordered():
    rows = [("A", "Baseline", "1"), ("", "Day 7", "2"), ("B", "Baseline", "3")]
    shell = _layout(rows)
    assert _check(rows, shell)
    with pytest.raises(ValueError, match="行序|归属"):
        _check([rows[0], ("B", "Day 7", "2"), ("", "Baseline", "3")], shell)
    with pytest.raises(ValueError, match="行序|归属"):
        _check([rows[0], ("Extra", "Baseline", "1"), *rows[1:]], shell)


def test_composite_count_does_not_reuse_empty_rows_or_single_cell_labels():
    rows = [("A", "Baseline", "1"), ("", "", "")]
    with pytest.raises(ValueError, match="行标签"):
        _check(rows, _layout(rows), required_labels=["A / Baseline"]*2)
    shell = _layout([("SOC 1", "PT 1", "xx")])
    with pytest.raises(ValueError, match="拼接|行标签"):
        _check([("", "Head / Pain", "3")], shell, required_labels=["Head / Pain"])
    with pytest.raises(ValueError, match="行标签"):
        _check([("", "Head / Pain", "3")], shell)
    literal = [("Grade", "Low / High", "5")]
    assert _check(literal, _layout(literal), required_labels=["Low / High"])


def test_repeated_middle_label_allowed_under_new_parent_but_not_within_group():
    rows = [("A", "Normal", "High", "1"), ("", "", "Low", "3"),
            ("B", "Normal", "High", "2")]
    shell = _layout(rows)
    assert _check([("Extra", "Normal", "High", "1"), *rows], shell)
    with pytest.raises(ValueError, match="重复出现"):
        _check([rows[0], rows[1], ("", "Normal", "Other", "2"), rows[2]], shell)


def test_wrongly_joined_value_row_does_not_hide_behind_legitimate_slash():
    rows = [("A", "Day 1", "1"), ("", "Day 7 / Week 1", "2")]
    shell = _layout(rows)
    assert _check(rows, shell)
    with pytest.raises(ValueError, match="拼接"):
        _check([rows[0], ("", "A / Day 3", "1"), rows[1]], shell)


def test_multistub_fixed_columns_preserve_zero_labels_and_indentation():
    rows = [("Score", 0, "1"), ("", 1, "2")]
    with pytest.raises(ValueError, match="行序|行标签"):
        _check([("Score", "", "1"), rows[1]], _layout(rows))
    groups = [("Study", "Baseline", "1"), ("  Part A", "Day 1", "1"), ("  Part B", "Day 2", "1")]
    with pytest.raises(ValueError, match="缩进"):
        _check([(p.strip(), v, n) for p, v, n in groups], _layout(groups))


@pytest.mark.parametrize("same_row", [False, True])
def test_three_stub_pair_counts_follow_visit_column_and_statistic(same_row):
    data = {"PARAM": ["A", "", ""], "VISIT": ["Baseline", "Day 7", "Change from Baseline"],
            "STAT": ["n"]*3, "ARM": ["2", "4", "4"]}
    if not same_row:
        data = {key: [x for val in values for x in ((val, "") if key in ("PARAM", "VISIT") else ("", val))]
                for key, values in data.items()}
    with pytest.raises(ValueError, match="Baseline"):
        check_paired_counts(data, list(data), 3, source="displayed")
    data["ARM"][-1] = "2"
    coverage = {}
    check_paired_counts(data, list(data), 3, source="displayed", coverage=coverage)
    assert coverage["checked"] == 1
    data["PARAM"][-1 if same_row else -2] = "B"
    with pytest.raises(ValueError, match="无法定位 Baseline"):
        check_paired_counts(data, list(data), 3, source="displayed")


def test_overridden_component_can_bind_to_frozen_composite():
    from harness.row_definitions import bind_new_rows, check_row_coverage, shell_rows_with_ids
    shell = _layout([("Score", "  Day 1", "xx")])
    payload = {"shell": shell}
    spec = {"display": {"row_label_overrides": {"Score": "Age"}},
            "row_definitions": [{"row_label": "Age / Day 1"}]}
    assert bind_new_rows(spec, payload)["row_definitions"][0]["row_id"] == "row_0"
    assert check_row_coverage(spec, payload, require_complete=True)["covered"] == 1
    assert shell_rows_with_ids(shell)[0]["raw_row_labels"] == ["Score", "  Day 1"]


def test_wrapped_hyphen_qc_uses_same_labels_as_display():
    from harness.rule_checks import RuleSet, verify
    shell = _layout([("Score", "Post-\n Baseline", "xx")])
    rules = RuleSet.model_validate({"cohorts": {"p": {"dataset": "ADSL"}}, "cells": [
        {"row_id": "row_0", "column": 1, "format": "count_only", "numerator": "p"}]})
    data = {"P": ["Score"], "V": ["Post-Baseline"], "N": ["5"]}
    assert verify(rules, {"p": (5, 5)}, "primary", data, list(data), {}, shell) == 1
    data.update(P=[""], V=["Score / Post-Baseline"])
    with pytest.raises(ValueError, match="无法唯一定位"):
        verify(rules, {"p": (5, 5)}, "primary", data, list(data), {}, shell)


def test_ars_review_aligns_stable_rows_with_overrides_and_blank_stubs():
    from harness.ars_view import _build_annotated_rows

    shell = _layout([("Score", "", ""), ("", "Baseline", "xx"), ("", "", ""),
                     ("Other", "Baseline", "xx")])
    shell["table"]["rows"].insert(0, {"is_header": True, "cells": ["Parameter", "Visit", "Arm"]})
    annotation = {"display": {"row_label_overrides": {"Score": "Age"},
                              "required_row_labels": ["Age", "Age / Baseline", "Other / Baseline"]}}
    data = {"row_definitions": [
        {"row_id": "row_4", "row_label": "Other / Baseline", "variables": ["AVAL"]},
        {"row_id": "row_2", "row_label": "Baseline", "variables": ["BASE"]},
        {"row_id": "row_1", "row_label": "Score", "variables": ["AGE"]},
    ]}
    rows, extra = _build_annotated_rows(shell, annotation, data)
    assert not extra
    assert [r["label"] for r in rows] == ["Age", "Baseline", "", "Other / Baseline"]
    assert rows[0]["kind"] == "header" and rows[2]["kind"] == "spacer"
    assert [r["variables"] for r in rows] == [["AGE"], ["BASE"], [], ["AVAL"]]
    assert [r["is_required"] for r in rows] == [True, True, False, True]
    assert shell["table"]["rows"][1]["cells"][0] == "Score"
    assert rows[0]["cells"] == ["Age", "", ""]


def test_composite_required_blocks_match_only_the_named_parameter():
    rows = [("A", "Baseline", ""), ("", "  n", "1"),
            ("B", "Baseline", ""), ("", "  Mean", "2")]
    blocks = {"A / Baseline": ["n"], "B / Baseline": ["Mean"]}
    annotation = {"display": {"required_row_blocks": blocks}}
    assert _check(rows, _layout(rows), annotation=annotation)
    blocks["B / Baseline"] = ["n"]
    with pytest.raises(ValueError, match="B / Baseline"):
        _check(rows, _layout(rows), annotation=annotation)


def test_dynamic_parameter_does_not_disable_fixed_visit_and_shift_values_can_coincide():
    shell = _layout([("Lab Test 1 (Unit)", "Baseline", "xx")])
    annotation = {"row_definitions": [{"row_label": "Lab Test 1 (Unit) / Baseline",
                                       "row_kind": "category", "variables": ["PARAM"]}]}
    assert _check([("Weight", "Baseline", "4")], shell, annotation=annotation)
    with pytest.raises(ValueError, match="baseline"):
        _check([("Weight", "Day 7", "4")], shell, annotation=annotation)
    # All cells are dynamic, so the count of fixed labels checked is zero.
    assert _check([("Normal", "Normal", "4")], _layout([("Category 1", "Category 2", "xx")])) == 0


def test_pdf_continuation_keeps_parameter_and_visit_from_value_row(tmp_path):
    from pypdf import PdfReader

    rows = [("Score", "Baseline", "n", "5")] + [("", "", f"Grade {i}", "1") for i in range(110)]
    data = dict(zip(["PARAM", "VISIT", "ROW", "A"], zip(*rows)))
    spec = ReportSpec(title="Scores", columns=[{"name": name, "label": name} for name in data])
    path = tmp_path / "multi.pdf"
    render_tfl_pdf(data, spec, list(data), path, shell=_layout(rows))
    pages = PdfReader(path).pages
    assert len(pages) > 2
    assert all("Score / Baseline (Continued)" in p.extract_text() for p in pages[1:])
