from io import BytesIO

import pytest
from pypdf import PdfReader
from reportlab.pdfgen import canvas

from harness.runner import check_display_rows


def wrapped_pdf(*, reverse_values=False, next_page=False, padded=False):
    destination = BytesIO()
    report = canvas.Canvas(destination, pagesize=(792, 612))
    report.setFont("Helvetica", 10)
    report.drawString(50, 525, "Any treatment-emergent event")
    report.drawString(390, 525, "7 (70.0) [13]")
    report.drawString(530, 525, "2 (20.0) [3]")
    report.drawString(75 if padded else 50, 500, "Event leading to")
    values = ["3 (  30.0) [4]", "1 (  10.0) [1]"] if padded else ["3 (30.0) [4]", "1 (10.0) [1]"]
    if reverse_values:
        values.reverse()
    for x, value in zip((390, 530), values):
        report.drawString(x, 500, value)
    if next_page:
        report.showPage()
        report.setFont("Helvetica", 10)
    report.drawString(50, 488, "drug withdrawal")
    report.drawString(50, 463, "Serious event")
    report.drawString(390, 463, "1 (10.0) [1]")
    report.drawString(530, 463, "0 (0.0) [0]")
    report.save()
    return PdfReader(destination)


@pytest.mark.parametrize("padded", [False, True])
def test_pdf_display_accepts_wrapped_stub_and_exact_values(padded):
    spaces = "  " if padded else ""
    matches = {
        "ROW": ["Any treatment-emergent event", "Event leading to drug withdrawal", "Serious event"],
        "ARM1": ["7 (70.0) [13]", f"3 ({spaces}30.0) [4]", "1 (10.0) [1]"],
        "ARM2": ["2 (20.0) [3]", f"1 ({spaces}10.0) [1]", "0 (0.0) [0]"],
    }
    shell = {"table": {"column_count": 3, "row_label_columns": 1}}
    check_display_rows(wrapped_pdf(padded=padded), matches, shell)
    for reader in (wrapped_pdf(reverse_values=True, padded=padded), wrapped_pdf(next_page=True, padded=padded)):
        with pytest.raises(ValueError, match="第 2 行"):
            check_display_rows(reader, matches, shell)
    mismatched = {**matches, "ARM1": ["7 (70.0) [13]", f"3 ({spaces}30.0) [9]", "1 (10.0) [1]"]}
    with pytest.raises(ValueError, match="第 2 行"):
        check_display_rows(wrapped_pdf(padded=padded), mismatched, shell)


def sparse_pdf(rows_by_page, *, header=False):
    destination = BytesIO()
    pdf = canvas.Canvas(destination, pagesize=(792, 612))
    for rows in rows_by_page:
        pdf.setFont("Helvetica", 10)
        if header:
            for x, text in zip((50, 290, 440, 590), ("Statistic", "Arm A", "Arm B", "Arm C")):
                pdf.drawString(x, 545, text)
        for row_i, cells in enumerate(rows):
            for x, text in zip((50, 290, 440, 590), cells):
                if text:
                    pdf.drawString(x, 525 - 18 * row_i, text)
        pdf.showPage()
    pdf.save()
    return PdfReader(destination)


def match_sparse(reader, rows):
    data = dict(zip(("ROW", "A", "B", "C"), zip(*rows)))
    columns = [{"header": heading} for heading in ("Statistic", "Arm A", "Arm B", "Arm C")]
    check_display_rows(reader, data, {"table": {"column_count": 4, "row_label_columns": 1, "columns": columns}})


@pytest.mark.parametrize(("expected", "shifted"), [
    (("", "7", "8"), ("7", "", "8")),
    (("7", "", "8"), ("7", "8", "")),
    (("7", "8", ""), ("", "7", "8")),
    (("7", "", "7"), ("", "7", "7")),
    (("7", "", ""), ("", "7", "")),
    (("7", "8", "9"), ("8", "7", "9")),
])
def test_pdf_display_rejects_shifted_columns(expected, shifted):
    reference = ("Reference", "11", "22", "33")
    target = ("Event", *expected)
    match_sparse(sparse_pdf([[reference, target]]), [reference, target])
    with pytest.raises(ValueError, match="第 2 行"):
        match_sparse(sparse_pdf([[reference, ("Event", *shifted)]]), [reference, target])


def test_sparse_rows_use_page_local_headers_and_cannot_span_pages():
    first = ("First page", "", "7", "")
    second = ("Second page", "8", "", "8")
    match_sparse(sparse_pdf([[first], [second]], header=True), [first, second])
    with pytest.raises(ValueError, match="第 2 行"):
        match_sparse(sparse_pdf([[first, ("Second page", "", "", "")], [("", "8", "", "8")]], header=True),
                     [first, second])
    with pytest.raises(ValueError, match="第 2 行"):
        match_sparse(sparse_pdf([[first], [("Second page", "8", "8", "")]], header=True), [first, second])


def test_sparse_wrapped_stub_keeps_arm_positions():
    anchor = ("Reference", "11", "22", "33")
    target = ("Treatment leading to withdrawal", "", "7 (87.5) [12]", "")
    lines = [anchor, ("Treatment leading", "", "7 (  87.5) [12]", ""), ("to withdrawal", "", "", "")]
    match_sparse(sparse_pdf([lines]), [anchor, target])
    lines[1] = ("Treatment leading", "7 (  87.5) [12]", "", "")
    with pytest.raises(ValueError, match="第 2 行"):
        match_sparse(sparse_pdf([lines]), [anchor, target])


def test_single_column_page_keeps_order():
    reader = sparse_pdf([[("First",), ("Second",)]])
    check_display_rows(reader, {"ROW": ["First", "Second"]}, {"table": {"column_count": 1}})
