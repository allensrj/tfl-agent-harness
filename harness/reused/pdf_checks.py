"""产出结构化验收：刷新 R 脚本的 PDF 产出，并对照 shell_json 做结构断言。

定位：codegen/check 环节只保证「代码能跑、规则文本一致」，不做产出版面与
shell 的比对。本模块补上这一环：

1. refresh —— 用 Rscript 真实执行 output/r/<stem>.r，保证 output/pdf 里的
   PDF 与最终交付的 R 文件一致（而非某轮修复草稿的残留）。
2. verify —— 用 pypdf（layout 模式）抽取 PDF 正文，对照 shell_json 断言：

   error 级（与 shell 明确冲突）：
   - stub_label_repetition：行标签列（第 1 列）同一标签出现在相邻多行。
     shell 中分组标签（如 Parameter）只在块首行出现一次。
   - column_split：表过宽被横向列分页——某页正文全是纯数值行、缺少行
     标签列（治疗组/Overall 列被挤到续页，与 shell 的单页列布局冲突）。
   - orientation_mismatch：PDF 页面方向与 shell_json.page_orientation 不一致
     （渲染图片长宽比只反映内容长度，方向以 shell DOCX 分节设置为准）。
   - text_outside_page：可提取的文本原点位于可见页面边界之外，通常是分页偏移。
   - repeated_table_heading：同一页出现重复的表号和紧随其后的相同标题。
   - all_zero_table：正文数值单元格全为 0/空——通常是过滤条件杀死全部
     记录（如 haven 把 SAS 字符缺失值读成 ""，is.na() 过滤失效）。

   warning 级（可疑，需人工确认）：
   - format_pattern_mismatch：正文数值单元格不匹配 shell 单元格格式
     （由 shell 里的 'xx'/'xx.x'/'xx, xx'/'xx (xx.x)' 等占位模式自动
     推导正则；例如 shell 写 'xx (xx.x)' 则 '83 (100.0%)' 的 % 号会被判出）。
     占位推导有一定误判面，定为提示级。
   - negative_zero：'-0.0' 负零显示（sprintf 对微小负数的产物）。
   - orphan_heading：页底最后一行是孤立的组标题行（section/参数名），
     标题与数据被分页拆散。
   - shift_sparse_zeros：移位表（shell 含 Low/High 类别）中全 '0' 单元格
     占比过高，提示核对分类变量口径（如 ANRIND vs LBNRIND）。

报告写入 intermediate/output_check/<stem>.output_check.json。
本环节只做判定与报告，不修改生成的 R 代码。

结果状态语义（fail 专指内容断言失败，与基础设施问题严格区分）：
    pass / warn    断言全部通过 / 仅有提示级 issue
    fail           存在 error 级断言（内容与 shell 明确冲突）→ acceptance_failed
    inconclusive   刷新（Rscript 执行）重试后仍失败、或验收自身异常，
                   验收无法判定 → 不算内容失败，环境恢复后复验即可
    skipped        输入缺失（无最终 R 或无 shell_json）
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from datetime import datetime
from itertools import islice
from pathlib import Path
from typing import Any

from .rounding_rules import EVENT_PATTERN, validate_cell_by_rounding_rule




# 正文数值单元格预筛：兼容事件表在 n (%) 后附方括号事件数、(<0.1)/(>99.9) 百分比及 <0.0001 p 值，
# 同时避免将 <25、25-<30、>=30、65-80 等分类行标签误判为数值格。
_VALUE_LIKE = re.compile(
    r"^(?:"
    r"<\s*0\.\d+"
    r"|[\(\[]\s*(?:-?\d+(?:\.\d+)?|NE)\s*(?:,|to)\s*(?:-?\d+(?:\.\d+)?|NE)\s*[\)\]]"
    r"|-?\d+(?:\.\d+)?"
    r"(?:\s*/\s*\d+)?"
    r"(?:\s*(?:,|to|\s+-\s+)\s*(?:-?\d+(?:\.\d+)?|NE))?"
    r"(?:\s*[\(\[]\s*(?:[<>]?\s*-?\d+(?:\.\d+)?%?|NE)(?:\s*(?:,|to)\s*(?:-?\d+(?:\.\d+)?%?|NE))?\s*[\)\]])?"
    r"(?:\s*\[\s*-?\d+\s*\])?"
    r")$",
    re.I,
)
_NEGATIVE_ZERO = re.compile(r"-0\.0+\b")
_ZERO_VALUE = re.compile(r"^-?0+(?:\.0+)?(?:\s*\(\s*(?:-?0+(?:\.0+)?\s*%?|NE)\s*\))?(?:\s*\[\s*0+\s*\])?$")
_ZERO_RATIO = re.compile(r"0+\s*/\s*\d+(?:\s*\(\s*(?:0+(?:\.0+)?|NE)\s*\))?")
_EVENT_COUNT_PATTERN = EVENT_PATTERN
# Absorb padding inside a cell without joining across column gaps.
_EVENT_CELL_LAYOUT = re.compile(r"(-?\d+)(?: ?\([ \t]*(NE|[<>]?-?\d+(?:\.\d+)?%?)[ \t]*\))?"
                                r" ?\[[ \t]*(-?\d+)[ \t]*\]")
_NO_DATA_DISPLAY = re.compile(r"no data(?: available)?", re.I)


def has_nonzero_display_value(values):
    from .statistical_checks import RATIO

    for value in values:
        value = str(value if value is not None else "").strip()
        if ratio := RATIO.fullmatch(value):
            if int(ratio[1]) or (ratio[3] and ratio[3] != "NE" and re.search(r"[1-9]", ratio[3])):
                return True
        elif _VALUE_LIKE.fullmatch(value) and re.search(r"[1-9]", value):
            return True
    return False


def is_no_data_display(data, names):
    rows = list(islice((row for row in zip(*(data[name] for name in names))
                        if any(value is not None and str(value).strip() for value in row)), 3))
    return (
        1 <= len(rows) <= 2
        and any(_NO_DATA_DISPLAY.fullmatch(str(value).strip()) for row in rows for value in row)
        and not has_nonzero_display_value(value for row in rows for value in row)
    )

_MAX_EXAMPLES = 5


# ---------------------------------------------------------------------------
# shell 期望推导
# ---------------------------------------------------------------------------

def _shell_value_patterns(shell: dict) -> list[str]:
    """从 shell_json 收集数据区单元格的占位格式（如 'xx.x (xx.xx)'）。"""
    table = shell.get("table") or {}
    n_label_cols = int(table.get("row_label_columns") or 0)
    patterns: list[str] = []
    for row in table.get("rows") or []:
        if row.get("is_header"):
            continue
        cells = row.get("cells") or []
        for cell in cells[n_label_cols:]:
            text = re.sub(r"\s+", " ", str(cell)).strip()
            if "x" in text and text not in patterns:
                patterns.append(text)
    return patterns


def _pattern_to_regex(pattern: str, *, allow_ne: bool = False, allow_missing: bool = False) -> re.Pattern:
    """把 shell 占位模式翻成正则：x 串→整数，x.x 串→对应位数小数。

    占位以外的字符（括号、逗号、斜杠、% 等）按字面值保留，因此
    shell 写 'xx (xx.x)' 时 '83 (100.0%)' 会因多出 % 而不匹配。
    小数位数由占位串实际长度决定：'xx.xxx' → 三位小数。
    """
    if EVENT_PATTERN.fullmatch(pattern):
        return re.compile(r"(?:0(?:\s*\(NE\))?|[1-9]\d*\s*\(\s*(?:<0\.1|>99\.9|100|(?:[1-9]\d?\.\d|0\.[1-9]))\s*\))"
                          r"\s*\[\s*\d+\s*\]")
    out: list[str] = []
    for part in re.split(r"(x+\.x+|x+)", pattern):
        if re.fullmatch(r"x+\.x+", part):
            n_dec = len(part.split(".")[1])
            number = r"-?\d+\.\d{%d}" % n_dec
            out.append(f"(?:{number}|NE|\\.)" if allow_missing else f"(?:{number}|NE)" if allow_ne else number)
        elif re.fullmatch(r"x+", part):
            out.append(r"(?:-?\d+|NE|\.)" if allow_missing else r"(?:-?\d+|NE)" if allow_ne else r"-?\d+")
        else:
            out.append(re.escape(part))
    return re.compile("^" + "".join(out) + "$")


_HEADER_N_TOKEN_RE = re.compile(r"(?:\(\s*)?\bN\s*=\s*(?:x+|n+|#+|\{N\}|\d+)(?:\s*\))?", re.IGNORECASE)
_HEADER_STAT_TOKEN_RE = re.compile(r"\bn(?:\s*/\s*N\d*)?\s*\(\s*%\s*\)(?:\s*\[[^\]]+\])?", re.IGNORECASE)
_WORST_SECTION_RE = re.compile(r"\b(?:worst[- ]?case|any\s+post[- ]?baseline|overall\s+post[- ]?baseline)\b", re.IGNORECASE)


def _norm_hdr_text(value: str) -> str:
    text = re.sub(r"[–—−]", "-", str(value or ""))
    return re.sub(r"\s+", " ", text).strip().casefold()


def _clean_hdr_label(value: str) -> str:
    text = _HEADER_N_TOKEN_RE.sub("", str(value or ""))
    text = _HEADER_STAT_TOKEN_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip(" ,;:-")


def _shell_expected_headers(shell: dict) -> tuple[list[str], dict[str, int]]:
    """Return ``(expected_spanners, expected_leaf_counts)`` for Shell data columns."""
    table = shell.get("table") or {}
    rows = [r for r in (table.get("rows") or []) if r.get("is_header")]
    if not rows:
        return [], {}
    stub_count = max(1, int(table.get("row_label_columns") or 1))
    col_count = int(table.get("column_count") or len(rows[0].get("cells") or []))
    if col_count <= stub_count:
        return [], {}

    hdr_matrix = [
        list(r.get("cells") or []) + [""] * max(0, col_count - len(r.get("cells") or []))
        for r in rows
    ]
    n_hdr = len(hdr_matrix)

    # 1. Spanning parent headers (from explicit header_spans or repeated cells across columns)
    spanners: list[str] = []
    explicit_spans = table.get("header_spans")
    if isinstance(explicit_spans, list) and explicit_spans:
        for s in explicit_spans:
            if int(s.get("col", 0)) < stub_count or int(s.get("colspan", 1)) <= 1:
                continue
            label = _clean_hdr_label(str(s.get("text") or ""))
            if label and label not in spanners:
                spanners.append(label)
    elif n_hdr >= 2:
        for r_idx in range(n_hdr - 1):
            row = hdr_matrix[r_idx]
            col = stub_count
            while col < col_count:
                end = col + 1
                raw = " ".join(str(row[col]).split())
                while (
                    end < col_count
                    and raw
                    and " ".join(str(row[end]).split()) == raw
                    and all(
                        " ".join(str(hdr_matrix[p][col]).split()) == " ".join(str(hdr_matrix[p][end]).split())
                        for p in range(r_idx)
                    )
                ):
                    end += 1
                lower = {
                    tuple(" ".join(str(hdr_matrix[lr][j]).split()) for lr in range(r_idx + 1, n_hdr))
                    for j in range(col, end)
                }
                if end - col > 1 and len(lower) > 1:
                    label = _clean_hdr_label(raw)
                    if label and label not in spanners:
                        spanners.append(label)
                col = end

    # 2. Leaf column headers: find the lowest header row carrying meaningful non-N/non-stat data labels
    leaf_counts: dict[str, int] = {}
    for r_idx in range(n_hdr - 1, -1, -1):
        row = hdr_matrix[r_idx]
        # Skip rows where every non-empty data label is identical across all data cols (pure top spanner)
        cleaned = [_clean_hdr_label(str(row[c])) for c in range(stub_count, col_count)]
        non_empty = [c for c in cleaned if c and not re.fullmatch(r"x+", c, re.I)]
        if not non_empty:
            continue
        if len(non_empty) == col_count - stub_count and len(set(c.casefold() for c in non_empty)) == 1 and r_idx < n_hdr - 1:
            continue
        for lbl in non_empty:
            leaf_counts[lbl] = leaf_counts.get(lbl, 0) + 1
        break

    return spanners, leaf_counts


def _extract_header_block_lines(page_text: str, shell: dict, footnote_norms: list[str]) -> list[str]:
    """Isolate the column header zone of Page 1 strictly below the title block and above body rows."""
    lines = page_text.splitlines()
    table_num = str(shell.get("table_number") or "").strip()
    title_marker = (
        re.compile(rf"^\s*(?:Table|Figure|Listing|表)\s*{re.escape(table_num)}(?:\b|[:.\-–—\s]|$)", re.I)
        if table_num
        else re.compile(r"^\s*(?:Table|Figure|Listing)\s+\d+", re.I)
    )

    # 1. Locate end of the top title block (separated by at least one blank line after Table heading).
    title_idx = None
    for idx, line in enumerate(lines[:10]):
        if title_marker.match(line):
            title_idx = idx
            break

    start = 0
    if title_idx is not None:
        blank_after = next((i for i in range(title_idx + 1, min(len(lines), title_idx + 10)) if not lines[i].strip()), None)
        if blank_after is not None:
            start = blank_after + 1
            while start < len(lines) and not lines[start].strip():
                start += 1
        else:
            # Fallback for compact PDFs with no blank gap after titles: skip known title/population lines
            skip_texts = {
                _norm_hdr_text(shell.get("raw_title") or ""),
                _norm_hdr_text((shell.get("title") or {}).get("text") or ""),
                _norm_hdr_text(shell.get("analysis_population") or ""),
            }
            start = title_idx + 1
            while start < min(len(lines), title_idx + 6):
                norm = _norm_hdr_text(lines[start])
                if not norm or any(norm == s or (s and len(s) >= 6 and s in norm) for s in skip_texts if s):
                    start += 1
                    continue
                break

    # 2. Locate the first body line (either numeric cells or a literal non-header Shell row label).
    table = shell.get("table") or {}
    stub_count = max(1, int(table.get("row_label_columns") or 1))
    body_literal_labels = {
        _norm_hdr_text(str((r.get("cells") or [""])[min(stub_count - 1, len(r.get("cells") or [""]) - 1)]))
        for r in (table.get("rows") or [])
        if not r.get("is_header")
    }
    body_literal_labels.discard("")

    end = min(len(lines), start + 14)
    for idx in range(start, min(len(lines), start + 25)):
        raw = lines[idx]
        if not raw.strip():
            continue
        cells = _split_cells(raw)
        if not cells:
            continue
        # Numeric value cell in data columns → definitively inside the table body.
        if any(_VALUE_LIKE.match(c) for c in cells):
            end = idx
            break
        # Single left-aligned body section heading matching Shell body (e.g. "Worst-Case Post-Baseline [1]", "Sex-n(%)")
        if len(cells) == 1 and not raw[0].isspace() and _norm_hdr_text(cells[0]) in body_literal_labels:
            end = idx
            break
        # Footer start
        compact = re.sub(r"\s+", "", raw)
        if len(compact) >= 10 and any(norm.startswith(compact) or compact.startswith(norm[:12]) for norm in footnote_norms):
            end = idx
            break

    return [line for line in lines[start:end] if line.strip()]


def _count_label_in_header_lines(header_lines: list[str], label: str) -> int:
    """Count occurrences of a header label in the header zone, tolerating multi-line cell wraps."""
    norm_label = _norm_hdr_text(label)
    if not norm_label:
        return 0
    norm_blob = "\n".join(_norm_hdr_text(line) for line in header_lines)
    prefix = r"(?<![a-z0-9])" if norm_label[0].isalnum() else ""
    suffix = r"(?![a-z0-9])" if norm_label[-1].isalnum() else ""
    direct = len(re.findall(prefix + re.escape(norm_label) + suffix, norm_blob))
    if direct > 0:
        return direct
    # Multi-word label wrapped across two header lines (e.g. "Abnormal," on line 1 and "NCS" on line 2)
    tokens = [tok.strip(" ,;:") for tok in norm_label.split() if len(tok.strip(" ,;:")) >= 2]
    if len(tokens) >= 2:
        counts = [
            len(re.findall(r"(?<![a-z0-9])" + re.escape(tok) + r"(?![a-z0-9])", norm_blob))
            for tok in tokens
        ]
        return min(counts) if counts else 0
    return 0


def _check_pdf_headers(page_texts: list[str], shell: dict, footnote_norms: list[str]) -> list[dict[str, Any]]:
    """Verify Page 1 table header block preserves Shell spanners and leaf column labels."""
    if not page_texts:
        return []
    spanners, leaf_counts = _shell_expected_headers(shell)
    if not spanners and not leaf_counts:
        return []
    header_lines = _extract_header_block_lines(page_texts[0], shell, footnote_norms)
    if not header_lines:
        return []

    missing_spanners: list[str] = []
    for spanner in spanners:
        if _count_label_in_header_lines(header_lines, spanner) == 0:
            missing_spanners.append(spanner)

    missing_leaves: list[dict[str, Any]] = []
    for leaf, expected_n in leaf_counts.items():
        actual_n = _count_label_in_header_lines(header_lines, leaf)
        if actual_n < expected_n:
            missing_leaves.append({"label": leaf, "expected": expected_n, "actual": actual_n})

    if not missing_spanners and not missing_leaves:
        return []

    parts: list[str] = []
    if missing_spanners:
        parts.append(f"缺少跨列父表头：{missing_spanners}")
    if missing_leaves:
        leaf_desc = ", ".join(f"{item['label']}（期望 {item['expected']} 列，实际 {item['actual']} 列）" for item in missing_leaves[:6])
        parts.append(f"缺少或不足的叶子列头：{leaf_desc}")
    return [{
        "check": "missing_header_labels",
        "severity": "error",
        "message": (
            "PDF 表格列头与 Shell 多层表头不符（" + "；".join(parts) + "）。"
            "严禁把子列头留空（label = \"\"）或塞入主标题；多层表头请优先在 tfl_submit_r 中传入 report_spec 自动按 Shell 渲染，"
            "或在 reporter 中使用 spanning_header() 并填写每个叶子列的真实 label。"
        ),
        "examples": [
            *[{"kind": "spanner", "label": s} for s in missing_spanners[:_MAX_EXAMPLES]],
            *[{"kind": "leaf", **item} for item in missing_leaves[:_MAX_EXAMPLES]],
        ],
    }]


def _shell_has_shift_categories(shell: dict) -> bool:
    """shell 行标签里出现 Low/High 类别 → 属于移位交叉表。"""
    table = shell.get("table") or {}
    for row in table.get("rows") or []:
        for label in row.get("row_labels") or []:
            if str(label).strip() in {"Low", "High", "Abnormal"}:
                return True
    return False


# ---------------------------------------------------------------------------
# PDF 正文抽取
# ---------------------------------------------------------------------------

def _split_cells(line: str) -> list[str]:
    """layout 模式文本按 2+ 空格切列；保持单元格内单空格（如 '0.1 (0.04)'）。"""
    line = _EVENT_CELL_LAYOUT.sub(lambda m: m[1] + (f" ({m[2]})" if m[2] else "") + f" [{m[3]}]", line)
    return [chunk.strip() for chunk in re.split(r"\s{2,}", line.strip()) if chunk.strip()]


def _body_lines(
    page_text: str,
    footnote_norms: list[str],
) -> tuple[list[str], list[str]]:
    """切出正文行（列标题行之后、脚注之前）。

    返回 (body_lines, all_lines)。列标题行的识别特征：含 '(N = '。
    脚注识别：去空白后与 shell footnotes 做双向前缀比较，兼容 layout
    模式把脚注折成短行（如 'Abbreviations:' 单独成行）的情况。
    """
    lines = page_text.splitlines()
    header_idx = None
    for i, line in enumerate(lines[:25]):
        if re.search(r"(?:\(\s*)?\bN\s*=\s*\d+", line, re.I):
            header_idx = i
    start = (header_idx + 1) if header_idx is not None else 0

    end = len(lines)
    for i in range(start, len(lines)):
        compact = re.sub(r"\s+", "", lines[i])
        if len(compact) < 4:
            continue
        for norm in footnote_norms:
            # A：脚注首行被折成短行（如 'Abbreviations:' 单独成行），
            #    要求至少 10 个字符，避免正文里的 'Baseline' 行标签误判
            # B：行以脚注开头（未折行或折行点靠后）
            if (len(compact) >= 10 and norm.startswith(compact)) or compact.startswith(norm[:12]):
                end = i
                break
        else:
            continue
        break
    return lines[start:end], lines


def non_landscape_pages(pages):
    """Return 1-based page numbers whose visible page is not landscape."""
    result = []
    for number, page in enumerate(pages, 1):
        width, height = page.cropbox.width, page.cropbox.height
        if page.rotation % 180:
            width, height = height, width
        if width <= height:
            result.append(number)
    return result


def text_outside_page(pages):
    """Find direct page text with a baseline origin outside the visible page."""
    result = []
    for number, page in enumerate(pages, 1):
        crop, media = page.cropbox, page.mediabox
        tolerance = 1.0 / float(page.user_unit)
        left = float(max(crop.left, media.left)) - tolerance
        right = float(min(crop.right, media.right)) + tolerance
        bottom = float(max(crop.bottom, media.bottom)) - tolerance
        top = float(min(crop.top, media.top)) + tolerance
        count = 0
        xobject_depth = 0

        def before(operator, *_args):
            nonlocal xobject_depth
            if operator == b"Do":
                xobject_depth += 1

        def after(operator, *_args):
            nonlocal xobject_depth
            if operator == b"Do":
                xobject_depth -= 1

        def visit(value, cm, tm, *_args):
            nonlocal count
            # pypdf's Form XObject visitor reports local coordinates without its placement.
            if xobject_depth or not value.strip():
                return
            # Text and page bounds share unrotated PDF user space.
            x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
            y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
            if not (left <= x <= right and bottom <= y <= top):
                count += 1

        page.extract_text(visitor_text=visit, visitor_operand_before=before, visitor_operand_after=after)
        if count:
            result.append({"page": number, "text_runs": count})
    return result


def repeated_table_headings(page_texts, table_number):
    """Detect repeated identical report headings on one page (both two-line and single-line layouts)."""
    if not table_number:
        return []
    escaped = re.escape(str(table_number))
    standalone_marker = re.compile(rf"(?:Table\s+|Figure\s+|Listing\s+|表\s*){escaped}\s*[:.：]?$", re.I)
    inline_marker = re.compile(rf"^(?:Table\s+|Figure\s+|Listing\s+|表\s*){escaped}\s*[:.\-–—：]?\s+(.+)$", re.I)
    result = []
    for number, text in enumerate(page_texts, 1):
        lines = [" ".join(line.split()).casefold() for line in text.splitlines() if line.strip()]
        headings: Counter[str] = Counter()
        for idx, line in enumerate(lines):
            if standalone_marker.fullmatch(line) and idx + 1 < len(lines):
                headings[lines[idx + 1]] += 1
            elif match := inline_marker.match(line):
                headings[match.group(1).strip()] += 1
        repeats = max(headings.values(), default=0)
        if repeats > 1:
            result.append({"page": number, "occurrences": repeats})
    return result


def verify_pdf(
    pdf_path: str | Path,
    shell: dict,
    *,
    direct_reporter: bool = False,
    language: str | None = None,
) -> dict[str, Any]:
    """对单个 PDF 执行结构断言，返回 {status, issues, stats}。"""
    from pypdf import PdfReader  # 延迟导入，未安装时不影响其他模块

    reader = PdfReader(str(pdf_path))
    # layout 模式下脚注会被折成短行（如 'Abbreviations:' 单独成行），
    # 因此匹配时去掉空白后做双向前缀比较，而非固定的 15 字符前缀
    footnote_norms = [
        re.sub(r"\s+", "", str(fn)) for fn in (shell.get("footnotes") or []) if str(fn).strip()
    ]
    value_patterns = _shell_value_patterns(shell)
    headers = [c.get("header") or c.get("validation_label", "") for c in (shell.get("table") or {}).get("columns", [])]
    is_shift_table = _shell_has_shift_categories(shell)
    # 页面方向 ground truth：shell DOCX 分节设置（旧 shell_json 无该字段时跳过校验）
    expected_orientation = str(shell.get("page_orientation") or "").strip().lower()
    if expected_orientation not in ("landscape", "portrait"):
        expected_orientation = ""

    repetition_examples: list[dict[str, Any]] = []
    format_examples: list[dict[str, Any]] = []
    orphan_examples: list[dict[str, Any]] = []
    column_split_pages: list[dict[str, Any]] = []
    stub_pages = 0  # 含行标签列的正常页数（列分页判定需要至少一个正常页对照）
    negative_zero_count = 0
    zero_cell_count = 0
    pct_cell_count = 0
    value_cell_count = 0  # 正文全部数值单元格数（all_zero 判定的分母）
    zero_value_count = 0  # 其中取值为零（'0'/'0.0'/'0 (0.0)' 等）的单元格数
    section_stats: list[dict[str, Any]] = []
    current_section: dict[str, Any] | None = None

    page_texts = []
    for page_no, page in enumerate(reader.pages, start=1):
        text = page.extract_text(extraction_mode="layout") or ""
        page_texts.append(text)
        body, _ = _body_lines(text, footnote_norms)

        prev_col1: str | None = None
        prev_multi = False  # 上一个行标签所在行是否含数值列
        prev_indented: bool | None = None  # 上一非空行是否缩进（用于识别折行续行）
        last_nonempty: tuple[int, str] | None = None  # (行号, 原文)
        stub_label_rows = 0  # 本页含行标签（非数值首格）的正文行数
        value_only_rows = 0  # 本页所有单元格都是数值的正文行数

        body_leads = [len(line) - len(line.lstrip(" ")) for line in body if line.strip()]
        base_indent = min(body_leads) if body_leads and min(body_leads) <= 2 else 0

        for row_no, raw in enumerate(body, start=1):
            if not raw.strip():
                prev_col1 = None  # 空行重置相邻关系
                prev_multi = False
                continue
            starts_col1 = (len(raw) - len(raw.lstrip(" "))) <= base_indent
            cells = _split_cells(raw)
            # 折行续行：长标签换行后续行会顶格、只有一个单词片段、上一行是缩进行
            # （如 'UPPER RESPIRATORY TRACT' / 'INFECTION'），不算行标签；
            # 含空格或括号的完整标签（如 'Chloride (mmol/L)'）不作续行处理
            is_wrap_cont = (
                starts_col1
                and len(cells) == 1
                and prev_indented is True
                and " " not in cells[0]
                and "(" not in cells[0]
            )
            col1 = cells[0] if starts_col1 and cells and not is_wrap_cont else None

            # -- 断言 1：行标签相邻重复 ------------------------------------
            # （要求至少一次出现带数值列，排除两个不同长标签折出相同续行片段及常见合法重复小项）
            benign_repeat = col1 is not None and col1.strip().casefold() in {
                "n", "yes", "no", "missing", "total", "other", "unknown", "not done", "none",
            }
            if col1 and not benign_repeat and col1 == prev_col1 and (len(cells) >= 2 or prev_multi):
                if len(repetition_examples) < _MAX_EXAMPLES:
                    repetition_examples.append({
                        "page": page_no,
                        "label": col1,
                        "note": "同一行标签出现在相邻行",
                    })
            if col1:
                prev_col1 = col1
                prev_multi = len(cells) >= 2

            # -- 断言 2/3：单元格格式与负零 --------------------------------
            value_like = [_VALUE_LIKE.match(cell) is not None for cell in cells]
            if starts_col1 and cells and not is_wrap_cont and not any(value_like):
                current_section = {
                    "page": page_no,
                    "heading": cells[0],
                    "value_cells": 0,
                    "zero_cells": 0,
                }
                section_stats.append(current_section)
            if any(value_like) and not all(value_like):
                stub_label_rows += 1  # 数值列之外还有标签单元格 → 正常页
            elif cells and all(value_like):
                value_only_rows += 1  # 整行纯数值 → 列续页特征
            for index, cell in enumerate(cells):
                if not _VALUE_LIKE.match(cell):
                    continue
                value_cell_count += 1
                is_zero = bool(_ZERO_VALUE.fullmatch(cell) or _ZERO_RATIO.fullmatch(cell))
                if is_zero:
                    zero_value_count += 1
                if current_section is not None:
                    current_section["value_cells"] += 1
                    if is_zero:
                        current_section["zero_cells"] += 1
                if _NEGATIVE_ZERO.search(cell):
                    negative_zero_count += 1
                if cell == "0":
                    zero_cell_count += 1
                if re.match(r"^\d+ \(", cell):
                    pct_cell_count += 1
                header = headers[index] if len(headers) == len(cells) else ""
                labels = [part for part in cells[:index] if not _VALUE_LIKE.fullmatch(part)]
                if value_patterns and validate_cell_by_rounding_rule(cell, labels, header, value_patterns):
                    if len(format_examples) < _MAX_EXAMPLES:
                        format_examples.append({"page": page_no, "cell": cell})

            last_nonempty = (row_no, raw)
            prev_indented = not starts_col1

        if stub_label_rows:
            stub_pages += 1
        elif value_only_rows >= 3:
            # 整页没有行标签列、且有多行纯数值 → 表过宽被列分页，
            # 本页是被挤到续页的治疗组/Overall 列（待 loop 结束后结合对照页判定）
            column_split_pages.append({
                "page": page_no,
                "value_only_rows": value_only_rows,
                "note": f"{value_only_rows} 行纯数值、无行标签列",
            })

        # -- 断言 4：页底孤立标题 ------------------------------------------
        if last_nonempty is not None:
            _, raw = last_nonempty
            cells = _split_cells(raw)
            # 折行片段（'GENERALISATION'、'INFECTION'、'[3]' 等单词/脚注引用
            # 续行，数值在上一行）不算孤立标题；含空格/括号的完整标签仍判定
            is_wrap_fragment = (
                len(cells) == 1
                and " " not in cells[0]
                and "(" not in cells[0]
            )
            is_footer_or_note = bool(
                cells
                and re.match(
                    r"^(?:source(?:\s+data)?\s*:|note\s*:|footnote\s*:|abbreviations?\s*:|"
                    r"data\s+cutoff\b|program\s*:|output\s*:|page\s+\d+\b|\[\d+\]\s)",
                    cells[0],
                    re.I,
                )
            )
            if (
                starts_col1
                and len(cells) == 1
                and not is_wrap_fragment
                and not is_footer_or_note
                and not _VALUE_LIKE.match(cells[0])
            ):
                orphan_examples.append({"page": page_no, "heading": cells[0]})

    issues: list[dict[str, Any]] = []
    issues.extend(_check_pdf_headers(page_texts, shell, footnote_norms))
    if direct_reporter:
        for name, pattern, label in (
            ("missing_page_number", r"\bPage\s+\d+\s+of\s+\d+\b", "Page X of Y"),
            ("missing_generation_timestamp", r"\bOutput\s+Generated\s*:\s*\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}\b",
             "Output Generated 时间戳"),
        ):
            pages = [number for number, text in enumerate(page_texts, 1) if not re.search(pattern, text, re.I)]
            if pages:
                issues.append({"check": name, "severity": "warning",
                               "message": f"PDF 第 {pages[:20]} 页缺少 {label}。"})
    repeated = repeated_table_headings(page_texts, shell.get("table_number"))
    if repeated:
        pages = [item["page"] for item in repeated[:20]]
        issues.append({
            "check": "repeated_table_heading",
            "severity": "error",
            "message": f"PDF 页码 {pages} 内重复出现相同表号和标题。若每个表块需独占一页，"
                       "请在当前表块之后分页；reporter::add_content 的 page_break 控制表块之后是否分页。",
            "examples": repeated[:20],
        })
    outside = text_outside_page(reader.pages)
    if outside:
        pages = [item["page"] for item in outside[:20]]
        issues.append({
            "check": "text_outside_page",
            "severity": "error",
            "message": f"PDF 第 {pages} 页有文字落在可见页框外，请核对分页位置和页边距。",
            "examples": outside[:20],
        })
    if expected_orientation:
        other_pages = non_landscape_pages(reader.pages)
        mismatches = (other_pages if expected_orientation == "landscape" else
                      sorted(set(range(1, len(reader.pages) + 1)) - set(other_pages)))
        if mismatches:
            issues.append({
                "check": "orientation_mismatch",
                "severity": "error",
                "message": f"PDF 需使用 {expected_orientation}。方向不符的页码：{mismatches[:20]}。",
                "examples": [{"page": page} for page in mismatches[:20]],
            })
    if value_cell_count and zero_value_count == value_cell_count:
        if (language or "").strip().lower() == "sas":
            zero_hint = (
                "（如 SAS WHERE/IF 条件区分大小写、字符列尾随空格未用 upcase(strip(...))、"
                "变量类型不匹配或未排序 MERGE）"
            )
        else:
            zero_hint = "（如 haven 把 SAS 字符缺失值读成 \"\"，is.na() 过滤失效）"
        issues.append({
            "check": "all_zero_table",
            "severity": "error",
            "message": f"整表 {value_cell_count} 个数值单元格全为 0，疑似过滤条件杀死全部记录{zero_hint}，请核对过滤条件",
            "examples": [],
        })
    elif value_cell_count and zero_value_count < value_cell_count:
        populated_sections = [s for s in section_stats if s["value_cells"] > 0]
        if len(populated_sections) >= 2:
            err_sections = [
                s for s in populated_sections
                if s["value_cells"] >= 8
                and s["zero_cells"] == s["value_cells"]
                and _WORST_SECTION_RE.search(s["heading"])
            ]
            warn_sections = [
                s for s in populated_sections
                if s["value_cells"] >= 12
                and s["zero_cells"] == s["value_cells"]
                and s not in err_sections
            ]
            if err_sections:
                names = [s["heading"] for s in err_sections[:_MAX_EXAMPLES]]
                issues.append({
                    "check": "all_zero_section",
                    "severity": "error",
                    "message": (
                        f"表内汇总/最差基线后分块 {names} 全部数值为 0，但同表其他访视分块存在非零计数，"
                        "疑似分类编码不匹配（如 AB, NCS vs Abnormal, NCS）或分组列在 aggregate/merge 后丢失。"
                    ),
                    "examples": err_sections[:_MAX_EXAMPLES],
                })
            elif warn_sections:
                names = [s["heading"] for s in warn_sections[:_MAX_EXAMPLES]]
                issues.append({
                    "check": "all_zero_section",
                    "severity": "warning",
                    "message": f"表内分块 {names} 全部数值为 0（其余分块非零），请核对访视/分类编码筛选条件。",
                    "examples": warn_sections[:_MAX_EXAMPLES],
                })
    from ..specs import extract_programming_note_visits, normalize_visit_text

    pn_visits = extract_programming_note_visits(shell.get("programming_note"))
    if pn_visits:
        full_norm = normalize_visit_text(" ".join(page_texts)).casefold()
        missing_visits = [v for v in pn_visits if not re.search(rf"(?<!\w){re.escape(v.casefold())}(?!\w)", full_norm)]
        if missing_visits:
            issues.append({
                "check": "missing_programming_note_visits",
                "severity": "error",
                "message": (
                    f"Shell programming_note 明确列出的访视未全部出现在 PDF 中（缺失 {len(missing_visits)}/{len(pn_visits)} 项："
                    + "、".join(missing_visits[:6])
                    + (" 等" if len(missing_visits) > 6 else "")
                    + "），请核对 AVISIT/ATPT 访视与时间点筛选。"
                ),
                "examples": [{"visit": v} for v in missing_visits[:_MAX_EXAMPLES]],
            })
    if repetition_examples:
        issues.append({
            "check": "stub_label_repetition",
            "severity": "error",
            "message": "行标签在相邻行重复出现（shell 中分组标签只在块首行出现一次）",
            "examples": repetition_examples,
        })
    if format_examples:
        issues.append({
            "check": "format_pattern_mismatch",
            "severity": "warning",
            "message": "正文单元格与统计舍入规则或 Shell 结构不符，请人工确认",
            "examples": format_examples,
        })
    if negative_zero_count:
        issues.append({
            "check": "negative_zero",
            "severity": "warning",
            "message": f"存在 {negative_zero_count} 处 '-0.0' 负零显示（微小负数格式化产物）",
            "examples": [],
        })
    if orphan_examples:
        issues.append({
            "check": "orphan_heading",
            "severity": "warning",
            "message": "页底出现孤立的组标题行（标题与数据被分页拆散）",
            "examples": orphan_examples[:_MAX_EXAMPLES],
        })
    if column_split_pages and stub_pages:
        # 存在正常页对照时的纯数值页 = 表过宽被横向列分页（与 shell 单页列布局冲突）
        pages = [item["page"] for item in column_split_pages]
        issues.append({
            "check": "column_split",
            "severity": "error",
            "message": (
                f"表过宽发生列分页：第 {pages} 页只有数值列、缺少行标签列"
                "（治疗组/Overall 列被挤到续页，与 shell 的单页列布局冲突）"
            ),
            "examples": column_split_pages[:_MAX_EXAMPLES],
        })
    if is_shift_table and pct_cell_count:
        zero_share = zero_cell_count / max(zero_cell_count + pct_cell_count, 1)
        if zero_share > 0.85:
            issues.append({
                "check": "shift_sparse_zeros",
                "severity": "warning",
                "message": (
                    f"移位表全 '0' 单元格占比 {zero_share:.0%}，异常计数几乎为空，"
                    "请核对分类变量口径（如 ANRIND/BNRIND 是否退化、应否使用 LBNRIND）"
                ),
                "examples": [],
            })

    status = "pass"
    if any(issue["severity"] == "error" for issue in issues):
        status = "fail"
    elif issues:
        status = "warn"
    return {
        "status": status,
        "issues": issues,
        "stats": {
            "pages": len(reader.pages),
            "page_orientation": expected_orientation or None,
            "negative_zero_cells": negative_zero_count,
            "zero_cells": zero_cell_count,
            "pct_cells": pct_cell_count,
            "value_cells": value_cell_count,
            "zero_value_cells": zero_value_count,
            "column_split_pages": [item["page"] for item in column_split_pages],
            "shell_value_patterns": value_patterns,
        },
    }


# ---------------------------------------------------------------------------
# 刷新 + 验收入口
# ---------------------------------------------------------------------------
