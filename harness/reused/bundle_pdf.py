"""Build merged TFL PDF bundles with a clickable front-page Table of Contents and PDF bookmarks."""
from __future__ import annotations

from datetime import datetime
from io import BytesIO
import os
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Link
from pypdf.generic import Fit
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import BaseDocTemplate, Frame, LongTable, PageTemplate, Paragraph, Spacer

from .report_pdf import _fonts


class _TrackedTOCTable(LongTable):
    """LongTable that records page-space bounding boxes for TOC rows carrying _toc_entry_idx."""

    def __init__(self, data, *, link_sink: list[tuple[int, float, float, float, float, int]] | None = None, **kwargs):
        super().__init__(data, **kwargs)
        self._link_sink = link_sink if link_sink is not None else []

    def split(self, availWidth, availHeight):
        parts = super().split(availWidth, availHeight)
        for part in parts:
            part._link_sink = self._link_sink
        return parts

    def draw(self):
        super().draw()
        ox, oy = self.canv.absolutePosition(0, 0)
        page_index = self.canv.getPageNumber() - 1
        total_w = sum(self._colWidths)
        total_h = sum(self._rowHeights)
        cursor_y = oy + total_h
        for row_cells, row_h in zip(self._cellvalues, self._rowHeights):
            top_y = cursor_y
            bot_y = cursor_y - row_h
            cursor_y = bot_y
            if not row_cells:
                continue
            first_cell = row_cells[0]
            if isinstance(first_cell, (list, tuple)) and first_cell:
                first_cell = first_cell[0]
            entry_idx = getattr(first_cell, "_toc_entry_idx", None)
            if entry_idx is not None and row_h > 0:
                self._link_sink.append((page_index, ox, bot_y, ox + total_w, top_y, entry_idx))


class _CountedCanvas(Canvas):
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


def _markup_builder(primary: str, fallback: str):
    primary_chars = pdfmetrics.getFont(primary).face.charToGlyph
    fallback_chars = pdfmetrics.getFont(fallback).face.charToGlyph

    def font_for(char: str) -> str:
        return primary if ord(char) in primary_chars else fallback if ord(char) in fallback_chars else primary

    def markup(text: str, *, bold: bool = False, color: str | None = None) -> str:
        groups: list[list[str]] = []
        for char in str(text):
            f = font_for(char)
            if groups and groups[-1][0] == f:
                groups[-1][1] += char
            else:
                groups.append([f, char])
        body = "".join(f'<font name="{f}">{escape(val)}</font>' for f, val in groups)
        if color:
            body = f'<font color="{color}">{body}</font>'
        if bold:
            body = f"<b>{body}</b>"
        return body

    return markup


def _render_toc_pdf(
    *,
    study_id: str,
    title: str,
    subtitle: str,
    entries: list[dict[str, Any]],
    start_pages: list[int] | None,
    excluded: list[dict[str, Any]],
    footer_note: str,
    timestamp: str,
) -> tuple[bytes, list[tuple[int, float, float, float, float, int]]]:
    primary, fallback, _ = _fonts(os.environ.get("TFL_REPORT_FONT"))
    markup = _markup_builder(primary, fallback)
    size = landscape(letter)  # 792 x 612 pt
    margin = 44.0
    available = size[0] - 2 * margin  # 704 pt

    base = ParagraphStyle("toc-base", fontName=primary, fontSize=9.5, leading=12.5, alignment=TA_LEFT, spaceBefore=0, spaceAfter=0)
    center = ParagraphStyle("toc-center", parent=base, alignment=TA_CENTER)
    right = ParagraphStyle("toc-right", parent=base, alignment=TA_RIGHT)
    hdr_left = ParagraphStyle("toc-hdr-l", parent=base, fontSize=9.5, leading=12.5)
    hdr_center = ParagraphStyle("toc-hdr-c", parent=center, fontSize=9.5, leading=12.5)
    hdr_right = ParagraphStyle("toc-hdr-r", parent=right, fontSize=9.5, leading=12.5)
    title_style = ParagraphStyle("toc-title", fontName=primary, fontSize=14, leading=18, alignment=TA_CENTER, spaceBefore=0, spaceAfter=0)
    sub_style = ParagraphStyle("toc-sub", fontName=primary, fontSize=9.5, leading=13, alignment=TA_CENTER, spaceBefore=0, spaceAfter=0)
    note_style = ParagraphStyle("toc-note", parent=base, fontSize=9, leading=12)

    title_p = Paragraph(markup(title, color="#102A43"), title_style)
    sub_p = Paragraph(markup(subtitle, color="#334E68"), sub_style)
    study_p = Paragraph(markup(" ".join(str(study_id or "").split())), note_style) if study_id else None

    title_h = title_p.wrap(available, size[1])[1]
    sub_h = sub_p.wrap(available, size[1])[1]
    top_chrome = 34.0 + 16.0 + title_h + 4.0 + sub_h + 12.0
    bottom_chrome = 52.0

    # Column widths summing to 704 pt
    col_widths = [78.0, 412.0, 108.0, 48.0, 58.0]
    header_row = [
        Paragraph(markup("Table", color="#102A43"), hdr_left),
        Paragraph(markup("Title / Population", color="#102A43"), hdr_left),
        Paragraph(markup("Status", color="#102A43"), hdr_center),
        Paragraph(markup("Pages", color="#102A43"), hdr_right),
        Paragraph(markup("Page", color="#102A43"), hdr_right),
    ]

    status_colors = {
        "ok": "#166534",
        "warn": "#92400E",
        "diff": "#991B1B",
        "neutral": "#334E68",
    }
    status_bg = {
        "warn": colors.Color(1.0, 0.976, 0.769),  # light yellow
        "diff": colors.Color(1.0, 0.945, 0.65),   # warm yellow
    }

    rows = [header_row]
    row_styles: list[tuple] = [
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, 0), 5),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 5),
        ("TOPPADDING", (0, 1), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 1), (-1, -1), 3.5),
        ("BACKGROUND", (0, 0), (-1, 0), colors.Color(0.929, 0.949, 0.969)),
        ("LINEABOVE", (0, 0), (-1, 0), 0.75, colors.black),
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.black),
        ("LINEBELOW", (0, -1), (-1, -1), 0.75, colors.black),
    ]

    for idx, item in enumerate(entries):
        row_no = idx + 1
        table_num = str(item.get("table_number") or item.get("tfl_id") or "")
        entry_title = str(item.get("title") or "")
        population = str(item.get("population") or "").strip()
        title_html = markup(entry_title, color="#102A43")
        if population:
            title_html += f'<br/><font size="8.2" color="#486581">{markup(population)}</font>'
        status_text = str(item.get("status") or "AUTO_VALIDATED")
        tone = str(item.get("status_tone") or "neutral")
        s_color = status_colors.get(tone, "#334E68")
        page_cnt = str(item.get("pages", ""))
        start_pg = str(start_pages[idx]) if start_pages is not None else "999"

        cell0 = Paragraph(markup(table_num, color="#1D4ED8"), base)
        cell0._toc_entry_idx = idx  # type: ignore[attr-defined]
        rows.append([
            cell0,
            Paragraph(title_html, base),
            Paragraph(markup(status_text, color=s_color), center),
            Paragraph(markup(page_cnt, color="#334E68"), right),
            Paragraph(markup(start_pg, color="#1D4ED8"), right),
        ])
        if idx % 2 == 1:
            row_styles.append(("BACKGROUND", (0, row_no), (-1, row_no), colors.Color(0.98, 0.988, 0.996)))
        if tone in status_bg:
            row_styles.append(("BACKGROUND", (2, row_no), (2, row_no), status_bg[tone]))
        if row_no < len(entries):
            row_styles.append(("LINEBELOW", (0, row_no), (-1, row_no), 0.3, colors.Color(0.84, 0.88, 0.92)))

    links: list[tuple[int, float, float, float, float, int]] = []
    story: list[Any] = [
        _TrackedTOCTable(
            rows,
            link_sink=links,
            colWidths=col_widths,
            repeatRows=1,
            style=row_styles,
            hAlign="LEFT",
        )
    ]

    if excluded:
        story.append(Spacer(1, 14))
        excl_hdr = Paragraph(
            markup(f"PARTIAL DRAFT — Excluded tables ({len(excluded)}):", color="#92400E"),
            ParagraphStyle("excl-hdr", parent=base, fontSize=10, leading=14),
        )
        story.append(excl_hdr)
        story.append(Spacer(1, 4))
        excl_rows = [
            [
                Paragraph(markup("Table ID", color="#78350F"), hdr_left),
                Paragraph(markup("Exclusion Reason", color="#78350F"), hdr_left),
                Paragraph(markup("Latest Status", color="#78350F"), hdr_left),
            ]
        ]
        for ex in excluded:
            excl_rows.append([
                Paragraph(markup(str(ex.get("tfl_id") or "")), base),
                Paragraph(markup(str(ex.get("reason") or "")), base),
                Paragraph(markup(str(ex.get("latest_status") or "—")), base),
            ])
        story.append(
            LongTable(
                excl_rows,
                colWidths=[180.0, 280.0, available - 460.0],
                repeatRows=1,
                style=[
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ("TOPPADDING", (0, 0), (-1, -1), 3.5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.Color(1.0, 0.96, 0.84)),
                    ("BACKGROUND", (0, 1), (-1, -1), colors.Color(1.0, 0.99, 0.94)),
                    ("BOX", (0, 0), (-1, -1), 0.5, colors.Color(0.85, 0.65, 0.2)),
                    ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.Color(0.85, 0.65, 0.2)),
                ],
                hAlign="LEFT",
            )
        )

    def draw_chrome(canvas: Canvas, page_no: int, total_pages: int) -> None:
        canvas.saveState()
        canvas.setFont(primary, 9)
        canvas.setFillColor(colors.Color(0.2, 0.3, 0.4))
        if study_p is not None:
            study_p.wrap(available * 0.65, 20)
            study_p.drawOn(canvas, margin, size[1] - 34)
        canvas.drawRightString(margin + available, size[1] - 30, f"TOC Page {page_no} of {total_pages}")
        y = size[1] - 50 - title_h
        title_p.wrap(available, title_h + 10)
        title_p.drawOn(canvas, margin, y)
        y -= (4.0 + sub_h)
        sub_p.wrap(available, sub_h + 10)
        sub_p.drawOn(canvas, margin, y)

        canvas.setStrokeColor(colors.Color(0.8, 0.84, 0.88))
        canvas.setLineWidth(0.4)
        canvas.line(margin, 40, margin + available, 40)
        canvas.setFont(primary, 8.5)
        canvas.setFillColor(colors.Color(0.35, 0.42, 0.5))
        canvas.drawString(margin, 28, footer_note)
        canvas.drawRightString(margin + available, 28, f"Output Generated: {timestamp}")
        canvas.restoreState()

    buf = BytesIO()
    frame = Frame(
        margin,
        bottom_chrome,
        available,
        size[1] - top_chrome - bottom_chrome,
        leftPadding=0,
        rightPadding=0,
        topPadding=0,
        bottomPadding=0,
    )
    doc = BaseDocTemplate(
        buf,
        pagesize=size,
        leftMargin=margin,
        rightMargin=margin,
        topMargin=top_chrome,
        bottomMargin=bottom_chrome,
    )
    doc.addPageTemplates([PageTemplate(id="toc", frames=[frame])])
    doc.build(story, canvasmaker=lambda *a, **kw: _CountedCanvas(*a, chrome=draw_chrome, **kw))
    return buf.getvalue(), links


def build_bundle_pdf(
    target_path: Path,
    *,
    study_id: str,
    title: str,
    subtitle: str,
    entries: list[dict[str, Any]],
    excluded: list[dict[str, Any]] = (),
    metadata: dict[str, str] | None = None,
    footer_note: str = "Independent QC and release review pending.",
) -> dict[str, Any]:
    """Assemble a merged PDF with a front-page clickable TOC and nested PDF bookmarks."""
    timestamp = datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S")
    excluded_list = list(excluded or ())
    resolved_entries = [
        {**item, "pages": len(PdfReader(str(item["pdf_path"])).pages)}
        for item in entries
    ]

    # Pass 1: measure TOC page count so every entry gets its exact 1-based page number.
    draft_toc_bytes, _ = _render_toc_pdf(
        study_id=study_id,
        title=title,
        subtitle=subtitle,
        entries=resolved_entries,
        start_pages=None,
        excluded=excluded_list,
        footer_note=footer_note,
        timestamp=timestamp,
    )
    toc_pages = len(PdfReader(BytesIO(draft_toc_bytes)).pages)

    # Compute exact 1-based start pages in the merged PDF.
    entry_start_pages: list[int] = []
    running_page = toc_pages + 1
    for item in resolved_entries:
        entry_start_pages.append(running_page)
        running_page += int(item["pages"])

    # Pass 2: render final TOC with exact start pages and capture clickable row coordinates.
    final_toc_bytes, toc_links = _render_toc_pdf(
        study_id=study_id,
        title=title,
        subtitle=subtitle,
        entries=resolved_entries,
        start_pages=entry_start_pages,
        excluded=excluded_list,
        footer_note=footer_note,
        timestamp=timestamp,
    )
    final_toc_reader = PdfReader(BytesIO(final_toc_bytes))
    actual_toc_pages = len(final_toc_reader.pages)
    if actual_toc_pages != toc_pages:
        # Rare edge case if replacing "999" changed page count: recompute once.
        toc_pages = actual_toc_pages
        entry_start_pages = []
        running_page = toc_pages + 1
        for item in resolved_entries:
            entry_start_pages.append(running_page)
            running_page += int(item["pages"])
        final_toc_bytes, toc_links = _render_toc_pdf(
            study_id=study_id,
            title=title,
            subtitle=subtitle,
            entries=resolved_entries,
            start_pages=entry_start_pages,
            excluded=excluded_list,
            footer_note=footer_note,
            timestamp=timestamp,
        )
        final_toc_reader = PdfReader(BytesIO(final_toc_bytes))
        toc_pages = len(final_toc_reader.pages)

    writer = PdfWriter()
    try:
        writer.append(final_toc_reader, outline_item="Table of Contents")
        target_page_indices: list[int] = []
        for item in resolved_entries:
            target_page_indices.append(len(writer.pages))
            writer.append(str(item["pdf_path"]), outline_item=item["bookmark_label"])

        for page_idx, x1, y1, x2, y2, entry_idx in toc_links:
            if 0 <= page_idx < toc_pages and 0 <= entry_idx < len(target_page_indices):
                writer.add_annotation(
                    page_number=page_idx,
                    annotation=Link(
                        rect=(x1, y1, x2, y2),
                        target_page_index=target_page_indices[entry_idx],
                        fit=Fit.fit(),
                    ),
                )

        writer.page_mode = "/UseOutlines"
        if metadata:
            writer.add_metadata(metadata)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with target_path.open("wb") as handle:
            writer.write(handle)
        total_pages = len(writer.pages)
    finally:
        writer.close()

    return {
        "toc_pages": toc_pages,
        "total_pages": total_pages,
        "entry_start_pages": entry_start_pages,
    }
