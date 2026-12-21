#!/usr/bin/env python3
"""Shared parser for clinical table-shell DOCX files.

The parser treats each ``Table 14.x...`` heading as the start of one output
record, associates the next Word table with it, and classifies following
paragraphs as source, footnotes, or programming notes.
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator, Optional, Sequence, Union

from docx import Document
from docx.document import Document as DocxDocument
from docx.enum.section import WD_ORIENT
from docx.oxml.ns import qn
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph


def output_kind(shell: dict | None) -> str:
    """Prefer the parsed heading. Older snapshots did not persist tfl_type."""
    shell = shell or {}
    kind = str(shell.get("tfl_type") or "").strip().capitalize()
    if kind in {"Table", "Figure", "Listing"}:
        return kind
    raw = re.match(r"\s*(Table|Figure|Listing)\b", shell.get("raw_title") or "", re.I)
    if raw:
        return raw[1].capitalize()
    title = shell.get("title") or {}
    text = title.get("text", "") if isinstance(title, dict) else str(title)
    # Legacy snapshots may have only the participant-level column headings.
    columns = (shell.get("table") or {}).get("columns") or []
    first = columns[0].get("header", "") if columns else ""
    if re.search(r"\blisting\b", text or "", re.I) or re.fullmatch(
            r"\s*(?:(?:participant|subject|patient)\s+(?:id|identifier)|(?:u)?subjid)\s*", first or "", re.I):
        return "Listing"
    return "Table"


TABLE_RE = re.compile(
    r"^\s*(Table|Figure|Listing)\s+(\d+(?:[.\-]\d+)+(?:[A-Za-z](?![A-Za-z]))?(?:\s*\([A-Za-z0-9]+\))?)\s*[:.\-–—]?\s*(.*?)\s*$",
    re.IGNORECASE,
)
SOURCE_RE = re.compile(r"^\s*Source(?:\s+(?:data|datasets?|listing|table))?\s*:\s*(.*)$", re.IGNORECASE)
PROGRAMMING_RE = re.compile(r"^\s*(?:Note\s+to\s+Programming|Programming\s+Notes?|Programmer(?:'s)?\s+Notes?)\s*:\s*(.*)$", re.IGNORECASE)
N_PLACEHOLDER_RE = re.compile(r"(?:\(\s*)?\bN\s*=\s*(?:x+|n+|#+|\{N\})(?:\s*\))?", re.IGNORECASE)
STAT_HEADER_RE = re.compile(r"\bn(?:\s*/\s*N\d*)?\s*\(\s*%\s*\)(?:\s*\[[^\]]+\])?\s*$", re.IGNORECASE)
BODY_PLACEHOLDER_RE = re.compile(r"^[<>≤≥=±+\-\s]*x{2,}(?![A-Za-z0-9_])", re.IGNORECASE)
SHELL_LAYOUT_VERSION = 6
DATASET_RE = re.compile(r"\bAD[A-Z0-9_]*\b")
_NON_DATASET_WORDS = frozenset({
    "ADAM", "ADVERSE", "ADDITIONAL", "ADJUSTED", "ADMINISTRATION", "ADMINISTERED",
    "ADMISSION", "ADMITTED", "ADULT", "ADULTS", "ADEQUATE", "ADHERENCE",
    "ADDITIVE", "ADAPTIVE", "ADDRESS", "ADDED", "ADDING", "ADD",
})

POPULATION_SUFFIXES = tuple(sorted((
    "Modified Intent-to-Treat Population",
    "Modified Intention-to-Treat Population",
    "Intent-to-Treat Population",
    "Intention-to-Treat Population",
    "mITT Population",
    "Full Analysis Set",
    "Per-Protocol Population",
    "Per-Protocol Set",
    "Per Protocol Population",
    "Per Protocol Set",
    "Safety Analysis Set",
    "Safety Population",
    "Efficacy Population",
    "Efficacy Analysis Set",
    "Pharmacokinetic Population",
    "PK Population",
    "All Randomized Subjects",
    "All Randomized Patients",
    "All Treated Subjects",
    "All Treated Patients",
    "All Screened Subjects",
    "Enrolled Population",
    "Randomized Subjects",
    "Modified Intent-to-Treat Set",
    "Modified Intention-to-Treat Set",
    "Intent-to-Treat Set",
    "Intention-to-Treat Set",
    "mITT Set",
    "Safety Set",
    "Efficacy Set",
    "Pharmacokinetic Set",
    "PK Set",
    "All Screened Subjects Set",
    "All Randomized Subjects Set",
    "All Treated Subjects Set",
    "Enrolled Set",
    "Randomized Set",
), key=len, reverse=True))

PART_SUFFIXES = (
    "Double-Blind Part",
    "Double-Blind Period",
    "Open-Label Part",
    "Open-Label Extension",
    "Single-Blind Part",
    "Treatment Part",
    "Treatment Period",
    "Extension Part",
    "Follow-up Period",
)


@dataclass
class ShellTable:
    sequence: int
    table_number: str
    raw_title: str
    title_text: str
    part: Optional[str]
    population: Optional[str]
    matrix: list[list[str]]
    source_raw: str = ""
    source_datasets: list[str] = field(default_factory=list)
    footnotes: list[str] = field(default_factory=list)
    programming_note: str = ""
    header_rows: int = 1
    row_label_columns: int = 1
    # 页面方向来自 shell DOCX 的分节设置（ground truth），与渲染图片的长宽比无关
    page_orientation: str = "landscape"
    tfl_type: str = "Table"
    header_spans: list[dict] = field(default_factory=list)
    row_indents: list[int] = field(default_factory=list)

    @property
    def stem(self) -> str:
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", self.table_number.replace(".", "_")).strip("_")
        return f"{self.sequence:02d}_{safe}"

    @property
    def row_count(self) -> int:
        return len(self.matrix)

    @property
    def column_count(self) -> int:
        return max((len(row) for row in self.matrix), default=0)

    @property
    def column_headers(self) -> list[str]:
        return build_column_headers(self.matrix, self.header_rows)

    @property
    def treatment_groups(self) -> list[str]:
        groups: list[str] = []
        header_parts = column_header_parts(self.matrix, self.header_rows)
        row_groups = column_header_row_groups(self.matrix, self.header_rows)
        for idx in range(self.row_label_columns, len(header_parts)):
            identity, _ = column_identity(header_parts[idx], row_groups=row_groups[idx])
            if identity and identity not in groups:
                groups.append(identity)
        return groups

    @property
    def footnote_text(self) -> str:
        return "\n".join(self.footnotes)

    @property
    def ordered_note_lines(self) -> list[tuple[str, str]]:
        """Notes in the same visual order used by the PNG renderer."""
        lines: list[tuple[str, str]] = []
        if self.source_raw:
            lines.append(("source", f"Source data: {self.source_raw}"))
        lines.extend(("footnote", note) for note in self.footnotes)
        if self.programming_note:
            lines.append(("programming", f"Note to programming: {self.programming_note}"))
        return lines


def clean_inline(value: str) -> str:
    """Normalize whitespace in one line while keeping meaningful punctuation."""
    value = value.replace("\u00a0", " ").replace("\u2009", " ")
    return re.sub(r"\s+", " ", value).strip()


def normalize_cell_text(value: str) -> str:
    """Normalize invisible characters without removing intentional indentation."""
    value = value.replace("\u00a0", " ").replace("\u2009", " ")
    lines = [line.rstrip() for line in value.splitlines()]
    return "\n".join(lines).strip("\n")


def iter_block_items(document: DocxDocument) -> Iterator[Union[Paragraph, Table]]:
    """Yield top-level paragraphs and tables in document order."""
    for child in document.element.body.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, document)
        elif isinstance(child, CT_Tbl):
            yield Table(child, document)


def section_orientation_name(section) -> str:
    """把 DOCX 分节的页面方向映射为 'landscape'/'portrait'。

    orientation 属性异常（None）时按页面宽高比兜底；两者都拿不到时
    退回项目默认 landscape。
    """
    if section.orientation == WD_ORIENT.LANDSCAPE:
        return "landscape"
    if section.orientation == WD_ORIENT.PORTRAIT:
        return "portrait"
    if section.page_width and section.page_height:
        return "landscape" if section.page_width > section.page_height else "portrait"
    return "landscape"


def iter_block_items_with_orientation(
    document: DocxDocument,
) -> Iterator[tuple[Union[Paragraph, Table], str]]:
    """按文档顺序产出 (块, 块所属分节的页面方向)。

    DOCX 把分节属性存放在该节最后一段的 pPr/sectPr 中（末节为 body 末尾的
    独立 sectPr），且 document.sections 的顺序与这些 sectPr 的出现顺序一致；
    顺序扫描即可把每个块归入其所在节。多节文档逐块取方向，单节文档退化为
    全文统一方向。
    """
    sections = list(document.sections)
    orientation_names = [section_orientation_name(section) for section in sections]
    default_orientation = orientation_names[0] if orientation_names else "landscape"
    section_idx = 0

    def current_orientation() -> str:
        if not orientation_names:
            return default_orientation
        return orientation_names[min(section_idx, len(orientation_names) - 1)]

    for child in document.element.body.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, document), current_orientation()
            # 段落级 sectPr 标志当前节到此结束，后续块属于下一节
            p_pr = child.find(qn("w:pPr"))
            if p_pr is not None and p_pr.find(qn("w:sectPr")) is not None:
                section_idx += 1
        elif isinstance(child, CT_Tbl):
            yield Table(child, document), current_orientation()


def _paragraph_xml_text(p_el) -> str:
    """Extract paragraph text preserving explicit line breaks and tabs like python-docx."""
    parts: list[str] = []
    for node in p_el.iter():
        tag = node.tag
        if tag == qn("w:t") or tag == qn("w:delText"):
            if tag == qn("w:t") and node.text:
                parts.append(node.text)
        elif tag in (qn("w:br"), qn("w:cr")):
            parts.append("\n")
        elif tag == qn("w:tab"):
            parts.append("\t")
    return "".join(parts)


def _paragraph_xml_indent_spaces(p_el) -> int:
    """Convert OOXML paragraph indentation (<w:pPr><w:ind>) into leading ASCII spaces.

    Computes effective first-line offset ``max(0, left + firstLine - hanging)`` in twips
    first so hanging indents (e.g. ``left=220, hanging=220``) stay at level 0 while true
    indents (e.g. ``firstLine=220`` → level 1, ``firstLine=440`` → level 2) become 2 spaces
    per logical level. Falls back to ``*Chars`` attributes when twips are absent.
    """
    p_pr = p_el.find(qn("w:pPr"))
    if p_pr is None:
        return 0
    jc = p_pr.find(qn("w:jc"))
    if jc is not None and (jc.get(qn("w:val")) or "").lower() in {"center", "right", "end"}:
        return 0
    ind = p_pr.find(qn("w:ind"))
    if ind is None:
        return 0
    has_twips = any(ind.get(qn(k)) is not None for k in ("w:left", "w:start", "w:firstLine", "w:hanging"))
    if has_twips:
        left = int(ind.get(qn("w:left")) or ind.get(qn("w:start")) or 0)
        first = int(ind.get(qn("w:firstLine")) or 0)
        hanging = int(ind.get(qn("w:hanging")) or 0)
        effective = max(0, left + first - hanging)
        if effective < 100:
            return 0
        return max(1, round(effective / 220)) * 2
    left_c = int(ind.get(qn("w:leftChars")) or ind.get(qn("w:startChars")) or 0)
    first_c = int(ind.get(qn("w:firstLineChars")) or 0)
    hanging_c = int(ind.get(qn("w:hangingChars")) or 0)
    effective_c = max(0, left_c + first_c - hanging_c)
    if effective_c < 50:
        return 0
    return max(1, round(effective_c / 100)) * 2


def _tc_text_with_indent(tc_el, *, apply_xml_indent: bool = True) -> str:
    """Extract cell text while turning Word XML paragraph indents into leading spaces."""
    para_texts: list[str] = []
    for p_el in tc_el.findall(qn("w:p")):
        raw = _paragraph_xml_text(p_el)
        xml_spaces = _paragraph_xml_indent_spaces(p_el) if apply_xml_indent else 0
        if xml_spaces > 0 and raw.strip():
            prefixed_lines = [
                (" " * xml_spaces + line) if (line.strip() and not line[0].isspace()) else line
                for line in raw.splitlines()
            ]
            raw = "\n".join(prefixed_lines)
        para_texts.append(raw)
    return normalize_cell_text("\n".join(para_texts))


def _compute_row_indents(matrix: Sequence[Sequence[str]], header_rows: int, row_label_columns: int) -> list[int]:
    """Compute logical stub indentation levels (0, 1, 2, ...) for each row in matrix."""
    stub_idx = max(0, row_label_columns - 1)
    raw_leads: list[int] = []
    for row in matrix:
        cell = str(row[stub_idx]) if stub_idx < len(row) else ""
        first_line = next((line for line in cell.splitlines() if line.strip()), "")
        lead = len(first_line) - len(first_line.lstrip(" ")) if first_line else 0
        raw_leads.append(lead)
    body_positive = [lead for idx, lead in enumerate(raw_leads) if idx >= header_rows and lead > 0]
    all_positive = body_positive or [lead for lead in raw_leads if lead > 0]
    if not all_positive:
        return [0] * len(matrix)
    step = max(2, min(4, min(all_positive)))
    return [0 if lead <= 0 else max(1, round(lead / step)) for lead in raw_leads]


def parse_table_grid(table: Table, *, indent_cols: int = 2) -> tuple[list[list[str]], list[dict], set[int]]:
    """Parse Word table XML preserving paragraph indentation, gridSpan, and vMerge structure.

    Returns ``(matrix, all_cell_spans, vmerge_continue_rows)`` where:
    - ``matrix`` repeats horizontal ``gridSpan`` text across columns (for downstream column
      header/identity resolution) while leaving ``vMerge="continue"`` rows blank so vertically
      merged headings are not duplicated.
    - ``all_cell_spans`` records origin cells ``{row, col, colspan, rowspan, text}`` covering
      the grid without overlap.
    - ``vmerge_continue_rows`` tracks row indices that contain vertical-merge continuations.
    """
    matrix: list[list[str]] = []
    spans: list[dict] = []
    vmerge_continue_rows: set[int] = set()
    active_vmerge: dict[int, dict] = {}

    for row_idx, tr in enumerate(table._tbl.tr_lst):
        tr_pr = tr.find(qn("w:trPr"))
        grid_before = 0
        grid_after = 0
        if tr_pr is not None:
            gb = tr_pr.find(qn("w:gridBefore"))
            if gb is not None:
                grid_before = int(gb.get(qn("w:val")) or 0)
            ga = tr_pr.find(qn("w:gridAfter"))
            if ga is not None:
                grid_after = int(ga.get(qn("w:val")) or 0)

        row_cells: list[str] = [""] * grid_before
        for c in range(grid_before):
            active_vmerge.pop(c, None)
            spans.append({"row": row_idx, "col": c, "colspan": 1, "rowspan": 1, "text": ""})

        col_idx = grid_before
        for tc in tr.tc_lst:
            tc_pr = tc.find(qn("w:tcPr"))
            colspan = 1
            vmerge: Optional[str] = None
            if tc_pr is not None:
                gs_el = tc_pr.find(qn("w:gridSpan"))
                if gs_el is not None:
                    colspan = max(1, int(gs_el.get(qn("w:val")) or 1))
                vm_el = tc_pr.find(qn("w:vMerge"))
                if vm_el is not None:
                    vmerge = vm_el.get(qn("w:val")) or "continue"

            if vmerge == "continue":
                vmerge_continue_rows.add(row_idx)
                origin = active_vmerge.get(col_idx)
                if origin is not None and origin["col"] == col_idx:
                    origin["rowspan"] = max(origin["rowspan"], row_idx - origin["row"] + 1)
                row_cells.extend([""] * colspan)
            else:
                text = _tc_text_with_indent(tc, apply_xml_indent=(col_idx < indent_cols))
                entry = {"row": row_idx, "col": col_idx, "colspan": colspan, "rowspan": 1, "text": text}
                spans.append(entry)
                row_cells.extend([text] * colspan)
                for c in range(col_idx, col_idx + colspan):
                    if vmerge == "restart":
                        active_vmerge[c] = entry
                    else:
                        active_vmerge.pop(c, None)
            col_idx += colspan

        for c in range(col_idx, col_idx + grid_after):
            active_vmerge.pop(c, None)
            spans.append({"row": row_idx, "col": c, "colspan": 1, "rowspan": 1, "text": ""})
        row_cells.extend([""] * grid_after)
        matrix.append(row_cells)

    width = max(len(table.columns), max(map(len, matrix), default=0))
    for row_idx, row in enumerate(matrix):
        if len(row) < width:
            for c in range(len(row), width):
                spans.append({"row": row_idx, "col": c, "colspan": 1, "rowspan": 1, "text": ""})
            row.extend([""] * (width - len(row)))
    return matrix, spans, vmerge_continue_rows


def _clip_header_spans(all_spans: Sequence[dict], header_rows: int) -> list[dict]:
    """Return origin span entries within ``[0, header_rows)``, clipping rowspan to header depth."""
    header_spans: list[dict] = []
    for entry in all_spans:
        r = int(entry["row"])
        if r >= header_rows:
            continue
        rs = min(int(entry["rowspan"]), header_rows - r)
        header_spans.append({
            "row": r,
            "col": int(entry["col"]),
            "colspan": int(entry["colspan"]),
            "rowspan": max(1, rs),
            "text": str(entry["text"]),
        })
    header_spans.sort(key=lambda item: (item["row"], item["col"]))
    return header_spans


def table_to_matrix(table: Table) -> list[list[str]]:
    matrix, _, _ = parse_table_grid(table)
    return matrix


def marked_header_rows(table: Table) -> int:
    """Count the contiguous Word rows marked as repeating table headers."""
    count = 0
    for row in table.rows:
        properties = row._tr.find(qn("w:trPr"))
        marker = properties.find(qn("w:tblHeader")) if properties is not None else None
        if marker is None or marker.get(qn("w:val"), "true").lower() in {"false", "0", "off"}:
            break
        count += 1
    return count


def is_body_value(value: str) -> bool:
    return bool(BODY_PLACEHOLDER_RE.match(clean_inline(value)))


def infer_header_rows(
    matrix: Sequence[Sequence[str]],
    marked: int = 0,
    *,
    vmerge_rows: Sequence[int] | set[int] = (),
) -> int:
    """Use Word's header markers plus explicit statistic/denominator headings.

    A denominator or format row can follow one or more group/visit spanners.
    Only the prefix before the first data-placeholder row can be inferred as a header.
    """
    if not matrix:
        return 0
    vmerge_set = set(vmerge_rows)
    depth = max(1, marked)
    for idx in range(depth, len(matrix)):
        metrics = [clean_inline(cell) for cell in matrix[idx][1:]]
        if any(is_body_value(cell) for cell in metrics):
            break
        if not any(metrics) and depth > 1 and idx not in vmerge_set:
            break
        if any(N_PLACEHOLDER_RE.search(cell) or STAT_HEADER_RE.fullmatch(cell) for cell in metrics):
            depth = idx + 1
    return depth


def column_header_parts(matrix: Sequence[Sequence[str]], header_rows: int) -> list[list[str]]:
    if not matrix:
        return []
    column_count = max(len(row) for row in matrix)
    headers = []
    for col_idx in range(column_count):
        parts: list[str] = []
        for row_idx in range(min(header_rows, len(matrix))):
            value = matrix[row_idx][col_idx] if col_idx < len(matrix[row_idx]) else ""
            for line in value.splitlines():
                cleaned = clean_inline(line)
                if cleaned and (not parts or parts[-1] != cleaned):
                    parts.append(cleaned)
        headers.append(parts)
    return headers


_HEADER_CONTINUATION_END_RE = re.compile(r"[+/&,\-–—]\s*$")
_HEADER_CONTINUATION_START_RE = re.compile(r"^\s*[+/&,\-–—]")


def column_header_row_groups(matrix: Sequence[Sequence[str]], header_rows: int) -> list[list[list[str]]]:
    """Return per-column header lines grouped by source header row."""
    if not matrix:
        return []
    column_count = max(len(row) for row in matrix)
    all_groups: list[list[list[str]]] = []
    for col_idx in range(column_count):
        groups: list[list[str]] = []
        for row_idx in range(min(header_rows, len(matrix))):
            value = matrix[row_idx][col_idx] if col_idx < len(matrix[row_idx]) else ""
            lines = [cleaned for line in value.splitlines() if (cleaned := clean_inline(line))]
            groups.append(lines)
        all_groups.append(groups)
    return all_groups


def build_column_headers(matrix: Sequence[Sequence[str]], header_rows: int) -> list[str]:
    return [" ".join(parts) for parts in column_header_parts(matrix, header_rows)]


def _join_continuation_groups(group_chunks: list[list[str]], start_idx: int) -> list[str]:
    """Walk backwards from start_idx joining only explicit continuation lines."""
    collected = list(group_chunks[start_idx])
    scan = start_idx - 1
    while scan >= 0:
        prev = group_chunks[scan]
        if not prev:
            scan -= 1
            continue
        if _HEADER_CONTINUATION_END_RE.search(prev[-1]) or _HEADER_CONTINUATION_START_RE.search(collected[0]):
            collected = [*prev, *collected]
            scan -= 1
        else:
            break
    return collected


def column_identity(
    parts: Sequence[str],
    *,
    row_groups: Sequence[Sequence[str]] | None = None,
) -> tuple[str, str]:
    """Report the nearest group before N (joining same-cell lines/continuations) and categories below N."""
    if row_groups is not None:
        cleaned_groups = [
            [cleaned for line in row_lines if (cleaned := clean_inline(line))]
            for row_lines in row_groups
        ]
        flat: list[str] = []
        for r_idx, lines in enumerate(cleaned_groups):
            for l_idx, line in enumerate(lines):
                marker = N_PLACEHOLDER_RE.search(line)
                if marker:
                    same_cell_prefix = list(lines[:l_idx])
                    inline_before = line[:marker.start()].strip()
                    if same_cell_prefix or inline_before:
                        group_lines = [*same_cell_prefix, *([inline_before] if inline_before else [])]
                        # If the first line in this cell continues an earlier row, walk back.
                        if r_idx > 0 and group_lines:
                            scan = r_idx - 1
                            while scan >= 0:
                                prev = cleaned_groups[scan]
                                if not prev:
                                    scan -= 1
                                    continue
                                if (
                                    _HEADER_CONTINUATION_END_RE.search(prev[-1])
                                    or _HEADER_CONTINUATION_START_RE.search(group_lines[0])
                                ):
                                    group_lines = [*prev, *group_lines]
                                    scan -= 1
                                else:
                                    break
                        group = " ".join(group_lines).strip()
                    else:
                        prev_idx = next((p for p in range(r_idx - 1, -1, -1) if cleaned_groups[p]), None)
                        group = " ".join(_join_continuation_groups(cleaned_groups, prev_idx)).strip() if prev_idx is not None else ""
                    suffix = STAT_HEADER_RE.sub("", line[marker.end():]).strip()
                    tail: list[str] = list(lines[l_idx + 1:])
                    for nr_idx in range(r_idx + 1, len(cleaned_groups)):
                        tail.extend(cleaned_groups[nr_idx])
                    categories: list[str] = []
                    for item in [suffix, *tail]:
                        if item and item != group and not STAT_HEADER_RE.fullmatch(item):
                            if not categories or categories[-1] != item:
                                categories.append(item)
                    return group, " ".join([group, *categories]).strip()
                flat.append(line)
        return "", " ".join(flat)

    for idx, part in enumerate(parts):
        marker = N_PLACEHOLDER_RE.search(part)
        if marker:
            prefix = part[:marker.start()].strip()
            if prefix:
                group_parts = [prefix]
                scan = idx - 1
                while scan >= 0 and (
                    _HEADER_CONTINUATION_END_RE.search(parts[scan])
                    or _HEADER_CONTINUATION_START_RE.search(group_parts[0])
                ):
                    group_parts.insert(0, parts[scan])
                    scan -= 1
                group = " ".join(group_parts).strip()
            elif idx:
                group_parts = [parts[idx - 1]]
                scan = idx - 2
                while scan >= 0 and (
                    _HEADER_CONTINUATION_END_RE.search(parts[scan])
                    or _HEADER_CONTINUATION_START_RE.search(group_parts[0])
                ):
                    group_parts.insert(0, parts[scan])
                    scan -= 1
                group = " ".join(group_parts).strip()
            else:
                group = ""
            suffix = STAT_HEADER_RE.sub("", part[marker.end():]).strip()
            categories = [p for p in [suffix, *parts[idx + 1:]]
                          if p and p != group and not STAT_HEADER_RE.fullmatch(p)]
            return group, " ".join([group, *categories]).strip()
    return "", " ".join(parts)


def infer_row_label_columns(matrix: Sequence[Sequence[str]], header_rows: int) -> int:
    """Return the number of leading row-label columns."""
    width = max(map(len, matrix), default=0)
    if width < 2:
        return width
    header_columns = column_header_parts(matrix, header_rows)
    denominator = next((i for i, parts in enumerate(header_columns[1:], 1)
                        if any(N_PLACEHOLDER_RE.search(value) for value in parts)), None)
    if denominator is not None:
        return denominator
    statistic = next((i for i, parts in enumerate(header_columns[1:], 1)
                      if any(STAT_HEADER_RE.search(value) for value in parts)), None)
    if statistic is not None:
        return statistic
    return min((i for row in matrix[header_rows:] for i, value in enumerate(row[1:], 1)
                if is_body_value(value)), default=1)


def parse_title(raw_title: str, table_number: str, tfl_type: str = "Table") -> tuple[str, Optional[str], Optional[str]]:
    population: Optional[str] = None
    part: Optional[str] = None
    lines = [clean_inline(line) for line in raw_title.splitlines() if line.strip()]
    # Category subtitles may follow a population line, as in the AESI shell.
    index = len(lines)
    while index and re.match(r"Category\s*:", lines[index - 1], re.I):
        index -= 1
    while index and (population is None or part is None):
        line = lines[index - 1]
        match = None
        for field, suffixes in ((population, POPULATION_SUFFIXES), (part, PART_SUFFIXES)):
            if field is not None:
                continue
            suffix_pattern = "|".join(map(re.escape, suffixes))
            match = re.search(rf"(?:\(\s*)?\b({suffix_pattern})(?:\s*\))?$", line, re.I)
            if match:
                if suffixes is POPULATION_SUFFIXES:
                    population = match[1]
                else:
                    part = match[1]
                break
        if match is None:
            break
        lines[index - 1] = line[:match.start()].strip(" -–—|:")
        if not lines[index - 1]:
            index -= 1
    return clean_inline(" ".join(lines)) or f"{tfl_type} {table_number}", part, population


def extract_dataset_names(source_raw: str, known_datasets: Iterable[str] | None = None) -> list[str]:
    upper = source_raw.upper()
    known = {name.upper() for name in known_datasets or () if name}
    hits = [(m.start(), m.group()) for m in DATASET_RE.finditer(upper)
            if m.group() not in _NON_DATASET_WORDS]
    for name in known:
        match = re.search(rf"\b{re.escape(name)}\b", upper)
        if match:
            hits.append((match.start(), name))
    return list(dict.fromkeys(name for _, name in sorted(hits)))


def parse_shell_docx(
    input_path: Union[str, Path],
    *,
    known_datasets: Iterable[str] | None = None,
) -> list[ShellTable]:
    input_path = Path(input_path).expanduser().resolve()
    if not input_path.exists():
        raise FileNotFoundError(f"Input DOCX not found: {input_path}")

    document = Document(input_path)
    records: list[ShellTable] = []
    pending_title: Optional[tuple[str, str, list[str]]] = None  # (tfl_type, table_number, title_parts)
    current: Optional[ShellTable] = None

    def close_current() -> None:
        nonlocal current
        if current is None:
            return
        current.source_datasets = extract_dataset_names(current.source_raw, known_datasets=known_datasets)
        records.append(current)
        current = None

    for block, block_orientation in iter_block_items_with_orientation(document):
        if isinstance(block, Paragraph):
            text = normalize_cell_text(block.text)
            inline = clean_inline(text)
            title_lines = text.splitlines()
            match = TABLE_RE.match(clean_inline(title_lines[0])) if title_lines else None
            if match:
                close_current()
                tfl_type = match.group(1).capitalize()
                table_number = clean_inline(match.group(2))
                first_part = clean_inline(match.group(3))
                parts = [first_part, *title_lines[1:]]
                pending_title = (tfl_type, table_number, parts)
                continue

            # If a TFL heading was seen and the table has not started yet, accumulate
            # multi-paragraph title/subtitle/population lines before the Word table.
            if pending_title is not None:
                style_name = block.style.name if block.style is not None else ""
                if inline:
                    # A top-level section heading (Heading 1) cancels an orphan pending title.
                    if style_name.lower() == "heading 1":
                        pending_title = None
                    else:
                        pending_title[2].extend(title_lines)
                continue

            # Any non-table heading closes the current record but is not itself captured as a note.
            style_name = block.style.name if block.style is not None else ""
            if inline and style_name.lower().startswith("heading"):
                close_current()
                continue

            if current is None or not inline:
                continue

            source_match = SOURCE_RE.match(inline)
            programming_match = PROGRAMMING_RE.match(inline)
            if source_match:
                current.source_raw = clean_inline(source_match.group(1))
            elif programming_match:
                current.programming_note = clean_inline(programming_match.group(1))
            else:
                current.footnotes.append(inline)
            continue

        # A Word table starts a record only after a Table/Figure/Listing heading.
        if pending_title is None:
            continue
        close_current()
        tfl_type, table_number, title_parts = pending_title
        title_remainder = "\n".join(title_parts)
        title_text, part, population = parse_title(title_remainder, table_number, tfl_type=tfl_type)
        matrix, all_spans, vmerge_rows = parse_table_grid(block)
        header_depth = infer_header_rows(matrix, marked_header_rows(block), vmerge_rows=vmerge_rows)
        row_label_cols = infer_row_label_columns(matrix, header_depth)
        if row_label_cols > 2:
            matrix, all_spans, vmerge_rows = parse_table_grid(block, indent_cols=row_label_cols)
        current = ShellTable(
            sequence=len(records) + 1,
            table_number=table_number,
            raw_title=clean_inline(f"{tfl_type} {table_number} {title_remainder}"),
            title_text=title_text,
            part=part,
            population=population,
            matrix=matrix,
            header_rows=header_depth,
            row_label_columns=row_label_cols,
            page_orientation=block_orientation,
            tfl_type=tfl_type,
            header_spans=_clip_header_spans(all_spans, header_depth),
            row_indents=_compute_row_indents(matrix, header_depth, row_label_cols),
        )
        pending_title = None

    close_current()
    if not records:
        raise ValueError(f"No Table/Figure/Listing records found in {input_path}")
    return records


def record_to_dict(record: ShellTable, max_examples: int = 12) -> dict:
    header_parts = column_header_parts(record.matrix, record.header_rows)
    header_row_groups = column_header_row_groups(record.matrix, record.header_rows)
    headers = [" ".join(parts) for parts in header_parts]
    row_indents = (
        record.row_indents
        if len(record.row_indents) == len(record.matrix)
        else _compute_row_indents(record.matrix, record.header_rows, record.row_label_columns)
    )
    rows: list[dict] = []
    value_examples: list[dict] = []

    for row_idx, row in enumerate(record.matrix):
        is_header = row_idx < record.header_rows
        row_labels = row[: record.row_label_columns]
        values = row[record.row_label_columns :]
        rows.append(
            {
                "index": row_idx,
                "is_header": is_header,
                "indent_level": row_indents[row_idx],
                "cells": row,
                "row_labels": row_labels,
                "values": values,
            }
        )
        if is_header:
            continue
        row_label = clean_inline(" / ".join(cell for cell in row_labels if clean_inline(cell)))
        for col_idx, value in enumerate(row):
            cleaned_value = clean_inline(value)
            if not cleaned_value or col_idx < record.row_label_columns:
                continue
            if len(value_examples) >= max_examples:
                continue
            value_examples.append(
                {
                    "row_index": row_idx,
                    "column_index": col_idx,
                    "row": row_label or f"Row {row_idx + 1}",
                    "column": headers[col_idx] if col_idx < len(headers) else f"Column {col_idx + 1}",
                    "value": cleaned_value,
                }
            )

    return {
        "table_number": record.table_number,
        "tfl_type": record.tfl_type,
        "sequence": record.sequence,
        "file_name": f"{record.stem}.json",
        "raw_title": record.raw_title,
        "page_orientation": record.page_orientation,
        "title": {
            "number": record.table_number,
            "text": record.title_text,
            "part": record.part,
            "population": record.population,
        },
        "analysis_population": record.population,
        "treatment_groups": record.treatment_groups,
        "source": {
            "raw": record.source_raw,
            "datasets": record.source_datasets,
        },
        "programming_note": record.programming_note,
        "footnotes": record.footnotes,
        "footnote_text": record.footnote_text,
        "table": {
            "row_count": record.row_count,
            "column_count": record.column_count,
            "header_rows": record.header_rows,
            "row_label_columns": record.row_label_columns,
            **({"header_spans": record.header_spans} if record.header_spans else {}),
            "columns": [
                {
                    "index": idx,
                    "header": header,
                    **({"validation_label": column_identity(header_parts[idx], row_groups=header_row_groups[idx])[1]} if N_PLACEHOLDER_RE.search(header) else {}),
                    "is_row_label": idx < record.row_label_columns,
                    "is_treatment_group": bool(N_PLACEHOLDER_RE.search(header)),
                }
                for idx, header in enumerate(headers)
            ],
            "matrix": record.matrix,
            "rows": rows,
            "value_examples": value_examples,
        },
    }


def write_json_records(records: Iterable[ShellTable], output_dir: Union[str, Path]) -> list[Path]:
    output_dir = Path(output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for record in records:
        path = output_dir / f"{record.stem}.json"
        payload = record_to_dict(record)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        paths.append(path)
    return paths


def write_tracker_csv(records: Iterable[ShellTable], output_dir: Union[str, Path]) -> Path:
    output_dir = Path(output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / "shell_tracker.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "Table Number",
                "Table Title",
                "Analysis Population",
                "Footer Note",
                "Programming Note",
                "Source",
            ],
        )
        writer.writeheader()
        for record in records:
            writer.writerow(
                {
                    "Table Number": record.table_number,
                    "Table Title": record.title_text,
                    "Analysis Population": record.population or "",
                    "Footer Note": record.footnote_text,
                    "Programming Note": record.programming_note,
                    "Source": ", ".join(record.source_datasets) if record.source_datasets else record.source_raw,
                }
            )
    return path


def resolve_input_path(value: str) -> Path:
    return Path(value).expanduser().resolve()
