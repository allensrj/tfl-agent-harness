"""Regression tests for Shell indentation, multi-level headers, wide report_pdf, and acceptance gates."""
from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from reportlab.lib.pagesizes import landscape, letter
from reportlab.pdfgen import canvas

from harness.ars_view import build_study_ars_bundle
from harness.materials import analysis_catalog
from harness.reused.pdf_checks import verify_pdf
from harness.reused.r_static import run_static_r_checks
from harness.reused.report_pdf import render_tfl_pdf
from harness.reused.sas_reports import ReportSpec, validate_display_row_labels
from harness.reused.shell_parser import SHELL_LAYOUT_VERSION, parse_shell_docx, record_to_dict
from harness.review_page import render_annotated_shell
from harness.row_definitions import shell_rows_with_ids
from harness.specs import annotation_warnings, extract_programming_note_visits


def _set_p_ind(paragraph, **attrs: int) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    ind = OxmlElement("w:ind")
    for key, val in attrs.items():
        ind.set(qn(f"w:{key}"), str(val))
    p_pr.append(ind)


def _set_vmerge(cell, val: str | None) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    vm = OxmlElement("w:vMerge")
    if val is not None:
        vm.set(qn("w:val"), val)
    tc_pr.append(vm)


def _write_simple_pdf(path: Path, lines: list[str]) -> None:
    c = canvas.Canvas(str(path), pagesize=landscape(letter))
    c.setFont("Courier", 9)
    y = 560
    for line in lines:
        if line:
            c.drawString(40, y, line)
        y -= 13
    c.showPage()
    c.save()


def test_docx_xml_indentation_and_hanging_indent_preserved(tmp_path):
    doc = Document()
    doc.add_paragraph("Table 14.1.1 Subject Disposition")
    table = doc.add_table(rows=7, cols=4)
    for c_i, text in enumerate(["", "Placebo\nn (%)", "KarXT\nn (%)", "Overall\nn (%)"]):
        table.cell(0, c_i).text = text
    body = [
        ("Number of Screened", {}, ["", "", "xx"]),
        ("Screen Failure [1]", {"firstLine": 220, "firstLineChars": 100}, ["", "", "xx"]),
        ("Withdrawal by Subject", {"firstLine": 440, "firstLineChars": 200}, ["", "", "xx (xx.x)"]),
        ("System Organ Class (SOC)", {"left": 220, "hanging": 220, "hangingChars": 100}, ["xx", "xx", "xx"]),
        ("ATC Level 3", {"left": 220, "leftChars": 100}, ["xx", "xx", "xx"]),
        ("Preferred Term (PT)", {"left": 220, "firstLine": 220}, ["xx", "xx", "xx"]),
    ]
    for r_idx, (lbl, ind_attrs, vals) in enumerate(body, start=1):
        cell = table.cell(r_idx, 0)
        cell.text = lbl
        if ind_attrs:
            _set_p_ind(cell.paragraphs[0], **ind_attrs)
        for c_i, v in enumerate(vals, start=1):
            table.cell(r_idx, c_i).text = v
    doc.add_paragraph("Source data: ADSL")
    docx_path = tmp_path / "indents.docx"
    doc.save(docx_path)

    assert SHELL_LAYOUT_VERSION >= 4
    records = parse_shell_docx(docx_path)
    shell = record_to_dict(records[0])
    rows = [r for r in shell["table"]["rows"] if not r["is_header"]]

    assert [(r["indent_level"], r["cells"][0]) for r in rows] == [
        (0, "Number of Screened"),
        (1, "  Screen Failure [1]"),
        (2, "    Withdrawal by Subject"),
        (0, "System Organ Class (SOC)"),  # hanging=220 cancels left=220
        (1, "  ATC Level 3"),
        (2, "    Preferred Term (PT)"),
    ]

    # row_definitions exposes both raw_row_label and indent_level
    row_items = shell_rows_with_ids(shell)
    assert [(item["row_label"], item["indent_level"], item["raw_row_label"]) for item in row_items[:3]] == [
        ("Number of Screened", 0, "Number of Screened"),
        ("Screen Failure [1]", 1, "  Screen Failure [1]"),
        ("Withdrawal by Subject", 2, "    Withdrawal by Subject"),
    ]

    # XPT stub indentation gate blocks completely flat stub outputs and passes indented ones
    flat_xpt = {
        "ROW": [lbl for lbl, _, _ in body[:3]] + ["Infections and infestations", "Viral infections", "Influenza"],
        "C1": ["", "", "", "1", "1", "1"],
        "C2": ["", "", "", "1", "1", "1"],
        "C3": ["10", "2", "1 (50.0)", "2", "2", "2"],
    }
    with pytest.raises(ValueError, match="缩进层级"):
        validate_display_row_labels(flat_xpt, ["ROW", "C1", "C2", "C3"], shell)

    indented_xpt = {
        **flat_xpt,
        "ROW": [
            "Number of Screened",
            "  Screen Failure [1]",
            "    Withdrawal by Subject",
            "Infections and infestations",
            "  Viral infections",
            "    Influenza",
        ],
    }
    assert validate_display_row_labels(indented_xpt, ["ROW", "C1", "C2", "C3"], shell) > 0


def test_docx_vmerge_shift_headers_annotated_shell_and_wide_report_pdf(tmp_path):
    doc = Document()
    doc.add_paragraph("Table 14.3.4.6.2 Shift from Baseline in ECG Interpretation Safety Set")
    table = doc.add_table(rows=8, cols=13)
    # R0: Baseline spanning cols 1..12
    table.cell(0, 1).text = "Baseline"
    table.cell(0, 1).merge(table.cell(0, 12))
    # R1-R2: vertically merged Placebo / KarXT / Overall spanning 4 cols x 2 rows
    for start, grp in [(1, "Placebo\n(N = xx)"), (5, "KarXT\n(N = xx)"), (9, "Overall\n(N = xx)")]:
        table.cell(1, start).text = grp
        table.cell(1, start).merge(table.cell(1, start + 3))
        _set_vmerge(table.cell(1, start), "restart")
        table.cell(2, start).merge(table.cell(2, start + 3))
        _set_vmerge(table.cell(2, start), "continue")
    # R3: leaf categories
    table.cell(3, 0).text = "Visit"
    cats = ["Normal", "Abnormal, NCS", "Abnormal, CS", "Total"] * 3
    for i, cat in enumerate(cats, start=1):
        table.cell(3, i).text = cat
    # R4: n (%)
    table.cell(4, 0).text = "  Result"
    for i in range(1, 13):
        table.cell(4, i).text = "n (%)"
    # R5..R7: body rows
    table.cell(5, 0).text = "Worst-Case Post-Baseline [1]"
    table.cell(6, 0).text = "    Normal"
    table.cell(7, 0).text = "    Total"
    for r_i in (6, 7):
        for c_i in range(1, 13):
            table.cell(r_i, c_i).text = "xx (xx.x)"
    doc.add_paragraph("Source data: ADEG")
    doc.add_paragraph("Note to programming: Visits include Day 1 - 2 h, Day 3 - Predose, and Day 15/Early Term.")
    docx_path = tmp_path / "shift_ecg.docx"
    doc.save(docx_path)

    shell = record_to_dict(parse_shell_docx(docx_path)[0])
    assert shell["table"]["header_rows"] == 5
    spans = shell["table"]["header_spans"]
    assert any(s["text"] == "Baseline" and s["colspan"] == 12 for s in spans)
    assert any("Placebo" in s["text"] and s["colspan"] == 4 and s["rowspan"] == 2 for s in spans)
    # vMerge continuation row 2 is blank (no duplicate Placebo text)
    assert all(cell == "" for cell in shell["table"]["matrix"][2][1:])

    # Annotated Shell HTML renders colspan, rowspan, and indent classes
    fake_spec = {
        "tfl_id": "21_14_3_4_6_2",
        "analysis": {
            "datasets": ["ADEG"],
            "population": {"dataset": "ADEG", "variable": "SAFFL", "values": ["Y"], "description": "Safety"},
            "treatment": {"dataset": "ADEG", "variable": "TRT01P"},
            "methods": "Shift table",
        },
        "display": {"title": "ECG Shift", "footnotes": [], "required_row_labels": []},
        "row_definitions": [],
    }
    bundle = build_study_ars_bundle("TEST", [{"id": "21_14_3_4_6_2", "spec": fake_spec, "payload": {"number": "14.3.4.6.2", "shell": shell, "schemas": {}}}])
    html = render_annotated_shell(shell, bundle["table_views"]["21_14_3_4_6_2"])
    assert 'colspan="12"' in html
    assert 'colspan="4" rowspan="2"' in html
    assert 'indent-1' in html

    # report_pdf renders all 13 columns cleanly with automatic font scaling and passes verify_pdf header check
    spec_cols = [{"name": "ROW", "label": "Visit"}]
    data = {"ROW": ["Worst-Case Post-Baseline [1]", "    Normal", "    Total", "Day 1 - 2 h", "    Normal", "    Total"]}
    headers = ["Visit"]
    for i, c in enumerate(shell["table"]["columns"][1:], start=1):
        nm = f"C{i}"
        vl = c["validation_label"]
        spec_cols.append({"name": nm, "label": f"{vl} (N={{N}})", "header_n": {"column": f"N{i}"}})
        headers.append(f"{vl} (N={8 if i <= 4 else 24})")
        data[nm] = ["", "12 (100.0)", "12 (100.0)", "", "10 (100.0)", "10 (100.0)"]
        data[f"N{i}"] = [8 if i <= 4 else 24] * 6
    pdf_path = tmp_path / "shift_13col.pdf"
    res = render_tfl_pdf(data, ReportSpec(title="ECG Shift", columns=spec_cols, footnotes=[]), headers, pdf_path, shell=shell, study_id="STUDY-1")
    assert res["font_size"] <= 9
    chk = verify_pdf(pdf_path, shell)
    assert not [i for i in chk["issues"] if i["check"] == "missing_header_labels"]
    assert not [i for i in chk["issues"] if i["check"] == "all_zero_section"]


def test_r_static_rejects_blank_data_headers_and_pdf_checks_catch_eaten_headers_and_zero_worst_case(tmp_path):
    bad_r = """
    tbl <- create_table(df, borders = c("top", "bottom")) %>%
      define(ROW, label = "", width = 2.0) %>%
      define(P_LOW, label = "Placebo\\n(N = 8)", width = 0.55) %>%
      define(P_NORM, label = "", width = 0.55) %>%
      define(P_HIGH, label = "", width = 0.55) %>%
      define(P_TOT, label = "", width = 0.55) %>%
      titles("Table 14.3.4.1.2") %>% footnotes("Note")
    rpt <- create_report(tfl_pdf_path(), output_type = "PDF", orientation = "landscape") %>% add_content(tbl)
    write_report(rpt)
    tfl_export_xpt(df)
    """
    static = run_static_r_checks(bad_r, expected_orientation="landscape")
    assert any(i["severity"] == "error" and "空表头" in i["message"] for i in static["issues"])

    # Synthetic broken PDF: Baseline + leaf headers stuffed into title, missing from header zone,
    # Worst-Case block all zeros while Day 7 is non-zero, and programming_note visits missing.
    shell = {
        "table_number": "14.3.4.6.2",
        "page_orientation": "landscape",
        "title": {"text": "Shift in ECG"},
        "footnotes": [],
        "programming_note": "Visits include Day 1 - 2 h, Day 3 - Predose, and Day 7.",
        "table": {
            "column_count": 5,
            "header_rows": 4,
            "row_label_columns": 1,
            "header_spans": [
                {"row": 0, "col": 0, "colspan": 1, "rowspan": 1, "text": ""},
                {"row": 0, "col": 1, "colspan": 4, "rowspan": 1, "text": "Baseline"},
                {"row": 1, "col": 0, "colspan": 1, "rowspan": 1, "text": ""},
                {"row": 1, "col": 1, "colspan": 4, "rowspan": 1, "text": "Placebo (N = xx)"},
                {"row": 2, "col": 0, "colspan": 1, "rowspan": 1, "text": "Visit"},
                {"row": 2, "col": 1, "colspan": 1, "rowspan": 1, "text": "Normal"},
                {"row": 2, "col": 2, "colspan": 1, "rowspan": 1, "text": "Abnormal, NCS"},
                {"row": 2, "col": 3, "colspan": 1, "rowspan": 1, "text": "Abnormal, CS"},
                {"row": 2, "col": 4, "colspan": 1, "rowspan": 1, "text": "Total"},
                {"row": 3, "col": 0, "colspan": 1, "rowspan": 1, "text": "  Result"},
                {"row": 3, "col": 1, "colspan": 1, "rowspan": 1, "text": "n (%)"},
                {"row": 3, "col": 2, "colspan": 1, "rowspan": 1, "text": "n (%)"},
                {"row": 3, "col": 3, "colspan": 1, "rowspan": 1, "text": "n (%)"},
                {"row": 3, "col": 4, "colspan": 1, "rowspan": 1, "text": "n (%)"},
            ],
            "rows": [
                {"index": 0, "is_header": True, "cells": ["", "Baseline", "Baseline", "Baseline", "Baseline"]},
                {"index": 1, "is_header": True, "cells": ["", "Placebo (N = xx)", "Placebo (N = xx)", "Placebo (N = xx)", "Placebo (N = xx)"]},
                {"index": 2, "is_header": True, "cells": ["Visit", "Normal", "Abnormal, NCS", "Abnormal, CS", "Total"]},
                {"index": 3, "is_header": True, "cells": ["  Result", "n (%)", "n (%)", "n (%)", "n (%)"]},
                {"index": 4, "is_header": False, "cells": ["Worst-Case Post-Baseline [1]", "", "", "", ""]},
                {"index": 5, "is_header": False, "cells": ["    Normal", "xx (xx.x)", "xx (xx.x)", "xx (xx.x)", "xx (xx.x)"]},
            ],
        },
    }
    pdf_path = tmp_path / "broken_shift.pdf"
    _write_simple_pdf(pdf_path, [
        "                  Table 14.3.4.6.2",
        "              Baseline Normal / Abnormal, NCS / Abnormal, CS / Total",
        "",
        "Visit                         Placebo (N = 8)",
        "Worst-Case Post-Baseline [1]",
        "    Normal                    0 (0.0)    0 (0.0)    0 (0.0)    0 (0.0)",
        "    Abnormal, NCS             0 (0.0)    0 (0.0)    0 (0.0)    0 (0.0)",
        "    Total                     0 (0.0)    0 (0.0)    0 (0.0)    0 (0.0)",
        "Day 7",
        "    Normal                    4 (100.0)  0 (0.0)    0 (0.0)    4 (100.0)",
        "    Total                     4 (100.0)  0 (0.0)    0 (0.0)    4 (100.0)",
    ])
    res = verify_pdf(pdf_path, shell)
    by_check = {item["check"]: item for item in res["issues"]}
    assert by_check["missing_header_labels"]["severity"] == "error"
    assert "Baseline" in by_check["missing_header_labels"]["message"]
    assert by_check["all_zero_section"]["severity"] == "error"
    assert by_check["missing_programming_note_visits"]["severity"] == "error"
    assert "Day 1 - 2 h" in by_check["missing_programming_note_visits"]["message"]


def test_analysis_catalog_and_programming_note_visit_warnings():
    data = {
        "PARAMCD": ["INTP", "INTP", "INTP"],
        "PARAM": ["Interpretation"] * 3,
        "AVISITN": [30001.0, 30003.0, 30003.0],
        "AVISIT": ["Day 1", "Day 3", "Day 3"],
        "ATPTN": [1.0, 0.0, 1.0],
        "ATPT": ["2 h", "Predose", "2 h"],
        "AVALC": ["Normal", "Abnormal, NCS", "Abnormal, CS"],
        "BASEC": ["Normal", "Normal", "Abnormal, NCS"],
    }
    cat = analysis_catalog(data)
    assert "parameter_visit_timepoint" in cat
    assert len(cat["parameter_visit_timepoint"]["values"]) == 3
    assert {"PARAMCD": "INTP", "AVALC": "Abnormal, NCS"} in cat["parameter_avalc"]["values"]
    assert {"PARAMCD": "INTP", "BASEC": "Abnormal, NCS"} in cat["parameter_basec"]["values"]

    visits = extract_programming_note_visits(
        "Visits include Day 1 – 2 h, Day 3 – Predose, Day 3 – 2 h, and Day 15/Early Term."
    )
    assert visits == ["Day 1 - 2 h", "Day 3 - Predose", "Day 3 - 2 h", "Day 15/Early Term"]

    schemas = {"ADEG": {"variables": [{"name": c} for c in data]}}
    task = {
        "shell": {
            "programming_note": "Visits include Day 1 – 2 h, Day 3 – Predose, and Day 15/Early Term.",
            "table": {
                "rows": [
                    {"index": 0, "is_header": True, "cells": ["Visit", "Placebo (N = xx)"]},
                    {"index": 1, "is_header": False, "cells": ["Visit 1", ""]},
                ]
            },
        },
        "tracker": {},
    }
    spec = {
        "analysis": {"datasets": ["ADEG"], "methods": "Shift by AVISIT."},
        "display": {"footnotes": [], "required_row_labels": [], "check_subject_counts": True},
        "column_variables": [{"dataset": "ADEG", "variable": "AVISIT"}],
        "row_definitions": [{"row_label": "Visit 1", "variables": ["AVISIT"]}],
    }
    warns = annotation_warnings(spec, schemas, task)
    assert any("ATPT" in w for w in warns)
    assert any("required_row_labels" in w for w in warns)
