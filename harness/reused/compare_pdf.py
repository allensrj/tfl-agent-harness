"""Visual side-by-side / two-line PDF diff renderer for R vs SAS clinical TFL deliverables.

Identical cells retain their original clean clinical appearance.
Differing cells are highlighted in yellow and stack R (top) and SAS (bottom) values on two lines.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from difflib import SequenceMatcher
from io import BytesIO
import os
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from pypdf import PdfReader, PdfWriter
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import BaseDocTemplate, Frame, LongTable, PageTemplate, Paragraph, Spacer

from .report_pdf import _fonts, _header_band_spans, header_rows, title_lines
from .sas_reports import ReportSpec, _normalize_row_label

_YELLOW_VALUE_BG = colors.Color(1.0, 0.929, 0.502)      # #FFED80 (substantive value / row diff)
_YELLOW_ROUND_BG = colors.Color(1.0, 0.976, 0.722)      # #FFF9B8 (last-digit rounding diff)
_YELLOW_BORDER = colors.Color(0.82, 0.62, 0.08)         # #D19E14
_YELLOW_ROUND_BORDER = colors.Color(0.86, 0.73, 0.28)
_BANNER_MATCH_BG = colors.Color(0.92, 0.98, 0.93)
_BANNER_MATCH_BORDER = colors.Color(0.38, 0.72, 0.45)
_BANNER_DIFF_BG = colors.Color(1.0, 0.96, 0.76)
_BANNER_DIFF_BORDER = colors.Color(0.82, 0.62, 0.08)


class _CompareCanvas(Canvas):
    def __init__(self, *args, chrome=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._pages = []
        self._chrome = chrome

    def showPage(self):
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._pages)
        for page_no, state in enumerate(self._pages, 1):
            self.__dict__.update(state)
            if self._chrome:
                self._chrome(self, page_no, total)
            super().showPage()
        super().save()


class _CompareTable(LongTable):
    def draw(self):
        super().draw()
        self.canv.saveState()
        self.canv.setStrokeColor(colors.black)
        self.canv.setLineWidth(0.5)
        self.canv.line(0, 0, self._width, 0)
        self.canv.restoreState()


def _clean_text(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return " ".join(str(value if value is not None else "").translate(
        str.maketrans("‘’–—−", "''---")).split())


def _preserve_indent(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).expandtabs(4)


def align_section_rows(
    r_rows: list[tuple[Any, ...]],
    sas_rows: list[tuple[Any, ...]],
    stub_count: int,
) -> list[tuple[str, tuple[Any, ...] | None, tuple[Any, ...] | None]]:
    """Align R and SAS display rows by normalized stub labels without cascading drift."""
    r_keys = [tuple(_normalize_row_label(c) for c in row[:stub_count]) for row in r_rows]
    s_keys = [tuple(_normalize_row_label(c) for c in row[:stub_count]) for row in sas_rows]
    if len(r_rows) == len(sas_rows) and r_keys == s_keys:
        return [("pair", r, s) for r, s in zip(r_rows, sas_rows)]

    aligned: list[tuple[str, tuple[Any, ...] | None, tuple[Any, ...] | None]] = []
    matcher = SequenceMatcher(None, r_keys, s_keys, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for r, s in zip(r_rows[i1:i2], sas_rows[j1:j2]):
                aligned.append(("pair", r, s))
        elif tag == "replace":
            common = min(i2 - i1, j2 - j1)
            for k in range(common):
                aligned.append(("pair", r_rows[i1 + k], sas_rows[j1 + k]))
            for k in range(i1 + common, i2):
                aligned.append(("r_only", r_rows[k], None))
            for k in range(j1 + common, j2):
                aligned.append(("sas_only", None, sas_rows[k]))
        elif tag == "delete":
            for r in r_rows[i1:i2]:
                aligned.append(("r_only", r, None))
        elif tag == "insert":
            for s in sas_rows[j1:j2]:
                aligned.append(("sas_only", None, s))
    return aligned


def render_section_compare_pdf(
    *,
    section_id: str,
    spec: ReportSpec,
    r_headers: list[str],
    sas_headers: list[str],
    r_rows: list[tuple[Any, ...]],
    sas_rows: list[tuple[Any, ...]],
    shell: dict | None,
    study_id: str,
    diff_classifier,
    output_pdf: Path,
) -> dict[str, Any]:
    """Render one section's visual R vs SAS comparison PDF with yellow-highlighted diffs."""
    primary, fallback, _ = _fonts(os.environ.get("TFL_REPORT_FONT"))
    primary_chars = pdfmetrics.getFont(primary).face.charToGlyph
    fallback_chars = pdfmetrics.getFont(fallback).face.charToGlyph

    def font_for(char: str) -> str:
        return primary if ord(char) in primary_chars else fallback if ord(char) in fallback_chars else primary

    def markup(text: str, *, nowrap: bool = False, color: str | None = None, bold: bool = False) -> str:
        groups: list[list[str]] = []
        for char in str(text):
            f = font_for(char)
            if groups and groups[-1][0] == f:
                groups[-1][1] += char
            else:
                groups.append([f, char])
        body = "".join(
            f'<font name="{f}">' + escape(val).replace(" ", "&nbsp;" if nowrap else " ") + "</font>"
            for f, val in groups
        )
        if color:
            body = f'<font color="{color}">{body}</font>'
        if bold:
            body = f"<b>{body}</b>"
        return body

    size = landscape(letter)
    col_count = len(spec.columns)
    stub_count = max(1, int((shell or {}).get("table", {}).get("row_label_columns") or 1))
    stub_count = min(stub_count, col_count)

    # Pad/normalize headers to col_count
    r_hdrs = [str(r_headers[i]) if i < len(r_headers) else spec.columns[i].label for i in range(col_count)]
    s_hdrs = [str(sas_headers[i]) if i < len(sas_headers) else spec.columns[i].label for i in range(col_count)]

    counts: Counter[str] = Counter()
    header_diff_cols: set[int] = set()
    display_headers: list[str] = []
    for c in range(col_count):
        rt, st = _clean_text(r_hdrs[c]), _clean_text(s_hdrs[c])
        if rt != st:
            header_diff_cols.add(c)
            counts["header"] += 1
            display_headers.append(f"R: {r_hdrs[c]}\nSAS: {s_hdrs[c]}")
        else:
            display_headers.append(r_hdrs[c])

    aligned = align_section_rows(r_rows, sas_rows, stub_count)

    # Pre-classify every body cell: (kind, r_display, sas_display)
    # kind in {"same", "last_digit", "value", "row_label", "r_only", "sas_only"}
    cell_matrix: list[list[tuple[str, str, str]]] = []
    for row_tag, r_row, s_row in aligned:
        row_cells: list[tuple[str, str, str]] = []
        if row_tag == "r_only":
            counts["r_only_row"] += 1
            for c in range(col_count):
                rv = _preserve_indent(r_row[c]) if r_row and c < len(r_row) else ""
                row_cells.append(("r_only", rv, ""))
        elif row_tag == "sas_only":
            counts["sas_only_row"] += 1
            for c in range(col_count):
                sv = _preserve_indent(s_row[c]) if s_row and c < len(s_row) else ""
                row_cells.append(("sas_only", "", sv))
        else:
            for c in range(col_count):
                r_raw = r_row[c] if r_row and c < len(r_row) else ""
                s_raw = s_row[c] if s_row and c < len(s_row) else ""
                r_clean, s_clean = _clean_text(r_raw), _clean_text(s_raw)
                if c < stub_count:
                    if _normalize_row_label(r_clean) != _normalize_row_label(s_clean):
                        counts["row_label"] += 1
                        row_cells.append(("row_label", _preserve_indent(r_raw), _preserve_indent(s_raw)))
                    else:
                        row_cells.append(("same", _preserve_indent(r_raw), _preserve_indent(s_raw)))
                else:
                    if r_clean == s_clean:
                        row_cells.append(("same", r_clean, s_clean))
                    else:
                        kind = diff_classifier(r_clean, s_clean)
                        counts[kind] += 1
                        row_cells.append((kind, r_clean, s_clean))
        cell_matrix.append(row_cells)

    bands = header_rows(display_headers, spec, shell, stub_count)
    band_spans = _header_band_spans(bands, stub_count)
    header_count = len(bands)

    # Measure column widths with automatic scaling down to 6.8pt for dense 13-col tables
    def text_width(text: str, fs: float) -> float:
        return sum(pdfmetrics.stringWidth(ch, font_for(ch), fs) for ch in str(text))

    def cell_lines_for_measure(kind: str, rv: str, sv: str, col: int) -> list[str]:
        if kind == "same":
            return rv.split("\n")
        if kind == "r_only":
            if col == 0:
                return [f"[R only] {rv.strip()}"]
            return [f"R: {rv}" if rv.strip() else ""]
        if kind == "sas_only":
            if col == 0:
                return [f"[SAS only] {sv.strip()}"]
            return [f"SAS: {sv}" if sv.strip() else ""]
        return [f"R: {rv or '—'}", f"SAS: {sv or '—'}"]

    def measure_scale(fs: float, px: float, min_num: float):
        minimum = []
        preferred = []
        for col in range(col_count):
            hdr_lines = [
                line
                for r_idx, row in enumerate(bands)
                if band_spans.get((r_idx, col), col + 1) == col + 1
                for line in str(row[col]).split("\n")
            ]
            body_lines = [
                line
                for row in cell_matrix
                for line in cell_lines_for_measure(*row[col], col)
            ]
            lines = hdr_lines + body_lines
            max_line = max((text_width(line, fs) for line in lines), default=0.0) + px * 2 + 2
            if col < stub_count:
                longest_word = max((text_width(w, fs) for line in lines for w in line.split()), default=0.0) + px * 2
                floor = min(max(78.0, longest_word), 150.0)
                pref = max(floor, min(max_line, 240.0))
                minimum.append(floor)
                preferred.append(pref)
            else:
                floor = max(min_num, min(max_line, 74.0))
                pref = max(floor, min(max_line, 118.0))
                minimum.append(floor)
                preferred.append(pref)
        m = 46.0
        avail = size[0] - m * 2 - 7.2
        if sum(minimum) > avail:
            m = 30.0
            avail = size[0] - m * 2 - 7.2
        return minimum, preferred, m, avail

    scale_candidates = [
        (9.5, 11.0, 3.5, 44.0),
        (8.5, 9.8, 3.0, 38.0),
        (7.5, 8.8, 2.2, 32.0),
        (6.8, 8.0, 1.8, 26.0),
        (6.2, 7.3, 1.5, 22.0),
    ]
    chosen = None
    for fs, ld, px, min_num in scale_candidates:
        minimum, preferred, m, avail = measure_scale(fs, px, min_num)
        if sum(minimum) <= avail:
            chosen = (fs, ld, px, minimum, preferred, m, avail)
            break
    if chosen is None:
        fs, ld, px, min_num = scale_candidates[-1]
        minimum, preferred, m, avail = measure_scale(fs, px, min_num)
        scale_ratio = avail / max(1.0, sum(minimum))
        widths = [w * scale_ratio for w in minimum]
        font_size, leading, pad_x, margin, available = fs, ld, px, m, avail
    else:
        font_size, leading, pad_x, minimum, preferred, margin, available = chosen
        if sum(preferred) <= available:
            widths = [value * available / sum(preferred) for value in preferred]
        else:
            denom = max(1e-6, sum(preferred) - sum(minimum))
            fraction = (available - sum(minimum)) / denom
            widths = [low + (high - low) * fraction for low, high in zip(minimum, preferred)]

    left_style = ParagraphStyle("cmp-left", fontName=primary, fontSize=font_size, leading=leading, alignment=TA_LEFT, spaceBefore=0, spaceAfter=0)
    center_style = ParagraphStyle("cmp-center", parent=left_style, alignment=TA_CENTER)
    banner_style = ParagraphStyle("cmp-banner", fontName=primary, fontSize=8.5, leading=11.0, alignment=TA_CENTER, spaceBefore=0, spaceAfter=0)

    def plain_paragraph(value: str, *, centered: bool = False, numeric: bool = False) -> Paragraph:
        lines = str(value if value is not None else "").expandtabs(4).split("\n")
        indent = len(lines[0]) - len(lines[0].lstrip(" ")) if not centered and lines else 0
        style = center_style if centered else left_style
        if indent:
            style = ParagraphStyle("cmp-indent", parent=left_style, leftIndent=min(text_width(" " * indent, font_size), widths[0] * 0.45))
        html = "<br/>".join(markup(line.lstrip(" ") if indent else line, nowrap=numeric) for line in lines)
        return Paragraph(html, style)

    def diff_paragraph(kind: str, rv: str, sv: str, *, centered: bool = False) -> Paragraph:
        style = center_style if centered else left_style
        if kind == "r_only":
            if not centered:
                label = rv.strip() or "—"
                html = markup("[R only] ", color="#9A3412", bold=True) + markup(label)
            else:
                html = (markup("R: ", color="#1D4ED8", bold=True) + markup(rv or "—", nowrap=True)
                        + "<br/>" + markup("SAS: ", color="#9A3412", bold=True) + markup("—", color="#64748B")) if rv else ""
            return Paragraph(html, style)
        if kind == "sas_only":
            if not centered:
                label = sv.strip() or "—"
                html = markup("[SAS only] ", color="#9A3412", bold=True) + markup(label)
            else:
                html = (markup("R: ", color="#1D4ED8", bold=True) + markup("—", color="#64748B")
                        + "<br/>" + markup("SAS: ", color="#9A3412", bold=True) + markup(sv or "—", nowrap=True)) if sv else ""
            return Paragraph(html, style)
        r_show = rv.strip() if rv.strip() else "—"
        s_show = sv.strip() if sv.strip() else "—"
        html = (
            markup("R: ", color="#1D4ED8", bold=True) + markup(r_show, nowrap=centered)
            + "<br/>"
            + markup("SAS: ", color="#9A3412", bold=True) + markup(s_show, nowrap=centered)
        )
        return Paragraph(html, style)

    titles = title_lines(spec, shell)
    titles_p = [plain_paragraph(t, centered=True) for t in titles]
    title_height = sum(p.wrap(available, size[1])[1] for p in titles_p)

    total_diffs = sum(counts.values())
    if total_diffs == 0:
        banner_text = f"R vs SAS Comparison ({section_id}): MATCHED — 0 differences"
        banner_color = "#166534"
        banner_bg = _BANNER_MATCH_BG
        banner_border = _BANNER_MATCH_BORDER
    else:
        parts = []
        if counts["value"]:
            parts.append(f"Value: {counts['value']}")
        if counts["last_digit"]:
            parts.append(f"Last-digit: {counts['last_digit']}")
        if counts["header"]:
            parts.append(f"Header: {counts['header']}")
        if counts["row_label"] or counts["r_only_row"] or counts["sas_only_row"]:
            parts.append(f"Row/Label: {counts['row_label'] + counts['r_only_row'] + counts['sas_only_row']}")
        detail_str = ", ".join(parts)
        banner_text = (
            f"R vs SAS Comparison ({section_id}): DIFFERENT ({detail_str})   |   "
            "Yellow cells highlight differences — Line 1: R, Line 2: SAS"
        )
        banner_color = "#78350F"
        banner_bg = _BANNER_DIFF_BG
        banner_border = _BANNER_DIFF_BORDER

    banner_p = Paragraph(markup(banner_text, color=banner_color), banner_style)
    banner_h = banner_p.wrap(available - 12, 40)[1] + 5.0

    notes = [plain_paragraph(note) for note in spec.footnotes]
    note_heights = [p.wrap(available, size[1])[1] for p in notes]
    note_height = sum(note_heights)
    repeat_notes = note_height <= min(130, size[1] * 0.25)

    header_label = f"{study_id}  |  R vs SAS Visual Comparison" if study_id else "R vs SAS Visual Comparison"
    header_p = plain_paragraph(" ".join(header_label.split()))
    header_width = max(1.0, available - text_width("Page 9999 of 9999", font_size) - 16)
    header_height = header_p.wrap(header_width, size[1])[1]
    title_top = size[1] - 26 - header_height
    banner_top = title_top - title_height - 4
    top = banner_top - banner_h - 6
    bottom = 52 + (note_height + 6 if repeat_notes and notes else 0)
    if top - bottom < 70:
        repeat_notes = False
        bottom = 52

    table_rows: list[list[Paragraph]] = []
    commands: list[tuple] = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), pad_x),
        ("RIGHTPADDING", (0, 0), (-1, -1), pad_x),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, header_count - 1), 1.5),
        ("BOTTOMPADDING", (0, 0), (-1, header_count - 1), 1.5),
        ("LINEABOVE", (0, 0), (-1, 0), 0.5, colors.black),
        ("LINEBELOW", (0, header_count - 1), (-1, header_count - 1), 0.5, colors.black),
    ]

    for r_idx, h_row in enumerate(bands):
        rendered_hdr = []
        for c_idx, cell_text in enumerate(h_row):
            if r_idx == header_count - 1 and c_idx in header_diff_cols:
                rendered_hdr.append(diff_paragraph("value", r_hdrs[c_idx], s_hdrs[c_idx], centered=c_idx >= stub_count))
                commands.append(("BACKGROUND", (c_idx, r_idx), (c_idx, r_idx), _YELLOW_VALUE_BG))
                commands.append(("BOX", (c_idx, r_idx), (c_idx, r_idx), 0.5, _YELLOW_BORDER))
            else:
                rendered_hdr.append(plain_paragraph(cell_text, centered=c_idx >= stub_count))
        table_rows.append(rendered_hdr)

    for (row_index, col), end in sorted(band_spans.items()):
        commands.append(("SPAN", (col, row_index), (end - 1, row_index)))
        if band_spans.get((row_index + 1, col)) != end:
            commands.append(("LINEBELOW", (col, row_index), (end - 1, row_index), 0.4, colors.black))

    for body_idx, row_cells in enumerate(cell_matrix):
        t_row_idx = header_count + body_idx
        rendered_row: list[Paragraph] = []
        row_has_only = any(k in {"r_only", "sas_only"} for k, _, _ in row_cells)
        if row_has_only:
            commands.append(("BACKGROUND", (0, t_row_idx), (-1, t_row_idx), _YELLOW_VALUE_BG))
            commands.append(("BOX", (0, t_row_idx), (-1, t_row_idx), 0.45, _YELLOW_BORDER))
        for c_idx, (kind, rv, sv) in enumerate(row_cells):
            if kind == "same":
                rendered_row.append(plain_paragraph(rv, centered=c_idx >= stub_count, numeric=c_idx >= stub_count))
            else:
                rendered_row.append(diff_paragraph(kind, rv, sv, centered=c_idx >= stub_count))
                if not row_has_only:
                    bg = _YELLOW_ROUND_BG if kind == "last_digit" else _YELLOW_VALUE_BG
                    bd = _YELLOW_ROUND_BORDER if kind == "last_digit" else _YELLOW_BORDER
                    commands.append(("BACKGROUND", (c_idx, t_row_idx), (c_idx, t_row_idx), bg))
                    commands.append(("BOX", (c_idx, t_row_idx), (c_idx, t_row_idx), 0.45, bd))
                    commands.append(("TOPPADDING", (c_idx, t_row_idx), (c_idx, t_row_idx), 1.5))
                    commands.append(("BOTTOMPADDING", (c_idx, t_row_idx), (c_idx, t_row_idx), 1.5))
        table_rows.append(rendered_row)

    report_table = _CompareTable(
        table_rows,
        colWidths=widths,
        repeatRows=header_count,
        minRowHeights=[leading] * len(table_rows),
        style=commands,
        hAlign="LEFT",
    )
    story: list[Any] = [report_table]
    if notes and not repeat_notes:
        story += [Spacer(1, 6), *notes]

    timestamp = datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S")
    right_x = margin + available

    def draw_chrome(canvas: Canvas, page_no: int, total_pages: int) -> None:
        canvas.saveState()
        canvas.setFillColor(colors.black)
        canvas.setFont(primary, font_size)
        header_p.drawOn(canvas, margin, title_top)
        canvas.drawRightString(right_x, size[1] - 34, f"Page {page_no} of {total_pages}")
        cursor = title_top
        for p in titles_p:
            h = p.wrap(available, size[1])[1]
            cursor -= h
            p.drawOn(canvas, margin, cursor)
        # Draw comparison status banner
        by = banner_top - banner_h
        canvas.saveState()
        canvas.setFillColor(banner_bg)
        canvas.setStrokeColor(banner_border)
        canvas.setLineWidth(0.6)
        canvas.roundRect(margin, by, available, banner_h, 3, fill=1, stroke=1)
        canvas.restoreState()
        bh = banner_p.wrap(available - 12, banner_h)[1]
        banner_p.drawOn(canvas, margin + 6, by + (banner_h - bh) / 2.0)

        if repeat_notes:
            cursor = 52 + note_height
            for p, h in zip(notes, note_heights):
                cursor -= h
                p.drawOn(canvas, margin, cursor)
        canvas.setFillColor(colors.black)
        canvas.setFont(primary, font_size)
        canvas.drawRightString(right_x, 32, f"Output Generated: {timestamp}")
        canvas.restoreState()

    output_pdf.parent.mkdir(parents=True, exist_ok=True)
    frame = Frame(margin, bottom, available, top - bottom, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc = BaseDocTemplate(str(output_pdf), pagesize=size, leftMargin=margin, rightMargin=margin, topMargin=size[1] - top, bottomMargin=bottom)
    doc.addPageTemplates([PageTemplate(id="compare", frames=[frame])])
    doc.build(story, canvasmaker=lambda *a, **kw: _CompareCanvas(*a, chrome=draw_chrome, **kw))
    pages = len(PdfReader(output_pdf).pages)
    return {
        "section": section_id,
        "pages": pages,
        "rows": len(aligned),
        "counts": dict(counts),
        "status": "different" if total_diffs else "matched",
    }


def render_table_compare_pdf(
    *,
    sections: list[dict[str, Any]],
    shell: dict | None,
    study_id: str,
    diff_classifier,
    output_pdf: Path,
) -> dict[str, Any]:
    """Render all sections of one shared table into a single visual comparison PDF."""
    output_pdf.parent.mkdir(parents=True, exist_ok=True)
    if len(sections) == 1:
        sec = sections[0]
        res = render_section_compare_pdf(
            section_id=sec["section"],
            spec=sec["spec"],
            r_headers=sec["r_headers"],
            sas_headers=sec["sas_headers"],
            r_rows=sec["r_rows"],
            sas_rows=sec["sas_rows"],
            shell=shell,
            study_id=study_id,
            diff_classifier=diff_classifier,
            output_pdf=output_pdf,
        )
        return {
            "pages": res["pages"],
            "counts": res["counts"],
            "status": res["status"],
            "sections": [res],
        }

    writer = PdfWriter()
    total_counts: Counter[str] = Counter()
    section_results: list[dict[str, Any]] = []
    tmp_files: list[Path] = []
    try:
        for idx, sec in enumerate(sections):
            sec_pdf = output_pdf.parent / f".{output_pdf.stem}.sec{idx}.pdf"
            tmp_files.append(sec_pdf)
            res = render_section_compare_pdf(
                section_id=sec["section"],
                spec=sec["spec"],
                r_headers=sec["r_headers"],
                sas_headers=sec["sas_headers"],
                r_rows=sec["r_rows"],
                sas_rows=sec["sas_rows"],
                shell=shell,
                study_id=study_id,
                diff_classifier=diff_classifier,
                output_pdf=sec_pdf,
            )
            total_counts.update(res["counts"])
            section_results.append(res)
            writer.append(str(sec_pdf), outline_item=sec["section"])
        with output_pdf.open("wb") as handle:
            writer.write(handle)
        total_pages = len(writer.pages)
    finally:
        writer.close()
        for f in tmp_files:
            f.unlink(missing_ok=True)

    return {
        "pages": total_pages,
        "counts": dict(total_counts),
        "status": "different" if total_counts else "matched",
        "sections": section_results,
    }
