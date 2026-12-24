"""End-to-end contracts and numerical boundaries for the clinical programming standards."""
from datetime import date
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from reportlab.lib.pagesizes import landscape, letter
from reportlab.pdfgen.canvas import Canvas

from harness.mcp_server import TflMcpServer
from harness.project import DEFAULT as DEFAULT_PROJECT_CONFIG
from harness.reused.pdf_checks import verify_pdf
from harness.reused.program_header import (
    extract_leading_header_comment, program_header_contract, resolve_author_model, validate_program_header,
)
from harness.reused.rounding_rules import ROUNDING_RULE_SPEC
from harness.reused.sas_reports import (
    DisplayMismatch, ReportSpec, _report_headers, align_spec_columns, render_report, static_sas,
    validate_cell_patterns, validate_display_row_labels, validate_no_duplicated_rows,
    validate_nonblank_data_columns, validate_programming_note_change_blocks,
    validate_programming_note_parameters, validate_summary_blocks_by_columns,
)
from harness.reused.statistical_checks import check_percentage, check_statistical_relationships
from harness.rule_checks import _verify_cell
from harness.runner import _check_r_xpt_value_sanity
from harness.service import dispatch
from harness.specs import annotation_warnings, extract_programming_note_parameters, extract_programming_note_visits
from scripts.create_demo import demo_program
from test_workflow import approved, demo_r_report, prepared, study

ROOT = Path(__file__).resolve().parents[1]
MODELS = ("TFL_MODEL", "OPENAI_MODEL", "CODEX_MODEL", "ANTHROPIC_MODEL", "DEEPSEEK_MODEL")


def test_model_precedence_and_unset_contract(monkeypatch):
    for key in MODELS:
        monkeypatch.delenv(key, raising=False)
    assert resolve_author_model() is None
    contract = program_header_contract("age", "sas", title="Age", population="Safety")
    assert contract["author"] == "<Current Model Name> (https://github.com/allensrj/tfl-agent-harness)"
    assert contract["create_date"] == date.today().isoformat()
    assert "Age" in contract["program_purpose"] and "Safety" in contract["template"]
    for key in reversed(MODELS):
        monkeypatch.setenv(key, key)
        assert resolve_author_model() == TflMcpServer()._host_context()["model"] == key
    assert resolve_author_model({"model": "Host Model"}) == "Host Model"


@pytest.mark.parametrize("lang", ["r", "sas"])
def test_leading_header(lang):
    code = demo_program("print(1)" if lang == "r" else "run;", lang)
    prefix = "\ufeff\n" + ("#!/usr/bin/env Rscript\n\n" if lang == "r" else "")
    header = extract_leading_header_comment(prefix + code, lang)
    assert header and header.isascii()
    assert extract_leading_header_comment("x=1;\n" + code, lang) is None
    for section in ("Implementation Notes", "Methodology", "Approach", "Program Logic", "Design Notes"):
        assert not validate_program_header(prefix + code.replace("Implementation Notes", section), lang)
    for field in ("Program Name", "Author", "Create Date", "Program Purpose"):
        assert validate_program_header(code.replace(field, "Missing"), lang)
    for replacement in ["TODO", "TBD", "unknown", "<Model Name>", "<Your Model Name>",
                        "<Current Model Name>", "Reference Template", ""]:
        assert validate_program_header(code.replace("GPT-6", replacement), lang)
    for old, new in [
        ("01_14_1_1", "<tfl_id>"), ("01_14_1_1.", "bad/file."),
        ("https://github.com/allensrj/tfl-agent-harness", "tfl-agent-harness"),
        ("https://github.com/allensrj/tfl-agent-harness", "other"),
        ("01_14_1_1." + ("R" if lang == "r" else "sas"), "table.txt"),
        ("Generate the age table (Safety Set).", "Age"),
        ("Generate", "Générer"), ("AGE", "年龄"),
        (date.today().isoformat(), "2025-02-29"), (date.today().isoformat(), "xxxx-xx-xx"),
        (date.today().isoformat(), "20260101"), ("Implementation Notes:", "Comments:"),
    ]:
        assert validate_program_header(code.replace(old, new), lang), (old, new)
    for prefix in ("Select ADSL", "Use distinct ADSL", "Summarize AGE"):
        assert validate_program_header("\n".join(line for line in code.splitlines() if prefix not in line), lang)
    assert validate_program_header("x=1;\n" + code, lang)
    assert validate_program_header("", lang)


def test_active_reference_headers():
    for lang, glob in (("r", "*.R"), ("sas", "*.sas")):
        files = [p for p in (ROOT / "references" / lang).rglob(glob)
                 if not set(p.parts) & {"archive", "algorithms"} and not (lang == "sas" and p.parent.name == "common")]
        assert len(files) >= 5
        for path in files:
            assert validate_program_header(path.read_text(), lang, task_id=path.stem) == [], path


@pytest.mark.parametrize("lang", ["r", "sas"])
def test_preflight_and_generation_contract(approved, monkeypatch, lang):
    root, spec_hash = approved
    tid = "01_14_1_1"
    monkeypatch.setenv("TFL_MODEL", "Clinical Model")
    package = dispatch(str(root), "get-task", {"tfl_id": tid, "detail": "full"})
    contract = package[f"{lang}_contract"]
    assert contract["program_header"]["author"] == "Clinical Model (https://github.com/allensrj/tfl-agent-harness)"
    assert contract["program_header"]["program_name"] == tid + (".R" if lang == "r" else ".sas")
    assert contract["rounding_rule"] == ROUNDING_RULE_SPEC
    body = "tfl_export_xpt(df)" if lang == "r" else "data work.final; run;"
    def preflight(code):
        return dispatch(str(root), "submit", {"tfl_id": tid, "spec_hash": spec_hash, "language": lang,
                        "code": code, "report_spec": demo_r_report(), "preflight_only": True})
    assert preflight(body)["status"] == "PREFLIGHT_FAILED"
    code = demo_program(body, lang)
    assert preflight(code)["status"] == "PREFLIGHT_PASSED"
    assert preflight(code.replace(tid, "other"))["status"] == "PREFLIGHT_FAILED"
    assert dispatch(str(root), "attempts", {"tfl_id": tid})["attempts"] == []


def shell(label, header, pattern):
    return {"table": {"row_label_columns": 1, "columns": [{"header": "Statistic"}, {"header": header}],
                      "rows": [{"is_header": True, "cells": ["Statistic", header]}, {"cells": [label, pattern]}]}}


@pytest.mark.parametrize("n,N,token", [
    (0, 0, "NE"), (0, 2000, ""), (1, 1001, "<0.1"), (1, 1000, "0.1"), (1, 999, "0.1"),
    (1, 16, "6.3"), (12, 48, "25.0"), (998, 999, "99.9"), (999, 1000, "99.9"),
    (1000, 1001, ">99.9"), (1999, 2000, ">99.9"), (50, 50, "100"),
    (10**40 - 1, 10**40, ">99.9"),
])
def test_exact_percentages_across_validators(n, N, token):
    cell = str(n) + (f" ({token})" if token else "")
    check_percentage(n, N, token, "column A")
    with pytest.raises(ValueError):
        check_percentage(n, N, "0.0" if n == 0 else "100.0", "column A")
    for events in (False, True):
        printed = cell + (f" [{n}]" if events else "")
        data = {"ROW": ["Headache"], "A": [printed]}
        sh = shell("Headache", "Treatment", "xx (xx.xx)" + (" [xx]" if events else ""))
        assert validate_cell_patterns(data, list(data), sh) == 1
        _check_r_xpt_value_sanity(data, list(data), 1)
        display = {"check_subject_counts": True, "percentage_denominator": "header_n"}
        assert check_statistical_relationships(data, list(data), sh, display, group_limits={"A": N}) == 1
        rule = SimpleNamespace(format="n_pct_events" if events else "n_pct", numerator="hits", denominator_ref="pop")
        _verify_cell(rule, "A", {"hits": (n, n), "pop": (N, N)}, data, {}, 0, "A")
    ratio = {"ROW": ["Event"], "A": [f"{n}/{N}" + (f" ({token})" if token else "")]}
    assert check_statistical_relationships(ratio, list(ratio), {}, {}) == 1


@pytest.mark.parametrize("value,n,N,events", [
    ("0 (0)", 0, 2, None), ("0 (0.0)", 0, 2, None), ("0 (NE)", 0, 2, None), ("0", 0, 0, None),
    ("0 (0.0) [0]", 0, 4, 0), ("0 [0]", 0, 0, 0), ("0 [1]", 0, 4, 1),
    ("2 (100.0)", 2, 2, None), ("1 (0.0)", 1, 4000, None), ("1 (99.9)", 1, 1000, None),
    ("1 (6.2)", 1, 16, None), ("1 (3.10)", 1, 32, None), ("1 (3.1%)", 1, 32, None),
])
def test_independent_cell_rejects_invalid_percentage(value, n, N, events):
    rule = SimpleNamespace(format="n_pct" if events is None else "n_pct_events", numerator="hit", denominator_ref="N")
    with pytest.raises(ValueError):
        _verify_cell(rule, "A", {"hit": (n, events), "N": (N, N)}, {"A": [value]}, {}, 0, "A")


@pytest.mark.parametrize("label,header,pattern,valid,invalid", [
    ("Headache", "Overall", "xx (xx.xx)", ["0", "1 (<0.1)", "50 (100)", "999 (99.9)"],
     ["0 (0)", "0 (0.0)", "1 (0.0)", "1 (3.10)", "1 (3.1%)", "2 (100.0)", "-1 (0.1)", "1 (101.0)", "NA"]),
    ("HISPANIC OR LATINO", "Overall", "xx (xx.x)", ["0", "12 (25.0)", "50 (100)"], ["0 (0.0)", "50 (100.0)"]),
    ("Heart Rate (HR)", "Active", "xx (xx.x)", ["0", "5 (12.5)"], ["0 (0.0)"]),
    ("Headache", "Arm", "xx (xx.xx) [xx]", ["0 [0]", "0 (NE) [0]", "1 (<0.1) [1]", "1999 (>99.9) [2500]"],
     ["0", "0 [1]", "1 (33.3)", "0 (0.0) [0]", "2 (99.9) [-1]"]),
    ("n", "Overall", "xx", ["0", "2"], ["", "NE", "-1", "2.0", "0 [0]"]),
    ("p-value", "OR", "xx.xx", ["", "<0.0001", "0.0001", "0.0423", "1.0000", "NE", "NA", "--", "-"],
     ["0.0000", "<0.001", "1.0001", "0.04", "0.042", "1.0"]),
    ("Difference", "P Value", "xx.xxx", ["", "0.1000", "<0.0001"], ["0.100", "0.0000"]),
    ("Odds Ratio", "Overall", "xx.x", ["1.25", "0.30", "1.25 (0.84, 1.86)"], ["1.2", "1.25 (0.8, 1.86)"]),
    ("95% CI", "HR", "xx.x, xx.x", ["[0.84, 1.86]", "1.25 [0.84, 1.86]"], ["(0.8, 1.8)", "1.2 [0.84, 1.86]"]),
    ("OR", "Arm", "xx.x", ["1.00"], ["1.0"]),
    ("Hazard Ratio", "Active", "xx.x", ["0.80"], ["0.800"]),
    ("95% CI", "Arm", "xx.xx, xx.xx", ["(0, 1)", "1.2000 (1.1000, 1.3000)", "NE (NE, NE)", "7.3 (3.9, NE)"],
     ["(0.1, 1.20)", "0.20 [0.1, 0.3]"]),
    ("Median (95% CI)", "Arm", "xx.x (xx.x, xx.x)", ["7.3 (3.9, NE)", "NE (NE, NE)", "12.34 (10.10, 14.58)"],
     ["7.3 (3.90, 10.10)", "7 (3, 10)"]),
    ("Proportion (95% CI)", "Arm", "xx.x", ["2.5 (0.0, 5.0)"], ["2.50 (0.00, 5.00)"]),
    ("Min, Max", "Arm", "xx.xx, xx.xx", ["-2, 1", "0.123, 1.025"], ["1.0, 2", "0.0000, 1.0000", "-0.00, 1.00"]),
    ("Mean (SD)", "Arm", "xx.x (xx.xx)", ["1.5 (1.0)", "1.5678 (0.0123)", "1.00 (NE)", "NE (NE)", "NE (.)"],
     ["1 (2)", "1.0 (2.00)", "1.0", "1.00000 (2.00000)", "-0.00 (1.00)", "NE (1.0)"]),
    ("Median (Q1, Q3)", "Arm", "xx (xx, xx)", ["1.0 (0.1, 2.0)"], ["1 (0, 2)", "1.00 (0.1, 2.0)"]),
    ("Median (Min, Max)", "Arm", "xx (xx, xx)", ["55.0 (40, 70)", "55.00 (40.1, 70.2)"],
     ["55.0 (40.0, 70.0)", "55 (40, 70)"]),
    ("25th, 75th Percentile", "Arm", "xx.x, xx.x", ["3.1, 7.2", "3.10, 7.20"], ["3, 7", "3.1, 7.20"]),
    ("Q1, Q3", "Arm", "xx, xx", ["1.00, 3.00"], ["1, 3", "1.00, 3.0"]),
    ("P25, P75", "Arm", "xx, xx", ["1.00, 3.00"], ["1, 3", "1.00, 3.0"]),
])
def test_display_formats(label, header, pattern, valid, invalid):
    sh = shell(label, header, pattern)
    for value in valid:
        assert validate_cell_patterns({"ROW": [label], "A": [value]}, ["ROW", "A"], sh) == (1 if value else 0)
    for value in invalid:
        with pytest.raises(DisplayMismatch) as error:
            validate_cell_patterns({"ROW": [label], "A": [value]}, ["ROW", "A"], sh)
        assert error.value.cells[0]["actual"] == value


@pytest.mark.parametrize("d", range(4))
def test_continuous_block_precision(d):
    rows = ["n", "Min", "Maximum", "Mean", "SD", "Median", "Q1", "Q3", "P25", "P75"]
    minimum, statistic = f"{2:.{d}f}", f"{2:.{d+1}f}"
    data = {"ROW": rows, "A": ["2", minimum, minimum] + [statistic] * 7}
    assert validate_summary_blocks_by_columns(data, list(data), {}) == 1
    for idx in range(1, len(rows)):
        bad = list(data["A"])
        bad[idx] = bad[idx] + "0" if "." in bad[idx] else "2.0"
        with pytest.raises(ValueError):
            validate_summary_blocks_by_columns({**data, "A": bad}, list(data), {})
    opposite = {"ROW": ["n", "Min", "Mean"], "A": ["4", "1.2", "2.1"]}
    with pytest.raises(ValueError):
        validate_summary_blocks_by_columns(opposite, list(opposite), {})


def test_missing_statistics():
    for n, good, bad in [
        ("0", "NE", "0.0 (0.0)"),
        ("0", "NE (NE)", "5.0 (NE)"),
        ("1", "5.0 (NE)", "5.0 (0.0)"),
        ("1", "5.0 (NE)", "NE (NE)"),
    ]:
        data = {"ROW": ["n", "Mean (SD)"], "A": [n, good]}
        assert validate_summary_blocks_by_columns(data, list(data), {}, allow_all_zero=True) == 1
        with pytest.raises(ValueError):
            validate_summary_blocks_by_columns({**data, "A": [n, bad]}, list(data), {}, allow_all_zero=True)
    # Structured all-missing placeholders are accepted when n=0 for Median (Q1, Q3) and Min, Max
    empty_block = {"ROW": ["n", "Mean (SD)", "Median (Q1, Q3)", "Min, Max"],
                   "A": ["0", "NE (NE)", "NE (NE, NE)", "NE, NE"]}
    assert validate_summary_blocks_by_columns(empty_block, list(empty_block), {}, allow_all_zero=True) == 1
    with pytest.raises(ValueError):
        validate_summary_blocks_by_columns({**empty_block, "A": ["2", "NE (NE)", "NE (NE, NE)", "NE, NE"]},
                                           list(empty_block), {}, allow_all_zero=True)


@pytest.mark.parametrize("label,header,pattern,cell", [
    ("Event", "Arm", "xx (xx.xx)", "50 (100)"), ("Event", "Arm", "xx (xx.xx)", "1 (<0.1)"),
    ("Event", "Arm", "xx (xx.xx)", "1999 (>99.9)"), ("Event", "Arm", "xx (xx.x)", "0"),
    ("Event", "Arm", "xx (xx.xx) [xx]", "0 [0]"), ("Event", "Arm", "xx (xx) [xx]", "1 (<0.1) [1]"),
    ("Event", "Arm", "xx (xx) [xx]", "1999 (>99.9) [2500]"), ("p-value", "Arm", "xx.xx", "<0.0001"),
    ("Statistic", "p-value", "xx.x", "0.0423"), ("Odds Ratio", "Arm", "xx.x", "1.25 (0.84, 1.86)"),
    ("Mean (SD)", "Arm", "xx.x (xx.xx)", "1.000 (2.000)"),
])
def test_rendered_pdf_precision(tmp_path, label, header, pattern, cell):
    path = tmp_path / "table.pdf"
    pdf = Canvas(str(path), pagesize=landscape(letter))
    for y, left, right in [(550, "Statistic", header), (520, label, cell)]:
        pdf.drawString(40, y, left)
        pdf.drawString(350, y, right)
    pdf.save()
    checked = verify_pdf(path, shell(label, header, pattern))
    assert checked["stats"]["value_cells"] == 1
    assert not any(i["check"] == "format_pattern_mismatch" for i in checked["issues"])


def test_pdf_category_range_labels_not_misclassified_as_values(tmp_path):
    path = tmp_path / "bmi.pdf"
    pdf = Canvas(str(path), pagesize=landscape(letter))
    rows = [
        ("Category", "Placebo (N=10)", "Active (N=10)"),
        ("<25", "4 (40.0)", "5 (50.0)"),
        ("25-<30", "4 (40.0)", "0"),
        (">=30", "2 (20.0)", "5 (50.0)"),
        ("65-80", "10 (100)", "0"),
    ]
    for idx, (lbl, c1, c2) in enumerate(rows):
        y = 550 - idx * 24
        pdf.drawString(40, y, lbl)
        pdf.drawString(260, y, c1)
        pdf.drawString(420, y, c2)
    pdf.save()
    sh = {
        "table": {
            "row_label_columns": 1,
            "columns": [{"header": "Category"}, {"header": "Placebo (N=xx)"}, {"header": "Active (N=xx)"}],
            "rows": [
                {"is_header": True, "cells": ["Category", "Placebo (N=xx)", "Active (N=xx)"]},
                {"cells": ["<25", "xx (xx.x)", "xx (xx.x)"]},
                {"cells": ["25-<30", "xx (xx.x)", "xx (xx.x)"]},
                {"cells": [">=30", "xx (xx.x)", "xx (xx.x)"]},
                {"cells": ["65-80", "xx (xx.x)", "xx (xx.x)"]},
            ],
        }
    }
    checked = verify_pdf(path, sh)
    assert checked["stats"]["value_cells"] == 8
    assert not any(i["check"] in {"format_pattern_mismatch", "column_split"} for i in checked["issues"]), checked


def test_header_allows_varied_subheadings_but_blocks_empty_canonical_section():
    varied = """# ============================================================================
# Program Name    : 01_14_1_1.R
# Author          : GPT-6.2 (https://github.com/allensrj/tfl-agent-harness)
# Create Date     : 2026-12-16
# Program Purpose : Generate demographics summary (Safety Set).
# ----------------------------------------------------------------------------
# Implementation Notes:
#   1. Input Datasets & Filtering:
#      - Read ADSL filtered by SAFFL == 'Y'.
#   2. Columns & Treatment Arms:
#      - Grouped by TRT01A (Placebo, Active) with header N from ADSL.
#   3. Rows & Statistics:
#      - AGE summarized with n, Mean (SD), Median, Min, Max.
# ============================================================================
print(1)
"""
    assert validate_program_header(varied, "r", task_id="01_14_1_1") == []
    empty_sec = varied.replace(
        "#   2. Columns & Treatment Arms:\n#      - Grouped by TRT01A (Placebo, Active) with header N from ADSL.",
        "#   2. Column Grouping & Denominators:",
    )
    assert validate_program_header(empty_sec, "r", task_id="01_14_1_1")


@pytest.mark.skipif(not shutil.which("Rscript"), reason="Rscript unavailable")
def test_r_display_helpers():
    code = """
    options(warn = 2)
    source("R/tfl_io.R")
    stopifnot(tfl_infer_precision(c(3, NA)) == 0, tfl_infer_precision(c(.1 + .2, 1)) == 1,
              tfl_infer_precision(12.34) == 2, tfl_infer_precision(.00001, 6) == 3,
              tfl_infer_precision(c(NA_real_, NaN)) == 0, tfl_infer_precision(numeric(0)) == 0)
    stopifnot(identical(tfl_fmt_num(c(-4.125, 4.125, -.0001, NA), 2),
                        c("-4.13", "4.13", "0.00", "NE")))
    # SAS ROUND() 1e-12 tie-fuzz parity on real IEEE-754 summed half-ties without distorting genuine non-ties
    stopifnot(identical(tfl_fmt_num(c(-0.028499999999999834, 0.178499999999999215, 0.178499, -0.028499), 3),
                        c("-0.029", "0.179", "0.178", "-0.028")))
    n <- c(0, 0, 0, 1, 1, 1, 12, 999, 1999, 50)
    N <- c(0, NA, 2, 1001, 1000, 16, 48, 1000, 2000, 50)
    expected <- c("(NE)", "(NE)", "", "(<0.1)", "(0.1)", "(6.3)", "(25.0)", "(99.9)", "(>99.9)", "(100)")
    stopifnot(identical(tfl_fmt_pct(n, N), expected),
              identical(tfl_fmt_npct(n, N), trimws(paste(n, expected))),
              identical(tfl_fmt_npct(n, N, n), paste(trimws(paste(n, expected)), sprintf("[%d]", n))),
              identical(tfl_fmt_npct(0, 0), "0 (NE)"),
              tfl_n_subjects(c("a", " a ", "A")) == 2,
              inherits(try(tfl_fmt_npct(1, 0), silent=TRUE), "try-error"),
              inherits(try(tfl_fmt_pct(1:3, c(10,20)), silent=TRUE), "try-error"),
              inherits(try(tfl_fmt_npct(1:3, c(10,20)), silent=TRUE), "try-error"),
              inherits(try(tfl_fmt_npct(1:3, 10, c(3,4)), silent=TRUE), "try-error"),
              identical(tfl_fmt_npct(0, c(10, 20)), c("0", "0")),
              identical(tfl_fmt_npct(numeric(0), numeric(0)), character(0)))
    stopifnot(identical(tfl_fmt_pvalue(c(0, .00008, .0001, .04225, 1, NA)),
                        c("<0.0001", "<0.0001", "0.0001", "0.0423", "1.0000", "NE")),
              identical(tfl_fmt_ratio(c(1.245, NA)), c("1.25", "NE")),
              identical(tfl_fmt_ci(.84, 1.86, 2), "(0.84, 1.86)"))
    stopifnot(identical(tfl_fmt_date(as.Date(c("2014-01-02", NA))), c("2014-01-02", "")),
              identical(tfl_fmt_date(as.POSIXct("2014-01-02 10:00:00", tz = "UTC")), "2014-01-02"),
              identical(tfl_fmt_date(c(19725, NA)), c("2014-01-02", "")),
              identical(tfl_fmt_date(c("2014-01-02", NA)), c("2014-01-02", "")),
              identical(tfl_fmt_date(as.Date(character(0))), character(0)))
    """
    subprocess.run(["Rscript", "--vanilla", "-e", code], cwd=ROOT, check=True)


def test_sas_missing_dot_in_stub_column_gives_actionable_diagnostic():
    sh = {
        "table": {
            "row_label_columns": 2,
            "columns": [{"header": "Parameter"}, {"header": "Statistic"}, {"header": "Arm"}],
            "rows": [
                {"is_header": True, "cells": ["Parameter", "Statistic", "Arm"]},
                {"cells": ["Glucose", "n", "xx"]},
                {"cells": ["", "Mean (SD)", "xx.x (xx.x)"]},
            ],
        }
    }
    bad = {"P": ["Glucose", "."], "S": ["n", "Mean (SD)"], "A": ["10", "5.2 (1.1)"]}
    with pytest.raises(ValueError, match=r"SAS 缺失符 '\.'"):
        validate_display_row_labels(bad, ["P", "S", "A"], sh)

    good = {"P": ["Glucose", ""], "S": ["n", "Mean (SD)"], "A": ["10", "5.2 (1.1)"]}
    assert validate_display_row_labels(good, ["P", "S", "A"], sh) >= 1


def test_static_sas_opensas_preflight_rules():
    assert any("PROC TRANSPOSE" in e for e in static_sas(
        "proc transpose data=work.den out=work.den_w(prefix=n) id grp; var n; run;"
    ))
    assert any("INPUT" in e for e in static_sas(
        "data work.m; input code $ label & $200.; datalines;\nA Foo Bar\n;\nrun;"
    ))
    assert any("RETAIN" in e for e in static_sas(
        "data work.x; retain n1-n4 0 label $200; run;"
    ))
    # Safe valid patterns must NOT false-positive
    assert static_sas("proc transpose data=work.id out=work.id_w prefix=V; by ord; id grp; var val; run;") == []
    assert static_sas("data work.x; input &vars; run;") == []
    assert static_sas("data work.x; length a $200; retain a '$200'; run;") == []


def test_align_spec_columns_resolves_sas_case_insensitively():
    spec = ReportSpec.model_validate({
        "title": "Demographics",
        "columns": [
            {"name": "COL0", "label": "Parameter"},
            {"name": "COL1", "label": "Placebo (N={N})", "header_n": {"column": "n1"}},
        ],
    })
    data = {"col0": ["Age"], "col1": ["65.0"], "N1": [86]}
    aligned = align_spec_columns(data, spec)
    assert [c.name for c in aligned.columns] == ["col0", "col1"]
    assert aligned.columns[1].header_n.column == "N1"
    assert _report_headers(data, aligned) == ["Parameter", "Placebo (N=86)"]


def test_verify_pdf_all_zero_table_uses_language_specific_hint(tmp_path):
    path = tmp_path / "zeros.pdf"
    pdf = Canvas(str(path), pagesize=landscape(letter))
    for y, left, right in [(550, "Event", "Arm (N=10)"), (520, "Headache", "0")]:
        pdf.drawString(40, y, left)
        pdf.drawString(300, y, right)
    pdf.save()
    sh = shell("Headache", "Arm (N=xx)", "xx (xx.x)")

    sas_res = verify_pdf(path, sh, language="sas")
    sas_msg = next(i["message"] for i in sas_res["issues"] if i["check"] == "all_zero_table")
    assert "SAS WHERE/IF" in sas_msg and "haven" not in sas_msg and "is.na()" not in sas_msg

    r_res = verify_pdf(path, sh, language="r")
    r_msg = next(i["message"] for i in r_res["issues"] if i["check"] == "all_zero_table")
    assert "haven" in r_msg and "is.na()" in r_msg


def test_default_memory_and_bundle_blocked_details(approved):
    from harness.common import HarnessError

    assert DEFAULT_PROJECT_CONFIG["execution"]["memory"] == "2048m"
    root, _ = approved
    with pytest.raises(HarnessError) as exc:
        dispatch(str(root), "merge", {"language": "sas"})
    assert exc.value.code == "BUNDLE_BLOCKED"
    assert exc.value.details["blocked_tfl_ids"] == ["01_14_1_1"]
    assert exc.value.details["validated_tfl_ids"] == []


def test_sas_bootstrap_mount_and_contract_helpers(approved, tmp_path):
    from harness.project import Project
    from harness.runner import sandbox_command

    root, _ = approved
    pkg = dispatch(str(root), "get-task", {"tfl_id": "01_14_1_1", "detail": "full"})
    sas_c = pkg["sas_contract"]
    for helper in ("%tfl_fmt_meansd", "%tfl_fmt_minmax", "%tfl_fmt_num", "%tfl_fmt_npct", "%tfl_stats", "%tfl_final"):
        assert helper in sas_c["helpers"]
    assert "SAS/tfl_macros.sas" in sas_c["note"]

    att = tmp_path / "sas_att"
    att.mkdir()
    (att / "program.sas").write_text("run;\n", encoding="utf-8")
    cmd, _ = sandbox_command(
        Project(root), att, {"id": "sha256:sas"}, root / "data", root / "demo-shell_annotation.json", language="sas"
    )
    assert cmd[-2:] == ["opensas", "/work/harness/bootstrap.sas"]
    assert any(arg.endswith(":/work/harness:ro") and "/SAS:" in arg for arg in cmd)


def test_static_sas_and_r_lazy_closure_and_padding_guards(tmp_path):
    import pandas as pd
    import pyreadstat
    from harness.reused.r_static import run_static_r_checks
    from harness.reused.sas_reports import render_report

    # 1. static_sas catches notmissing(), standalone prefix statement, unstripped var || ' (' || var, and cats(..., ' ', ...)
    assert any("notmissing" in e for e in static_sas("data work.a; x = notmissing(y); run;"))
    assert any("PREFIX" in e for e in static_sas("proc transpose data=work.a out=work.b; prefix V; id g; var v; run;"))
    assert any("strip(" in e for e in static_sas("data work.a; v = ms || ' (' || ss || ')'; run;"))
    assert static_sas("data work.a; v = strip(ms) || ' (' || strip(ss) || ')'; run;") == []
    assert any("CATS()" in e for e in static_sas("data work.a; v = cats(NN, '/', DN, ' ', PCT); run;"))
    assert static_sas("data work.a; v = catx(' ', cats(NN, '/', DN), PCT); run;") == []

    # 2. render_report rejects excessive internal space padding BEFORE PDF width error
    xpt = tmp_path / "padded.xpt"
    df = pd.DataFrame({
        "COL0": ["Mean (SD)"],
        "COL1": ["0.054                                    (0.036                                   )"],
    })
    pyreadstat.write_xport(df, str(xpt), table_name="FINAL", file_format_version=5)
    spec = ReportSpec.model_validate({
        "title": "Lab Summary",
        "columns": [{"name": "COL0", "label": "Statistic"}, {"name": "COL1", "label": "Placebo"}],
    })
    with pytest.raises(ValueError, match=r"大段连续空白"):
        render_report(xpt, spec, tmp_path / "out.pdf")

    # 3. R static check catches lazy closure factory `function(s) function(d) ...` without force()
    r_bad = "mk_soc <- function(s) function(d) d$AEBODSYS == s\ntfl_export_xpt(df)\n"
    r_res = run_static_r_checks(r_bad, report_spec_mode=True)
    assert any(i["category"] == "r_lazy_closure" and i["severity"] == "error" for i in r_res["issues"])
    r_good = "mk_soc <- function(s) { force(s); function(d) d$AEBODSYS == s }\ntfl_export_xpt(df)\n"
    r_res_ok = run_static_r_checks(r_good, report_spec_mode=True)
    assert not any(i["category"] == "r_lazy_closure" for i in r_res_ok["issues"])


def test_ae_hierarchy_completeness_pigeonhole_guard():
    ae_shell = {
        "title": {"text": "Table 14.3.1.2 Treatment-Emergent Adverse Events by SOC and PT"},
        "table": {
            "row_label_columns": 1,
            "columns": [{"header": "SOC / PT"}, {"header": "Placebo (N=86)"}, {"header": "Overall (N=254)"}],
            "rows": [
                {"is_header": True, "cells": ["SOC / PT", "Placebo (N=86)", "Overall (N=254)"]},
                {"cells": ["At Least One TEAE", "xx (xx.x)", "xx (xx.x)"]},
                {"cells": ["SOC 1", "xx (xx.x)", "xx (xx.x)"]},
                {"cells": ["  PT 1", "xx (xx.x)", "xx (xx.x)"]},
            ],
        },
    }
    # Collapsed SAS table (only 1 SOC row with Overall=7 while At Least One TEAE=218)
    collapsed_sas = {
        "ROW": ["At Least One TEAE", "VASCULAR DISORDERS"],
        "C1": ["65 (75.6)", "3 (3.5)"],
        "C2": ["218 (85.8)", "7 (2.8)"],
    }
    with pytest.raises(ValueError, match=r"违背并集不大于合计原则"):
        check_statistical_relationships(collapsed_sas, ["ROW", "C1", "C2"], ae_shell, {})

    # R lazy-closure bug (Placebo summary=65 but ALL detail rows have Placebo=0)
    lazy_r = {
        "ROW": ["At Least One TEAE", "GENERAL DISORDERS", "  PRURITUS"],
        "C1": ["65 (75.6)", "0", "0"],
        "C2": ["218 (85.8)", "120 (47.2)", "110 (43.3)"],
    }
    with pytest.raises(ValueError, match=r"全部 SOC/PT 明细行计数之和为 0"):
        check_statistical_relationships(lazy_r, ["ROW", "C1", "C2"], ae_shell, {})

    # Valid complete table passes
    valid = {
        "ROW": ["At Least One TEAE", "GENERAL DISORDERS", "  PRURITUS", "SKIN DISORDERS"],
        "C1": ["65 (75.6)", "40 (46.5)", "20 (23.3)", "30 (34.9)"],
        "C2": ["218 (85.8)", "120 (47.2)", "80 (31.5)", "110 (43.3)"],
    }
    check_statistical_relationships(valid, ["ROW", "C1", "C2"], ae_shell, {})

    # Threshold >=5% table with 0 detail rows still caught, while valid >=5% subset passes
    thresh_shell = {**ae_shell, "title": {"text": "Table 14.3.1.2.1 TEAEs Occurring in >=5% of Subjects"}}
    empty_thresh = {"ROW": ["At Least One TEAE"], "C1": ["65 (75.6)"], "C2": ["218 (85.8)"]}
    with pytest.raises(ValueError, match=r"缺少任何 SOC/PT 明细行"):
        check_statistical_relationships(empty_thresh, ["ROW", "C1", "C2"], thresh_shell, {})
    valid_thresh = {
        "ROW": ["At Least One TEAE", "PRURITUS"],
        "C1": ["65 (75.6)", "8 (9.3)"],
        "C2": ["218 (85.8)", "30 (11.8)"],
    }
    check_statistical_relationships(valid_thresh, ["ROW", "C1", "C2"], thresh_shell, {})


def test_programming_note_plural_visits_and_parameter_coverage():
    assert extract_programming_note_visits(
        "Include Baseline, Weeks 2, 4, 6, 8 and End of Treatment (AVISITN = 99)."
    ) == ["Baseline", "Week 2", "Week 4", "Week 6", "Week 8", "End of Treatment"]
    assert extract_programming_note_visits(
        "Show Worst first, then Weeks 2, 4 and End of Treatment by AVISITN."
    ) == ["Week 2", "Week 4", "End of Treatment"]
    assert extract_programming_note_visits(
        "Use ABLFL = Y for Baseline and AVISITN for Weeks 2, 4 and 6."
    ) == ["Week 2", "Week 4", "Week 6"]
    assert extract_programming_note_visits(
        "Use only ANL01FL = Y at AVISITN 2, 4, 6 without repeating rows."
    ) == []

    schemas = {
        "ADLBC": {
            "variables": [{"name": "PARAMCD"}, {"name": "PARAM"}],
            "analysis_catalog": {
                "parameters": {
                    "values": [
                        {"PARAMCD": "ALT", "PARAM": "Alanine Aminotransferase (U/L)"},
                        {"PARAMCD": "ALB", "PARAM": "Albumin (g/L)"},
                        {"PARAMCD": "AST", "PARAM": "Aspartate Aminotransferase (U/L)"},
                        {"PARAMCD": "ALP", "PARAM": "Alkaline Phosphatase (U/L)"},
                        {"PARAMCD": "GGT", "PARAM": "Gamma Glutamyl Transferase (U/L)"},
                        {"PARAMCD": "BILI", "PARAM": "Bilirubin (umol/L)"},
                        {"PARAMCD": "ANISO", "PARAM": "Anisocytosis"},
                        {"PARAMCD": "MACROCY", "PARAM": "Macrocytes"},
                    ]
                }
            },
        },
        "ADVS": {
            "variables": [{"name": "PARAMCD"}, {"name": "PARAM"}],
            "analysis_catalog": {
                "parameters": {
                    "values": [
                        {"PARAMCD": "SYSBP", "PARAM": "Systolic Blood Pressure (mmHg)"},
                        {"PARAMCD": "DIABP", "PARAM": "Diastolic Blood Pressure (mmHg)"},
                        {"PARAMCD": "PULSE", "PARAM": "Pulse Rate (beats/min)"},
                    ]
                }
            },
        },
    }

    p1 = extract_programming_note_parameters(
        "Show ALT, ALB and AST in this order. Exclude ANISO, MACROCY.", schemas
    )
    assert [c for c, _ in p1] == ["ALT", "ALB", "AST"]

    p2 = extract_programming_note_parameters(
        "Take ALT, BILI from ADLBHY and ALP, GGT from ADLBC.", schemas
    )
    assert [c for c, _ in p2] == ["ALT", "BILI", "ALP", "GGT"]

    p3 = extract_programming_note_parameters(
        "Include PARAMCD in (SYSBP, DIABP, PULSE) at all scheduled visits.", schemas
    )
    assert [c for c, _ in p3] == ["SYSBP", "DIABP", "PULSE"]

    lab_shell = {
        "programming_note": "Show ALT, ALB and AST in this order. Include Baseline, Weeks 2, 4 and End of Treatment.",
        "table": {
            "row_label_columns": 2,
            "columns": [{"header": "Parameter"}, {"header": "Visit"}, {"header": "Placebo (N=86)"}],
            "rows": [
                {"is_header": True, "cells": ["Parameter", "Visit", "Placebo (N=86)"]},
                {"cells": ["Alanine Aminotransferase (U/L)", "Baseline", "xx.x"]},
                {"cells": ["…", "…", "…"]},
            ],
        },
    }
    truncated = {
        "COL0": ["Alanine Aminotransferase (U/L)", ""],
        "COL1": ["Baseline", "Week 2"],
        "COL2": ["20.1", "21.3"],
    }
    with pytest.raises(ValueError, match=r"缺失 2/3 项：ALB、AST"):
        validate_programming_note_parameters(truncated, ["COL0", "COL1", "COL2"], lab_shell, schemas)
    assert validate_programming_note_parameters(
        truncated, ["COL0", "COL1", "COL2"], lab_shell, schemas, allow_all_zero=True
    ) == 0

    complete = {
        "COL0": [
            "Alanine Aminotransferase (U/L)",
            "Albumin (g/L)",
            "Aspartate Aminotransferase (U/L)",
        ],
        "COL1": ["Baseline", "Baseline", "Baseline"],
        "COL2": ["20.1", "42.0", "22.5"],
    }
    assert validate_programming_note_parameters(complete, ["COL0", "COL1", "COL2"], lab_shell, schemas) == 3

    # Phase 1 annotation_warnings flags partial required_row_labels missing visits or parameters
    partial_spec = {
        "analysis": {"datasets": ["ADLBC"]},
        "display": {"required_row_labels": ["Alanine Aminotransferase (U/L) / Baseline", "Week 2"]},
        "row_definitions": [],
    }
    warns = annotation_warnings(partial_spec, schemas, task={"shell": lab_shell, "tracker": {}})
    assert any("Week 4" in w and "End of Treatment" in w for w in warns), warns
    assert any("ALB" in w and "AST" in w for w in warns), warns


def test_opensas_if_n_eq_1_without_stop_and_duplicated_row_guards():
    bad_sas = (
        "data work.rows;\n"
        "  length col0 $200;\n"
        "  if _N_=1 then set work.header;\n"
        "  ROWID=1; col0='Randomized'; output;\n"
        "run;\n"
    )
    assert any("stop;" in e and "静默翻倍" in e for e in static_sas(bad_sas))
    good_stop = bad_sas.replace("run;", "  stop;\nrun;")
    assert static_sas(good_stop) == []
    good_two_sets = (
        "data work.x;\n"
        "  if _N_=1 then set work.header;\n"
        "  set work.body;\n"
        "run;\n"
    )
    assert static_sas(good_two_sets) == []

    summary_shell = {"table_number": "14.1.1", "title": {"text": "Subject Disposition"}, "table": {"row_label_columns": 1}}
    dup_data = {
        "COL0": ["Randomized", "Randomized", "Treated", "Treated"],
        "COL1": ["86", "86", "86 (100)", "86 (100)"],
    }
    with pytest.raises(ValueError, match=r"2 处相邻完全重复的非空数据行"):
        validate_no_duplicated_rows(dup_data, ["COL0", "COL1"], summary_shell)
    clean_data = {"COL0": ["Randomized", "Treated"], "COL1": ["86", "86 (100)"]}
    assert validate_no_duplicated_rows(clean_data, ["COL0", "COL1"], summary_shell) == 2
    listing_shell = {"table_number": "16.2.7.1", "title": {"text": "Adverse Events Listing"}, "table": {"row_label_columns": 1}}
    assert validate_no_duplicated_rows(dup_data, ["COL0", "COL1"], listing_shell) == 0
    assert validate_no_duplicated_rows(dup_data, ["COL0", "COL1"], summary_shell, allow_all_zero=True) == 0


def test_programming_note_change_blocks_guard():
    wt_shell = {
        "table_number": "14.3.3.2",
        "title": {"text": "Body Weight over Time"},
        "programming_note": "Include Baseline, Weeks 2, 4, 6, 8 and End of Treatment (AVISITN = 99).",
        "table": {
            "row_label_columns": 2,
            "rows": [
                {"is_header": True, "cells": ["Parameter", "Visit / Statistic", "Placebo (N=86)"]},
                {"cells": ["Weight (kg)", "Baseline", ""]},
                {"cells": ["", "Week 8", ""]},
                {"cells": ["", "Week 8 Change from Baseline", ""]},
                {"cells": ["", "Week 8 Percent (%) Change from Baseline", ""]},
            ],
        },
    }
    truncated = {
        "P": ["Weight (kg)"] + [""] * 7,
        "V": ["Baseline", "Week 2", "Week 4", "Week 6", "Week 8", "Week 8 Change from Baseline", "Week 8 Percent (%) Change from Baseline", "End of Treatment"],
        "C1": ["", "62.1", "62.2", "62.3", "62.4", "0.3", "0.5", "62.5"],
    }
    with pytest.raises(ValueError, match=r"Change from Baseline / Percent \(%\) Change from Baseline"):
        validate_programming_note_change_blocks(truncated, ["P", "V", "C1"], wt_shell)
    assert validate_programming_note_change_blocks(truncated, ["P", "V", "C1"], wt_shell, allow_all_zero=True) == 0

    # Complete per-visit layout passes
    visits = ["Week 2", "Week 4", "Week 6", "Week 8", "End of Treatment"]
    full_v = ["Baseline"]
    for v in visits:
        full_v.extend([v, f"{v} Change from Baseline", f"{v} Percent (%) Change from Baseline"])
    full = {"P": ["Weight (kg)"] + [""] * (len(full_v) - 1), "V": full_v, "C1": ["62.0"] * len(full_v)}
    assert validate_programming_note_change_blocks(full, ["P", "V", "C1"], wt_shell) == 5

    # Stacked-section layout (Observed -> Change from Baseline -> Percent Change from Baseline) also passes
    stacked_v = ["Baseline", *visits, "Change from Baseline", *visits, "Percent (%) Change from Baseline", *visits]
    stacked = {"P": ["Weight (kg)"] + [""] * (len(stacked_v) - 1), "V": stacked_v, "C1": ["62.0"] * len(stacked_v)}
    assert validate_programming_note_change_blocks(stacked, ["P", "V", "C1"], wt_shell) == 5


def test_wide_listing_pdf_wraps_prose_columns_and_order_conflict_names_pair(tmp_path):
    import pandas as pd
    import pyreadstat
    from harness.launcher import prepare_for_agent

    # 1. Wide 8-column Listing 16.2.7.1 with 130-char SOC/PT/Verbatim renders cleanly without overflow
    xpt = tmp_path / "ae_listing.xpt"
    df = pd.DataFrame({
        "C1": ["Participant ID 01-701-1015 Actual treatment Placebo Age / Sex / Race 63 / F / W", "1", "2"],
        "C2": [
            "",
            "GENERAL DISORDERS AND ADMINISTRATION SITE CONDITIONS / APPLICATION SITE ERYTHEMA / APPLICATION SITE ERYTHEMA",
            "SKIN AND SUBCUTANEOUS TISSUE DISORDERS / PRURITUS GENERALISED / GENERALIZED PRURITUS",
        ],
        "C3": ["", "2014-01-03 (2) / 2014-01-20 (19)", "2014-02-01 (31) / 2014-02-10 (40)"],
        "C4": ["", "Y", "Y"],
        "C5": ["", "MILD", "MODERATE"],
        "C6": ["", "N", "N"],
        "C7": ["", "PROBABLE", "POSSIBLE"],
        "C8": ["", "NOT RECOVERED/NOT RESOLVED", "RECOVERED/RESOLVED"],
    })
    pyreadstat.write_xport(df, str(xpt), table_name="FINAL", file_format_version=5)
    listing_shell = {
        "table_number": "16.2.7.1",
        "title": {"number": "16.2.7.1", "text": "Adverse Events", "population": "Safety Population"},
        "table": {
            "row_label_columns": 1,
            "columns": [
                {"header": "AE No."},
                {"header": "System Organ Class / Preferred Term / Reported Term"},
                {"header": "Start / End Date (Study Day)"},
                {"header": "TEAE"},
                {"header": "Severity"},
                {"header": "SAE"},
                {"header": "Relationship"},
                {"header": "Outcome"},
            ],
            "rows": [
                {"is_header": True, "cells": ["AE No.", "System Organ Class / Preferred Term / Reported Term", "Start / End Date (Study Day)", "TEAE", "Severity", "SAE", "Relationship", "Outcome"]},
                {"cells": ["xx", "xxxx", "YYYY-MM-DD (xx)", "x", "xxxx", "x", "xxxx", "xxxx"]},
            ],
        },
    }
    spec = ReportSpec.model_validate({
        "title": "Adverse Events",
        "columns": [
            {"name": "C1", "label": "AE No."},
            {"name": "C2", "label": "System Organ Class /\nPreferred Term /\nReported Term"},
            {"name": "C3", "label": "Start / End Date\n(Study Day)"},
            {"name": "C4", "label": "TEAE"},
            {"name": "C5", "label": "Severity"},
            {"name": "C6", "label": "SAE"},
            {"name": "C7", "label": "Relationship"},
            {"name": "C8", "label": "Outcome"},
        ],
    })
    out_pdf = tmp_path / "listing20.pdf"
    res = render_report(xpt, spec, out_pdf, shell=listing_shell)
    assert res["layout"]["pages"] >= 1
    assert res["layout"]["wrap_columns"] == [1, 7]
    # Saved layout round-trip also succeeds
    out_pdf2 = tmp_path / "listing20_replay.pdf"
    res2 = render_report(xpt, spec, out_pdf2, shell=listing_shell, layout=res["layout"])
    assert res2["layout"]["pages"] == res["layout"]["pages"]

    # 2. required_row_labels order-conflict message names the exact inverted pair
    sh_ord = {
        "table": {
            "row_label_columns": 1,
            "rows": [
                {"is_header": True, "cells": ["Parameter", "Arm"]},
                {"cells": ["Hematology", ""]},
                {"cells": ["Basophils (GI/L)", "10"]},
                {"cells": ["Chemistry", ""]},
            ],
        }
    }
    data_ord = {"P": ["Hematology", "Basophils (GI/L)", "Chemistry"], "A": ["", "10", ""]}
    with pytest.raises(ValueError, match=r"'Basophils \(GI/L\)' .*'Chemistry'"):
        validate_display_row_labels(
            data_ord, ["P", "A"], sh_ord,
            required_labels=["Hematology", "Chemistry", "Basophils (GI/L)"],
        )

    # 3. OpenCode prepare_for_agent writes hard permission.bash deny rules for extend_attempts.py and state.sqlite
    study_dir = tmp_path / "oc_study"
    study_dir.mkdir()
    prepare_for_agent("opencode", study_dir)
    import json
    oc_cfg = json.loads((study_dir / "opencode.json").read_text(encoding="utf-8"))
    assert oc_cfg["permission"]["bash"]["*extend_attempts.py*"] == "deny"
    assert oc_cfg["permission"]["bash"]["*state.sqlite*"] == "deny"
    assert oc_cfg["permission"]["bash"]["*harness.cli*"] == "deny"


def test_listing_cell_patterns_nonblank_data_and_date_epoch_guards():
    from harness.reused.r_static import run_static_r_checks

    # 1. Two-stub-column Listing (16.2.4.1) accepts free-text, demographic composites, and blank missing measures,
    #    while still validating genuinely numeric measurement columns and blocking negative zero.
    listing20 = {
        "table_number": "16.2.4.1",
        "title": {"number": "16.2.4.1", "text": "Participant Demographics and Baseline Characteristics"},
        "table": {
            "row_label_columns": 2,
            "columns": [
                {"header": "Participant ID"}, {"header": "Actual Treatment"},
                {"header": "Age / Sex / Race"}, {"header": "Ethnicity"},
                {"header": "Height (cm)"}, {"header": "Education (years)"}, {"header": "ADAS-Cog"},
            ],
            "rows": [
                {"is_header": True, "cells": ["Participant ID", "Actual Treatment", "Age / Sex / Race", "Ethnicity", "Height (cm)", "Education (years)", "ADAS-Cog"]},
                {"cells": ["xx-xxx-xxxx", "Placebo", "xx / x / x", "xxxx", "xxx.x", "xx", "xx.xx"]},
                {"cells": ["xx-xxx-xxxx", "Xanomeline Low Dose", "xx / x / x", "xxxx", "", "xx", "xx.xx"]},
            ],
        },
    }
    cols20 = ["PID", "TRT", "DEMOG", "ETHNIC", "HT", "EDU", "ADAS"]
    good20 = {
        "PID": ["01-701-1015", "01-701-1023"],
        "TRT": ["Placebo", "Xanomeline Low Dose"],
        "DEMOG": ["63 / F / W", "64 / M / W"],
        "ETHNIC": ["HISPANIC OR LATINO", "NOT HISPANIC OR LATINO"],
        "HT": ["147.3", ""],
        "EDU": ["16", "14"],
        "ADAS": ["14.67", "NE"],
    }
    assert validate_cell_patterns(good20, cols20, listing20) >= 4
    bad_num = {**good20, "HT": ["abc", ""]}
    with pytest.raises(DisplayMismatch):
        validate_cell_patterns(bad_num, cols20, listing20)
    bad_neg0 = {**good20, "ADAS": ["-0.0", "12.00"]}
    with pytest.raises(DisplayMismatch):
        validate_cell_patterns(bad_neg0, cols20, listing20)

    # 2. Ghost blank-data-column Listing/Table is rejected unless allow_all_zero=True
    ghost19 = {
        "PID": ["Participant ID", "Actual Treatment"],
        "TRT": ["Placebo", "Xanomeline Low Dose"],
        "DEMOG": ["", ""],
        "SAF": ["", ""],
    }
    with pytest.raises(ValueError, match=r"全部数据列.*均为空白"):
        validate_nonblank_data_columns(ghost19, ["PID", "TRT", "DEMOG", "SAF"], listing20)
    assert validate_nonblank_data_columns(ghost19, ["PID", "TRT", "DEMOG", "SAF"], listing20, allow_all_zero=True) == 0
    assert validate_nonblank_data_columns(good20, cols20, listing20) > 0

    # 3. R and SAS 10-year date-epoch corruption traps are caught statically
    r_bad = 'd <- format(as.Date(as.numeric(adsl$TRTSDT), origin = "1960-01-01"), "%Y-%m-%d")\ntfl_export_xpt(df)\n'
    r_res = run_static_r_checks(r_bad, report_spec_mode=True)
    assert any(i["category"] == "r_date_epoch_trap" and i["severity"] == "error" for i in r_res["issues"])
    r_good_helper = 'd <- tfl_fmt_date(adsl$TRTSDT)\ntfl_export_xpt(df)\n'
    assert not any(i["category"] == "r_date_epoch_trap" for i in run_static_r_checks(r_good_helper, report_spec_mode=True)["issues"])
    r_good_guarded = 'd <- if (inherits(x, "Date")) format(x, "%Y-%m-%d") else format(as.Date(as.numeric(x), origin = "1960-01-01"), "%Y-%m-%d")\ntfl_export_xpt(df)\n'
    assert not any(i["category"] == "r_date_epoch_trap" for i in run_static_r_checks(r_good_guarded, report_spec_mode=True)["issues"])

    assert any("3653" in e for e in static_sas("data work.a; FDATE = strip(put(TRTSDT-3653, yymmdd10.)); run;"))
    assert static_sas("data work.a; FDATE = strip(put(TRTSDT, yymmdd10.)); run;") == []
