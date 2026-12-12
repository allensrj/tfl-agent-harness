"""Redraw one parsed DOCX shell as a three-line table PNG.

Adapted from the tflcodegen workbench's functions/shell_to_pic.py.
The image is a rendering of parsed table content, not a Word page capture.
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageDraw, ImageFont

from .shell_parser import ShellTable, clean_inline


FONT_REGULAR = (
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/Library/Fonts/Arial.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
)
FONT_BOLD = (
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
)
FONT_ITALIC = (
    "/System/Library/Fonts/Supplemental/Arial Italic.ttf",
    "/Library/Fonts/Arial Italic.ttf",
    "C:/Windows/Fonts/ariali.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
)

BLACK = (0, 0, 0)
WHITE = (255, 255, 255)


@lru_cache(maxsize=32)
def font(size: int, *, bold: bool = False, italic: bool = False) -> ImageFont.FreeTypeFont:
    candidates = FONT_BOLD if bold else FONT_ITALIC if italic else FONT_REGULAR
    for candidate in candidates:
        path = Path(candidate)
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size=size)
            except OSError:
                continue
    return ImageFont.load_default(size=size)


def text_width(draw: ImageDraw.ImageDraw, text: str, selected_font: ImageFont.ImageFont) -> float:
    if not text:
        return 0.0
    return float(draw.textlength(text, font=selected_font))


def split_long_word(
    draw: ImageDraw.ImageDraw,
    word: str,
    selected_font: ImageFont.ImageFont,
    max_width: float,
    prefix: str,
) -> list[str]:
    """Split a rare overlong token at character boundaries."""
    parts: list[str] = []
    current = prefix
    for char in word:
        candidate = current + char
        if current != prefix and text_width(draw, candidate, selected_font) > max_width:
            parts.append(current)
            current = prefix + char
        else:
            current = candidate
    if current.strip():
        parts.append(current)
    return parts or [prefix]


def wrap_text(
    text: str,
    selected_font: ImageFont.ImageFont,
    max_width: float,
    draw: ImageDraw.ImageDraw,
) -> list[str]:
    """Wrap text while retaining explicit line breaks and leading indentation."""
    if not text:
        return [""]

    wrapped: list[str] = []
    for source_line in text.splitlines():
        if not source_line.strip():
            wrapped.append("")
            continue
        indent_match = re.match(r"^\s*", source_line)
        indent = indent_match.group(0) if indent_match else ""
        words = source_line.strip().split()
        current = indent
        for word in words:
            separator = " " if current.strip() else ""
            candidate = current + separator + word
            if text_width(draw, candidate, selected_font) <= max_width:
                current = candidate
                continue
            if current.strip():
                wrapped.append(current)
                current = indent + word
            else:
                parts = split_long_word(draw, word, selected_font, max_width, indent)
                wrapped.extend(parts[:-1])
                current = parts[-1]
            if text_width(draw, current, selected_font) > max_width:
                parts = split_long_word(draw, current.strip(), selected_font, max_width, indent)
                wrapped.extend(parts[:-1])
                current = parts[-1]
        if current.strip() or not wrapped:
            wrapped.append(current)
    return wrapped or [""]


def wrap_and_measure(
    lines: Iterable[str],
    selected_font: ImageFont.ImageFont,
    max_width: float,
    draw: ImageDraw.ImageDraw,
) -> list[str]:
    output: list[str] = []
    for line in lines:
        output.extend(wrap_text(line, selected_font, max_width, draw))
    return output


def column_widths(record: ShellTable, content_width: int) -> list[int]:
    column_count = record.column_count
    if column_count == 1:
        return [content_width]
    label_columns = min(record.row_label_columns, max(1, column_count - 1))
    data_columns = max(1, column_count - label_columns)

    if label_columns == 1:
        label_fractions = [0.42]
    elif label_columns == 2:
        label_fractions = [0.20, 0.22]
    elif label_columns == 3:
        label_fractions = [0.15, 0.23, 0.14]
    else:
        total = 0.52
        label_fractions = [total / label_columns] * label_columns

    label_total = sum(label_fractions)
    data_fraction = (1.0 - label_total) / data_columns
    fractions = label_fractions + [data_fraction] * data_columns

    widths = [int(content_width * fraction) for fraction in fractions]
    # Give any rounding remainder to the last data column.
    widths[-1] += content_width - sum(widths)
    return widths


def canvas_width(column_count: int) -> int:
    return 1500 + 80 * max(5, column_count)


def title_lines(record: ShellTable, draw: ImageDraw.ImageDraw, width: int) -> list[str]:
    title_font = font(30, bold=True)
    raw_lines = [f"{record.tfl_type} {record.table_number}", record.title_text]
    if record.part:
        raw_lines.append(record.part)
    if record.population:
        raw_lines.append(record.population)
    return wrap_and_measure(raw_lines, title_font, width, draw)


def prepare_rows(
    record: ShellTable,
    widths: list[int],
    draw: ImageDraw.ImageDraw,
) -> list[dict]:
    body_font = font(24)
    header_font = font(24)
    cell_padding_x = 8
    prepared: list[dict] = []

    for row_idx, row in enumerate(record.matrix):
        is_header = row_idx < record.header_rows
        selected_font = header_font if is_header else body_font
        wrapped_cells: list[list[str]] = []
        max_lines = 1
        for col_idx, cell in enumerate(row):
            available = widths[col_idx] - 2 * cell_padding_x
            lines = wrap_text(cell, selected_font, available, draw)
            wrapped_cells.append(lines)
            max_lines = max(max_lines, len(lines))

        if all(not clean_inline(cell) for cell in row):
            height = 18
        else:
            line_height = 31 if is_header else 30
            height = max_lines * line_height + (18 if is_header else 14)
        prepared.append(
            {
                "index": row_idx,
                "is_header": is_header,
                "height": height,
                "lines": wrapped_cells,
                "line_height": 31 if is_header else 30,
            }
        )
    return prepared


def prepare_notes(
    record: ShellTable,
    draw: ImageDraw.ImageDraw,
    content_width: int,
) -> list[dict]:
    note_font = font(21)
    programming_font = font(21, italic=True)
    prepared: list[dict] = []
    for kind, text in record.ordered_note_lines:
        selected_font = programming_font if kind == "programming" else note_font
        lines = wrap_text(text, selected_font, content_width, draw)
        prepared.append({"kind": kind, "font": selected_font, "lines": lines, "height": len(lines) * 27})
    return prepared


def render_record(record: ShellTable, output_path: Path) -> tuple[int, int]:
    column_count = record.column_count
    if not column_count:
        raise ValueError("表壳截图没有可绘制的单元格。")
    width = canvas_width(column_count)
    margin_x = 44
    content_width = width - 2 * margin_x
    widths = column_widths(record, content_width)

    scratch = Image.new("RGB", (width, 100), WHITE)
    draw = ImageDraw.Draw(scratch)

    title = title_lines(record, draw, content_width)
    rows = prepare_rows(record, widths, draw)
    notes = prepare_notes(record, draw, content_width)

    title_height = len(title) * 38
    table_height = sum(row["height"] for row in rows)
    notes_height = sum(note["height"] + 5 for note in notes)
    height = 20 + title_height + 22 + table_height + 20 + notes_height + 24

    if width * height > 24_000_000:
        raise ValueError("表壳太长，无法生成单张截图。")
    image = Image.new("RGB", (width, height), WHITE)
    draw = ImageDraw.Draw(image)

    # Centered, bold title block.
    y = 20
    title_font = font(30, bold=True)
    for line in title:
        line_width = text_width(draw, line, title_font)
        draw.text(((width - line_width) / 2, y), line, font=title_font, fill=BLACK)
        y += 38

    y += 14
    table_top = y
    draw.line((margin_x, table_top, width - margin_x, table_top), fill=BLACK, width=2)
    y = table_top + 1

    x_positions = [margin_x]
    for column_width in widths[:-1]:
        x_positions.append(x_positions[-1] + column_width)

    body_font = font(24)
    header_font = font(24)
    cell_padding_x = 8

    for row in rows:
        row_top = y
        row_bottom = y + row["height"]
        selected_font = header_font if row["is_header"] else body_font
        # Visually merge repeated spanner headers above lower header rows instead of repeating text per column.
        spans: dict[int, int] = {}
        if row["is_header"] and row["index"] < record.header_rows - 1:
            explicit = [
                s for s in (getattr(record, "header_spans", None) or [])
                if int(s.get("row", -1)) == row["index"] and int(s.get("colspan", 1)) > 1
            ]
            if explicit:
                for s in explicit:
                    c = int(s["col"])
                    spans[c] = c + int(s["colspan"])
            else:
                matrix_row = record.matrix[row["index"]]
                col = record.row_label_columns
                while col < len(matrix_row):
                    end = col + 1
                    label = clean_inline(matrix_row[col])
                    while (end < len(matrix_row) and label and clean_inline(matrix_row[end]) == label
                           and all(clean_inline(record.matrix[p][col]) == clean_inline(record.matrix[p][end])
                                   for p in range(row["index"]))):
                        end += 1
                    lower = {
                        tuple(clean_inline(record.matrix[r][j]) for r in range(row["index"] + 1, record.header_rows))
                        for j in range(col, end)
                    }
                    if end - col > 1 and len(lower) > 1:
                        spans[col] = end
                    col = end
        col_idx = 0
        while col_idx < len(row["lines"]):
            span_end = spans.get(col_idx)
            lines = row["lines"][col_idx]
            if not any(line.strip() for line in lines):
                col_idx = span_end if span_end else col_idx + 1
                continue
            x = x_positions[col_idx]
            cell_width = sum(widths[col_idx:span_end]) if span_end else widths[col_idx]
            if span_end:
                lines = wrap_text(record.matrix[row["index"]][col_idx], selected_font, cell_width - 2 * cell_padding_x, draw)
            block_height = len(lines) * row["line_height"]
            text_y = row_top + max(0, (row["height"] - block_height) / 2)
            align_left = col_idx < record.row_label_columns and not span_end
            for line in lines:
                if align_left:
                    text_x = x + cell_padding_x
                else:
                    text_x = x + max(cell_padding_x, (cell_width - text_width(draw, line, selected_font)) / 2)
                draw.text((text_x, text_y), line, font=selected_font, fill=BLACK)
                text_y += row["line_height"]
            if span_end:
                draw.line((x + 6, row_bottom - 2, x + cell_width - 6, row_bottom - 2), fill=BLACK, width=1)
                col_idx = span_end
            else:
                col_idx += 1
        y = row_bottom
        if row["index"] == record.header_rows - 1:
            draw.line((margin_x, y, width - margin_x, y), fill=BLACK, width=1)
            y += 1

    table_bottom = y
    draw.line((margin_x, table_bottom, width - margin_x, table_bottom), fill=BLACK, width=1)
    y += 14

    for note in notes:
        for line in note["lines"]:
            draw.text((margin_x, y), line, font=note["font"], fill=BLACK)
            y += 27
        y += 5

    image.save(output_path, format="PNG", optimize=True)
    return width, height
