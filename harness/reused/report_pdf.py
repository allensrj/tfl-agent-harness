"""Shared TFL PDF presentation, following the project's R/reporter conventions.

This module lays out already calculated display cells. It never calculates
statistics or changes the source XPT. Resolved layout is saved for reproduction.
"""
from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime
from functools import lru_cache
from itertools import chain
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import BaseDocTemplate, Frame, LongTable, PageBreak, PageTemplate, Paragraph, Spacer

from ..specs import PDF_ORIENTATION
from .row_labels import label_text
from .shell_parser import output_kind

TEMPLATE_VERSION = "r-reporter-v2"
FONT_SIZE = 10
LEADING = 11.4


class _TFLTable(LongTable):
    def split(self, availWidth, availHeight):
        parts = super().split(availWidth, availHeight)
        if len(parts) != 2 or not getattr(self, "_contexts", None):
            return parts
        page, tail = parts
        consumed = page._nrows - self.repeatRows
        tail._contexts = self._contexts[consumed:]
        if tail._contexts and (context := tail._contexts[0]):
            return [page, PageBreak(), context, tail]
        return parts

    def draw(self):
        super().draw()
        # Every continuation is another instance of this class. A splitlast
        # style can be lost on the second split, leaving middle pages open.
        self.canv.saveState()
        self.canv.setStrokeColor(colors.black)
        self.canv.setLineWidth(.5)
        self.canv.line(0, 0, self._width, 0)
        self.canv.restoreState()


@lru_cache(maxsize=8)
def _fonts(configured: str | None):
    candidates = [Path(configured)] if configured else [
        Path("/System/Library/Fonts/Supplemental/Times New Roman.ttf"),
        Path("/Library/Fonts/Times New Roman.ttf"),
        Path("C:/Windows/Fonts/times.ttf"),
        Path("/usr/share/fonts/truetype/liberation2/LiberationSerif-Regular.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf"),
    ]
    primary_path = next((path for path in candidates if path.is_file()), None)
    if primary_path is None:
        raise ValueError("缺少 Times 字体：Linux 请安装 fonts-liberation2，或用 TFL_REPORT_FONT 指定 TrueType 字体")
    def register(path):
        name = "TFL-" + hashlib.sha256(str(path).encode()).hexdigest()[:12]
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(path)))
        return name
    primary = register(primary_path)
    fallback_path = next((path for path in [
        Path("/Library/Fonts/Arial Unicode.ttf"),
        Path("C:/Windows/Fonts/arialuni.ttf"),
        Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ] if path.is_file()), primary_path)
    fallback = register(fallback_path)
    return primary, fallback, primary_path.name


def _title_context(shell):
    shell = shell or {}
    title = shell.get("title") or {}
    title = title if isinstance(title, dict) else {"text": str(title)}
    number = str(shell.get("table_number") or title.get("number") or "").strip()
    population = str(shell.get("analysis_population") or title.get("population") or "").strip()
    return title, number, population


def report_title_text(text: str, shell: dict | None) -> str:
    _, number, population = _title_context(shell)
    text = text.strip()
    if number:
        text = re.sub(r"^\s*(?:(?:Table|Listing|Figure)\s*)?" + re.escape(number) + r"(?=\s|[:.\-]|$)\s*[:.\-]?\s*", "", text, flags=re.I)
    if population:
        text = re.sub(r"\(\s*" + re.escape(population) + r"\s*\)", "", text, flags=re.I)
        text = re.sub(
            r"\s*[-|:]?\s*\b" + re.escape(population) + r"(?=\s*(?:$|\n|\bCategory\s*:))",
            " ", text, flags=re.I,
        )
    return re.sub(r"\s+", " ", text).strip(" -|:")


def title_lines(spec, shell: dict | None) -> list[str]:
    """Split the model's title while preserving parameter/method identification."""
    title, number, population = _title_context(shell)
    text = report_title_text(spec.title, shell) or str(title.get("text") or spec.title)
    method = {"OC": "Observed Case", "LOCF": "LOCF"}.get(spec.analysis_method, spec.analysis_method)
    if method and not re.search(rf"\b(?:{re.escape(method)}|{re.escape(spec.analysis_method or '')})\b", text, re.I):
        text += f" - {method}"
    if spec.parameter and spec.parameter.casefold() not in text.casefold():
        text += f" - {spec.parameter}"
    return [value for value in [f"{output_kind(shell)} {number}" if number else "", text, population] if value]


def header_rows(headers: list[str], spec, shell: dict | None, stub_count: int) -> list[list[str]]:
    table = (shell or {}).get("table") or {}
    matrix = [row.get("cells", []) for row in table.get("rows", []) if row.get("is_header")]
    if not matrix:
        matrix = (table.get("matrix") or [])[:int(table.get("header_rows") or 0)]
    if not matrix or any(len(row) != len(headers) for row in matrix):
        matrix = [list(headers)]
    else:
        matrix = [[str(cell) for cell in row] for row in matrix]
        # Reuse the exact count read from the output XPT, not a guessed value.
        for col, header in enumerate(headers):
            n = re.search(r"\bN\s*=\s*(\d+)", header, re.I)
            if n:
                for row in matrix:
                    row[col] = re.sub(r"\bN\s*=\s*(?:x+|\{N\}|\d+)", "N=" + n[1], row[col], flags=re.I)
    bands = []
    for row in matrix:
        lines = [str(cell).split("\n") for cell in row]
        for line in range(max(map(len, lines))):
            bands.append([
                (cells[line].rstrip() if col_idx < stub_count else cells[line].strip()) if line < len(cells) else ""
                for col_idx, cells in enumerate(lines)
            ])
    # A single flattened model header still gets the R template's name/N/stat bands.
    if len(bands) == 1:
        parts = []
        for col, label in enumerate(bands[0]):
            match = re.fullmatch(r"(.*?)\s*(\(\s*N\s*=\s*\d+\s*\))\s*(.*)", label, re.I)
            parts.append([match[1].strip(), match[2], match[3].strip()] if col >= stub_count and match else [label])
        bands = [[cells[i] if i < len(cells) else "" for cells in parts] for i in range(max(map(len, parts)))]
    return [row for row in bands if any(row)] or [[""] * len(headers)]


def _header_band_spans(bands: list[list[str]], stub_count: int) -> dict[tuple[int, int], int]:
    """Identify horizontal spanning cells ``(row_index, start_col) -> end_col`` across header bands."""
    spans: dict[tuple[int, int], int] = {}
    if not bands:
        return spans
    n_cols = len(bands[0])
    for row_index, row in enumerate(bands[:-1]):
        col = stub_count
        while col < n_cols:
            end = col + 1
            while (
                end < n_cols
                and row[col]
                and row[end] == row[col]
                and all(parent[col] == parent[end] for parent in bands[:row_index])
            ):
                end += 1
            lower = {tuple(r[j] for r in bands[row_index + 1 :]) for j in range(col, end)}
            if end - col > 1 and len(lower) > 1:
                spans[(row_index, col)] = end
            col = end
    return spans


def render_tfl_pdf(data: dict, spec, headers: list[str], pdf: Path, *, shell: dict | None = None, layout: dict | None = None, study_id: str = "") -> dict:
    primary, fallback, font_file = _fonts(os.getenv("TFL_REPORT_FONT"))
    primary_chars = pdfmetrics.getFont(primary).face.charToGlyph
    fallback_chars = pdfmetrics.getFont(fallback).face.charToGlyph
    missing_glyphs = set()
    def font_for(char):
        if not char.isspace() and ord(char) not in primary_chars and ord(char) not in fallback_chars:
            missing_glyphs.add(f"U+{ord(char):04X}")
        return primary if ord(char) in primary_chars else fallback if ord(char) in fallback_chars else primary

    names = [column.name for column in spec.columns]
    count = len(data[names[0]])
    table_info = (shell or {}).get("table") or {}
    stub_count = int(table_info.get("row_label_columns") or (0 if spec.columns[0].header_n else 1))
    stub_count = int(layout["stub_columns"]) if layout else stub_count
    titles = list(layout["titles"]) if layout else title_lines(spec, shell)
    bands = list(layout["headers"]) if layout else header_rows(headers, spec, shell, stub_count)
    orientation = layout["orientation"] if layout else spec.orientation
    if orientation != PDF_ORIENTATION:
        raise ValueError("发布 PDF 的每一页都必须是横版。")
    size = landscape(letter)
    if layout and layout.get("template") != TEMPLATE_VERSION:
        raise ValueError("不支持的 PDF 版式版本")
    if any(len(row) != len(names) for row in bands):
        raise ValueError("版式表头列数与展示数据不符")

    band_spans = _header_band_spans(bands, stub_count)
    span_len_at: dict[tuple[int, int], int] = {}
    for (r_idx, start_c), end_c in band_spans.items():
        for c in range(start_c, end_c):
            span_len_at[(r_idx, c)] = end_c - start_c

    has_header_n = any(c.header_n is not None for c in spec.columns) or any(
        re.search(r"\bN\s*=\s*(?:\d+|x+|\{N\})", str(h or ""), re.I) for h in headers
    )
    is_listing_table = not has_header_n and (output_kind(shell) == "Listing" or len(names) >= 6)
    if layout and "wrap_columns" in layout:
        wrap_cols = {int(c) for c in (layout.get("wrap_columns") or []) if stub_count <= int(c) < len(names)}
    elif is_listing_table:
        wrap_cols = set()
        for col in range(stub_count, len(names)):
            name = names[col]
            if any(
                len(line) >= 18 and len(re.findall(r"[A-Za-z]{3,}", line)) >= 2
                for value in data[name]
                for line in str(value if value is not None else "").split("\n")
            ):
                wrap_cols.add(col)
    else:
        wrap_cols = set()

    def _measure_for_scale(fs: float, pad_x: float, min_num: float):
        def w_at(text):
            return sum(pdfmetrics.stringWidth(char, font_for(char), fs) for char in str(text))
        col_data_w = [
            max((w_at(line) for value in data[name] for line in str(value if value is not None else "").split("\n")), default=0) + pad_x * 2 + 2.0
            for name in names
        ]
        col_hdr_w = []
        col_hdr_tok_w = []
        for col in range(len(names)):
            best = min_num
            best_tok = 0.0
            for r_idx, row in enumerate(bands):
                cell_text = str(row[col] or "")
                if not cell_text:
                    continue
                span_k = span_len_at.get((r_idx, col), 1)
                if span_k > 1:
                    best = max(best, (w_at(cell_text) + pad_x * 2 + 2.0) / span_k)
                else:
                    best = max(best, w_at(cell_text) + pad_x * 2 + 2.0)
                    for tok in cell_text.split():
                        best_tok = max(best_tok, w_at(tok) + pad_x * 2 + 2.0)
            col_hdr_w.append(best)
            col_hdr_tok_w.append(best_tok)

        minimum, preferred = [], []
        scale_ratio = fs / float(FONT_SIZE)
        for col, name in enumerate(names):
            if col < stub_count:
                if is_listing_table and stub_count == 1 and len(names) >= 7:
                    smallest = 60.0 * scale_ratio
                else:
                    smallest = (115.2 if stub_count == 1 else 72.0 if col == 0 else 43.2) * scale_ratio
                longest = col_data_w[col]
                cap = (201.6 if col == 0 else 118.8) * scale_ratio
                tokens = (token for value in chain((row[col] for row in bands), data[name])
                          for token in str(value or "").split())
                token_width = max((w_at(token) + pad_x * 2 + 2.0 for token in tokens), default=0)
                minimum.append(max(smallest, min(cap, token_width)))
                preferred.append(max(minimum[-1], min(cap, longest)))
            elif col in wrap_cols:
                tokens = (token for value in chain((row[col] for row in bands), data[name])
                          for token in str(value or "").split())
                token_width = max((w_at(token) + pad_x * 2 + 2.0 for token in tokens), default=0)
                col_min = max(min_num, min(140.0 * scale_ratio, token_width), min(72.0 * scale_ratio, col_hdr_tok_w[col]))
                minimum.append(col_min)
                preferred.append(max(col_min, min(260.0 * scale_ratio, max(col_data_w[col], col_hdr_w[col]))))
            else:
                col_min = max(min_num, col_data_w[col], min(72.0 * scale_ratio, col_hdr_tok_w[col]))
                minimum.append(col_min)
                preferred.append(max(col_min, min(115.0 * scale_ratio, col_hdr_w[col])))
        m = 72.0
        avail = size[0] - m * 2 - 7.2
        if sum(minimum) > avail:
            m = 36.0
            avail = size[0] - m * 2 - 7.2
        return minimum, preferred, m, avail

    if layout:
        font_size = float(layout.get("font_size", FONT_SIZE))
        leading = float(layout.get("leading", round(font_size * 1.14, 2)))
        pad_x = 4.0 if font_size >= 9.5 else 3.0 if font_size >= 8.5 else 2.5
        margin = float(layout["left_margin"])
        widths = list(layout["column_widths"])
        available = sum(widths)
        if len(widths) != len(names) or any(w <= 0 for w in widths) or margin + available > size[0] - 30:
            raise ValueError("保存的 PDF 列宽超出页面范围")
    else:
        scale_candidates = [
            (float(FONT_SIZE), LEADING, 4.0, 48.0),
            (9.0, 10.4, 3.0, 42.0),
            (8.0, 9.4, 2.5, 36.0),
            (7.5, 8.8, 2.0, 32.0),
        ]
        chosen = None
        for fs, ld, px, min_num in scale_candidates:
            minimum, preferred, m, avail = _measure_for_scale(fs, px, min_num)
            if sum(minimum) <= avail:
                chosen = (fs, ld, px, minimum, preferred, m, avail)
                break
        if chosen is None:
            raise ValueError("Letter 页面在 Times 7.5–10pt 下仍无法容纳全部数值列，请调整报告的列布局")
        font_size, leading, pad_x, minimum, preferred, margin, available = chosen
        if sum(preferred) <= available:
            widths = [value * available / sum(preferred) for value in preferred]
        else:
            fraction = (available - sum(minimum)) / (sum(preferred) - sum(minimum))
            widths = [low + (high - low) * fraction for low, high in zip(minimum, preferred)]

    def width(text):
        return sum(pdfmetrics.stringWidth(char, font_for(char), font_size) for char in str(text))
    def markup(text, nowrap=False):
        groups = []
        for char in text:
            font = font_for(char)
            if groups and groups[-1][0] == font:
                groups[-1][1] += char
            else:
                groups.append([font, char])
        return "".join(f'<font name="{font}">' + escape(value).replace(" ", "&nbsp;" if nowrap else " ") + "</font>" for font, value in groups)
    left = ParagraphStyle("tfl-left", fontName=primary, fontSize=font_size, leading=leading, alignment=TA_LEFT, spaceBefore=0, spaceAfter=0)
    center = ParagraphStyle("tfl-center", parent=left, alignment=TA_CENTER)
    def paragraph(value, *, centered=False, numeric=False):
        lines = str(value if value is not None else "").expandtabs(4).split("\n")
        indent = len(lines[0]) - len(lines[0].lstrip(" ")) if not centered else 0
        style = center if centered else left
        if indent:
            max_indent = widths[0] * 0.45 if widths else 0.0
            style = ParagraphStyle("tfl-indent", parent=left, leftIndent=min(width(" " * indent), max_indent))
        return Paragraph("<br/>".join(markup(line.lstrip(" ") if indent else line, numeric) for line in lines), style)

    titles_p = [paragraph(value, centered=True) for value in titles]
    title_height = sum(p.wrap(available, size[1])[1] for p in titles_p)
    notes = [paragraph(note) for note in spec.footnotes]
    note_heights = [p.wrap(available, size[1])[1] for p in notes]
    note_height = sum(note_heights)
    repeat_notes = note_height <= min(144, size[1] * .28)
    header = str(layout.get("study_id", study_id) if layout else study_id).strip()
    header_paragraph = paragraph(" ".join(header.split())) if header else None
    header_width = max(1, available - width("Page 9999 of 9999") - 16)
    header_height = header_paragraph.wrap(header_width, size[1])[1] if header_paragraph else leading
    title_top = size[1] - 32 - header_height
    top = title_top - title_height - 10
    bottom = 64 + (note_height + 8 if repeat_notes and notes else 0)
    if top - bottom < 70:
        raise ValueError("标题及脚注占用过多页面高度，无法容纳表格")
    timestamp = layout["generated_at"] if layout else datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S")
    resolved = {"template": TEMPLATE_VERSION, "paper": "letter", "orientation": orientation, "font_family": "Times", "font_file": font_file, "font_size": int(font_size) if font_size.is_integer() else font_size, "leading": leading, "titles": titles, "headers": bands, "stub_columns": stub_count, "left_margin": margin, "column_widths": widths, "generated_at": timestamp, "study_id": header, "footnote_placement": "page_bottom" if repeat_notes else "after_table"}
    if wrap_cols:
        resolved["wrap_columns"] = sorted(wrap_cols)

    rows = [[paragraph(text, centered=col >= stub_count and col not in wrap_cols) for col, text in enumerate(row)] for row in bands]
    rows += [[paragraph(data[name][i], centered=col >= stub_count and col not in wrap_cols, numeric=col >= stub_count and col not in wrap_cols) for col, name in enumerate(names)] for i in range(count)]
    header_count = len(bands)
    commands = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), pad_x), ("RIGHTPADDING", (0, 0), (-1, -1), pad_x), ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, header_count-1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, header_count-1), 1.5), ("LINEABOVE", (0, 0), (-1, 0), .5, colors.black), ("LINEBELOW", (0, header_count-1), (-1, header_count-1), .5, colors.black)]
    # Explicit repeated parent headings become spanning headers; equal N labels
    # under different treatment groups remain separate cells, and stacked
    # identical spans (e.g. "Placebo" above "(N=8)") draw LINEBELOW only on the
    # bottom band of that stack.
    for (row_index, col), end in sorted(band_spans.items()):
        commands.append(("SPAN", (col, row_index), (end - 1, row_index)))
        if band_spans.get((row_index + 1, col)) != end:
            commands.append(("LINEBELOW", (col, row_index), (end - 1, row_index), .4, colors.black))
    def has_label(i):
        return any(label_text(data[name][i]).strip() for name in names[:stub_count])
    def has_values(i):
        return any(str(data[name][i] if data[name][i] is not None else "").strip() for name in names[stub_count:])
    def stub(i, col):
        return label_text(data[names[col]][i]).strip()

    def rows_height(group, vertical_padding=0):
        return sum(max(leading, *(cell.wrap(max(1.0, w - pad_x * 2), size[1])[1] for cell, w in zip(row, widths)))
                   + vertical_padding for row in group)

    page_body_height = top - bottom - rows_height(rows[:header_count], vertical_padding=3)
    no_split_until = 0
    for i in range(count - 1):
        if i < no_split_until or not has_label(i):
            continue
        last = i
        if not has_values(i):
            end = i + 1
            while end < count and has_values(end):
                # A populated higher-level stub starts a new group. Repeated
                # parent labels in legacy XPTs are allowed within this block.
                if any(stub(end, col) and stub(end, col) != stub(i, col)
                       for col in range(max(0, stub_count - 1))):
                    break
                end += 1
            last = end - 1 if 1 < end - i <= 10 else i + 1
        elif has_label(i + 1):
            # Keep a short multi-stub group (e.g. one parameter's thresholds)
            # or an indented child with its first parent row.
            depth = next((col for col in range(stub_count) if stub(i, col)), stub_count)
            if depth < stub_count - 1:
                end = i + 1
                while end < count and has_values(end) and not any(stub(end, col) for col in range(depth + 1)):
                    end += 1
                if 1 < end - i <= 10:
                    last = end - 1
            current, following = str(data[names[0]][i] or ""), str(data[names[0]][i+1] or "")
            if last == i and current == current.lstrip() and following != following.lstrip():
                last = i + 1
        if last > i:
            # A block larger than a full page must still be allowed to split.
            block = rows[header_count+i:header_count+last+1]
            if rows_height(block) <= page_body_height:
                commands.append(("NOSPLIT", (0, header_count+i), (-1, header_count+last)))
                no_split_until = last
    report = _TFLTable(rows, colWidths=widths, repeatRows=header_count, minRowHeights=[leading] * len(rows), style=commands, hAlign="LEFT")
    # Carry ancestors across actual page breaks without creating synthetic XPT rows.
    # A value row may establish groups to the left of its statistic. Within
    # each column indentation still distinguishes nested headings.
    ancestors = []
    report._contexts = []
    for i in range(count):
        headings = []
        for col, name in enumerate(names[:stub_count]):
            text = label_text(data[name][i]).expandtabs(4)
            if text.strip():
                depth = (col, len(text) - len(text.lstrip()))
                headings.append((depth, " ".join(text.split())))
        if headings:
            while ancestors and ancestors[-1][0] >= headings[0][0]:
                ancestors.pop()
        context = None
        if ancestors:
            context = paragraph(" / ".join(label for _, label in ancestors) + " (Continued)")
            if context.wrap(available, page_body_height)[1] > page_body_height / 3:
                context = None
        report._contexts.append(context)
        ancestors.extend((depth, label) for depth, label in headings
                         if depth[0] < stub_count - 1 or not has_values(i))
    story = [report]
    if notes and not repeat_notes:
        story += [Spacer(1, 6), *notes]
    right = margin + available
    def chrome(canvas, page, total):
        canvas.saveState()
        canvas.setFont(primary, font_size)
        if header_paragraph:
            header_paragraph.drawOn(canvas, margin, title_top)
        canvas.drawRightString(right, size[1]-40, f"Page {page} of {total}")
        cursor = title_top
        for p in titles_p:
            height = p.wrap(available, size[1])[1]
            cursor -= height
            p.drawOn(canvas, margin, cursor)
        if repeat_notes:
            cursor = 64 + note_height
            for p, height in zip(notes, note_heights):
                cursor -= height
                p.drawOn(canvas, margin, cursor)
        canvas.setFont(primary, font_size)
        canvas.drawRightString(right, 44, "Output Generated: " + timestamp)
        canvas.restoreState()
    class NumberedCanvas(Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.saved_pages = []
        def showPage(self):
            self.saved_pages.append(dict(self.__dict__))
            self._startPage()
        def save(self):
            total = len(self.saved_pages)
            for state in self.saved_pages:
                self.__dict__.update(state)
                chrome(self, self._pageNumber, total)
                super().showPage()
            super().save()
    pdf.parent.mkdir(parents=True, exist_ok=True)
    doc = BaseDocTemplate(str(pdf), pagesize=size, leftMargin=margin, rightMargin=size[0]-right, topMargin=size[1]-top, bottomMargin=bottom, title=" | ".join(titles), author="TFL CodeGen")
    frame = Frame(margin, bottom, available, top-bottom, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc.addPageTemplates(PageTemplate(id="tfl", frames=frame))
    doc.build(story, canvasmaker=NumberedCanvas)
    if missing_glyphs:
        resolved["missing_glyphs"] = sorted(missing_glyphs)
    return {**resolved, "pages": doc.page}
