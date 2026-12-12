from pathlib import Path

import pytest
from reportlab.lib.pagesizes import landscape, letter
from reportlab.pdfgen import canvas

from harness.reused.pdf_checks import _pattern_to_regex, verify_pdf
from harness.reused.sas_reports import ReportSpec, validate_display_data


SHELL = {
    "page_orientation": "landscape",
    "table": {
        "row_label_columns": 1,
        "rows": [
            {"cells": ["Preferred Term", "Overall (N=xx)"], "is_header": True},
            {"cells": ["PT 1", "xx ( xx.x) [xx]"], "is_header": False},
        ],
    },
}


def test_event_pattern_preserves_precision_and_required_components():
    pattern = _pattern_to_regex("xx ( xx.x) [xx]")
    assert pattern.fullmatch("28 (87.5) [355]")
    assert pattern.fullmatch("1 (  3.1) [   5 ]")
    for invalid in ("5", "1 (3.1)", "1 (3.10) [5]", "1 (3.1%) [5]", "1 (3.1) [-5]"):
        assert not pattern.fullmatch(invalid)


def test_pdf_zero_check_recognizes_all_three_event_components(tmp_path: Path):
    def check(cell):
        path = tmp_path / "event-table.pdf"
        pdf = canvas.Canvas(str(path), pagesize=landscape(letter))
        pdf.drawString(40, 550, "Preferred Term")
        pdf.drawString(350, 550, "Overall (N=32)")
        pdf.drawString(40, 530, "Headache")
        pdf.drawString(350, 530, cell)
        pdf.save()
        return verify_pdf(path, SHELL)

    zeros = check("0 (   0.0  ) [    0 ]")
    assert zeros["stats"]["value_cells"] == zeros["stats"]["zero_value_cells"] == 1
    assert any(issue["check"] == "all_zero_table" for issue in zeros["issues"])
    nonzero = check("1 (3.1) [8]")
    assert nonzero["stats"]["value_cells"] == 1 and nonzero["stats"]["zero_value_cells"] == 0
    assert nonzero["status"] == "pass"
    assert any(issue["check"] == "format_pattern_mismatch" for issue in check("0")["issues"])


def test_sas_validates_dynamic_event_cells_and_requires_brackets():
    spec = ReportSpec(title="Adverse Events", columns=[
        {"name": "row", "label": "Preferred Term"},
        {"name": "overall", "label": "Overall"},
    ])
    def validate(value):
        return validate_display_data({"row": ["Headache"], "overall": [value]}, spec, SHELL)

    assert validate("1 (3.1) [8]") == 1
    assert validate("0 (  0.0) [ 0]") == 1
    for invalid in ("0", "1 (3.1)", "1 (3.10) [8]", "1 (3.1) [garbled]", "1 (103.1) [8]", "-1 (3.1) [8]"):
        with pytest.raises(ValueError, match="Shell 格式"):
            validate(invalid)
