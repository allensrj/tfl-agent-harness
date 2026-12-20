"""CDISC ARS v1.0 (ARM subset) projection and human-readable Annotated Shell view model.

Non-intrusive adapter: projects existing shell_annotation + Shell + Define metadata into:
1. A CDISC ARS v1.0 ReportingEvent JSON document (study-level & per-table) for exploration and QC.
2. A study-level shared metadata summary (AnalysisSet, DataSubset, GroupingFactor, AnalysisMethod).
3. Per-table Annotated Shell view models for human-friendly clinical review.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .reused.shell_parser import output_kind
from .common import canonical, digest
from .row_definitions import shell_rows_with_ids
from .specs import shell_for_display
from .reused.row_labels import label_text
from .reused.sas_reports import (
    _multi_stub_entries,
    _conditional_shell_labels,
    _dynamic_annotation_labels,
    _is_shell_placeholder_label,
    _normalize_row_label,
)
from .shell_annotation import review_fields

ARS_STANDARD_VERSION = "1.0"

_COMPARATOR_MAP = {
    "eq": "EQ",
    "ne": "NE",
    "lt": "LT",
    "le": "LE",
    "gt": "GT",
    "ge": "GE",
    "in": "IN",
    "not_in": "NOTIN",
    "missing": "EQ",
    "is_missing": "EQ",
    "not_missing": "NE",
}

_SYMBOL_MAP = {
    "eq": "=",
    "ne": "≠",
    "lt": "<",
    "le": "≤",
    "gt": ">",
    "ge": "≥",
    "in": "∈",
    "not_in": "∉",
    "missing": "缺失（空）",
    "is_missing": "缺失（空）",
    "not_missing": "非缺失",
}

_STAT_LABELS = frozenset({
    "n", "mean", "sd", "mean (sd)", "mean(sd)", "median", "q1, q3",
    "median (q1, q3)", "min, max", "min - max", "min", "max", "se", "cv%", "95% ci",
})


def _slug(value: str, fallback: str = "ITEM") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", str(value or "").strip()).strip("_").upper()
    return (cleaned[:40] or fallback)


def human_condition(node: Any, *, dataset: str | None = None) -> str:
    """Translate condition DSL or string into concise human-readable Chinese/clinical text."""
    if node is None:
        return ""
    if isinstance(node, str):
        text = node.strip()
        if not text:
            return ""
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict) and "op" in parsed:
                    return human_condition(parsed, dataset=dataset)
            except ValueError:
                pass
        return text
    if not isinstance(node, dict):
        return str(node)
    op = str(node.get("op") or "").strip().lower()
    if op in ("and", "or"):
        joiner = " 且 " if op == "and" else " 或 "
        parts = [human_condition(item, dataset=dataset) for item in (node.get("conditions") or [])]
        parts = [p for p in parts if p]
        return f"（{joiner.join(parts)}）" if len(parts) > 1 else (parts[0] if parts else "")
    if op == "not":
        inner = human_condition(node.get("condition"), dataset=dataset)
        return f"非（{inner}）" if inner else ""
    if op == "expr":
        return str(node.get("text") or "").strip()
    var = str(node.get("variable") or "").strip()
    prefix = f"{dataset}.{var}" if dataset and var and "." not in var else var
    sym = _SYMBOL_MAP.get(op, op)
    if op in ("missing", "is_missing", "not_missing"):
        return f"{prefix} {sym}".strip()
    if "values" in node and isinstance(node["values"], list):
        vals = "、".join(str(v) for v in node["values"])
        if op == "in" and len(node["values"]) == 1:
            return f"{prefix} = {vals}"
        return f"{prefix} {sym} [{vals}]"
    if "value" in node:
        return f"{prefix} {sym} {node['value']}"
    return f"{prefix} {sym}".strip()


def _dsl_to_where_clause(
    node: Any,
    *,
    dataset: str,
    variable: str = "",
    level: int = 1,
    order: int = 1,
) -> dict[str, Any]:
    """Convert harness condition DSL into a CDISC ARS v1.0 WhereClause object."""
    if not isinstance(node, dict):
        return {"level": level, "order": order, "description": str(node or "").strip()}
    op = str(node.get("op") or "").strip().lower()
    if op in ("and", "or"):
        children = [
            _dsl_to_where_clause(child, dataset=dataset, variable=variable, level=level + 1, order=i)
            for i, child in enumerate(node.get("conditions") or [], start=1)
        ]
        return {
            "level": level,
            "order": order,
            "compoundExpression": {
                "logicalOperator": op.upper(),
                "whereClauses": children,
            },
        }
    if op == "not":
        child = _dsl_to_where_clause(node.get("condition"), dataset=dataset, variable=variable, level=level + 1, order=1)
        return {
            "level": level,
            "order": order,
            "compoundExpression": {
                "logicalOperator": "NOT",
                "whereClauses": [child],
            },
        }
    if op == "expr":
        return {"level": level, "order": order, "description": str(node.get("text") or "").strip()}
    var = str(node.get("variable") or variable or "").strip()
    comp = _COMPARATOR_MAP.get(op, "EQ")
    if op in ("missing", "is_missing", "not_missing"):
        vals = [""]
    elif "values" in node and isinstance(node["values"], list):
        vals = [str(v) for v in node["values"]]
    elif "value" in node:
        vals = [str(node["value"])]
    else:
        vals = [""]
    return {
        "level": level,
        "order": order,
        "condition": {
            "dataset": dataset,
            "variable": var,
            "comparator": comp,
            "value": vals,
        },
    }


def _infer_method_profile(shell: dict, analysis: dict) -> dict[str, Any]:
    """Classify the primary statistical method and ARS Operations from Shell patterns & analysis rules."""
    rows = (shell.get("table") or {}).get("rows") or []
    stub_count = max(1, int((shell.get("table") or {}).get("row_label_columns") or 1))
    body_cells = [
        re.sub(r"\s+", " ", str(c or "")).strip()
        for r in rows if not r.get("is_header")
        for c in (r.get("cells") or [])[stub_count:]
    ]
    body_stubs = [
        _normalize_row_label(c)
        for r in rows if not r.get("is_header")
        for c in (r.get("cells") or [])[:stub_count]
        if str(c or "").strip()
    ]
    header_text = " ".join(
        str(c or "") for r in rows if r.get("is_header") for c in (r.get("cells") or [])
    ).lower()
    methods_text = str(analysis.get("methods") or "").lower()

    has_event = any(re.search(r"x+\s*\(\s*x+(?:\.x+)?\s*%?\s*\)\s*\[\s*x+\s*\]", c, re.I) for c in body_cells) or "[e]" in header_text
    has_cont = any(s in {"mean (sd)", "median", "min, max"} for s in body_stubs)
    has_cat = any(re.search(r"x+\s*\(\s*x+(?:\.x+)?\s*%?\s*\)", c, re.I) for c in body_cells) or "n (%)" in header_text
    is_shift = (
        "shift" in str((shell.get("title") or {}).get("text") or "").lower()
        or "shift" in methods_text
        or ("baseline" in header_text and any(s in {"low", "normal", "high", "ab, ncs", "abnormal, ncs"} for s in body_stubs))
    )

    if has_event:
        return {
            "key": "METH_AE_NPCTE",
            "name": "Adverse Event Count, Percentage, and Event Frequency",
            "badge": "不良事件频数 n (%) [e]",
            "summary": "受试者去重人数 n、占比 (%) 及事件总次数 [e]",
            "operations": [
                {"id": "OP_AE_N", "name": "Subject Count", "label": "n", "order": 1, "resultPattern": "xx"},
                {"id": "OP_AE_DENOM", "name": "Group Denominator", "label": "N", "order": 2, "resultPattern": "xx"},
                {
                    "id": "OP_AE_PCT", "name": "Subject Percentage", "label": "%", "order": 3, "resultPattern": "(xx.x)",
                    "referencedOperationRelationships": [
                        {"id": "REL_AE_NUM", "referencedOperationRole": {"controlledTerm": "NUMERATOR"}, "operationId": "OP_AE_N"},
                        {"id": "REL_AE_DEN", "referencedOperationRole": {"controlledTerm": "DENOMINATOR"}, "operationId": "OP_AE_DENOM"},
                    ],
                },
                {"id": "OP_AE_EVENTS", "name": "Event Count", "label": "[e]", "order": 4, "resultPattern": "[x]"},
            ],
        }
    if is_shift:
        return {
            "key": "METH_SHIFT_NPCT",
            "name": "Shift Table Cross-Tabulation Count and Percentage",
            "badge": "移位交叉表 n (%)",
            "summary": "基线类别（行）× 治疗后类别（列）交叉频数与百分比",
            "operations": [
                {"id": "OP_SH_N", "name": "Shift Cell Count", "label": "n", "order": 1, "resultPattern": "xx"},
                {"id": "OP_SH_DENOM", "name": "Paired Baseline/Post-Baseline Denominator", "label": "N", "order": 2, "resultPattern": "xx"},
                {
                    "id": "OP_SH_PCT", "name": "Shift Percentage", "label": "%", "order": 3, "resultPattern": "(xx.x)",
                    "referencedOperationRelationships": [
                        {"id": "REL_SH_NUM", "referencedOperationRole": {"controlledTerm": "NUMERATOR"}, "operationId": "OP_SH_N"},
                        {"id": "REL_SH_DEN", "referencedOperationRole": {"controlledTerm": "DENOMINATOR"}, "operationId": "OP_SH_DENOM"},
                    ],
                },
            ],
        }
    if has_cont and has_cat:
        return {
            "key": "METH_MIXED_CONT_CAT",
            "name": "Mixed Descriptive Statistics (Continuous & Categorical)",
            "badge": "混合型：连续统计 + 分类频数",
            "summary": "连续变量输出 n / Mean (SD) / Median / Min, Max；分类变量输出 n (%)",
            "operations": [
                {"id": "OP_MIX_N", "name": "Count", "label": "n", "order": 1, "resultPattern": "xx"},
                {"id": "OP_MIX_PCT", "name": "Percentage", "label": "%", "order": 2, "resultPattern": "(xx.x)"},
                {"id": "OP_MIX_MEAN", "name": "Mean", "label": "Mean", "order": 3, "resultPattern": "xx.xx"},
                {"id": "OP_MIX_SD", "name": "Standard Deviation", "label": "SD", "order": 4, "resultPattern": "(xx.xxx)"},
                {"id": "OP_MIX_MED", "name": "Median", "label": "Median", "order": 5, "resultPattern": "xx.xx"},
                {"id": "OP_MIX_MIN", "name": "Minimum", "label": "Min", "order": 6, "resultPattern": "xx.x"},
                {"id": "OP_MIX_MAX", "name": "Maximum", "label": "Max", "order": 7, "resultPattern": "xx.x"},
            ],
        }
    if has_cont:
        return {
            "key": "METH_CONT_DESC",
            "name": "Continuous Variable Descriptive Statistics",
            "badge": "连续统计量（n / Mean(SD) / Median / Min, Max）",
            "summary": "非缺失观测数 n、均值（标准差）、中位数、最小/最大值",
            "operations": [
                {"id": "OP_CNT_N", "name": "Count", "label": "n", "order": 1, "resultPattern": "xx"},
                {"id": "OP_CNT_MEAN", "name": "Mean", "label": "Mean", "order": 2, "resultPattern": "xx.xx"},
                {"id": "OP_CNT_SD", "name": "Standard Deviation", "label": "SD", "order": 3, "resultPattern": "(xx.xxx)"},
                {"id": "OP_CNT_MED", "name": "Median", "label": "Median", "order": 4, "resultPattern": "xx.xx"},
                {"id": "OP_CNT_MIN", "name": "Minimum", "label": "Min", "order": 5, "resultPattern": "xx.x"},
                {"id": "OP_CNT_MAX", "name": "Maximum", "label": "Max", "order": 6, "resultPattern": "xx.x"},
            ],
        }
    return {
        "key": "METH_CAT_NPCT",
        "name": "Categorical Subject Count and Percentage",
        "badge": "分类频数 n (%)",
        "summary": "受试者去重计数 n 及占对应列分母百分比 (%)",
        "operations": [
            {"id": "OP_CAT_N", "name": "Subject Count", "label": "n", "order": 1, "resultPattern": "xx"},
            {"id": "OP_CAT_DENOM", "name": "Group Denominator", "label": "N", "order": 2, "resultPattern": "xx"},
            {
                "id": "OP_CAT_PCT", "name": "Percentage", "label": "%", "order": 3, "resultPattern": "(xx.x)",
                "referencedOperationRelationships": [
                    {"id": "REL_CAT_NUM", "referencedOperationRole": {"controlledTerm": "NUMERATOR"}, "operationId": "OP_CAT_N"},
                    {"id": "REL_CAT_DEN", "referencedOperationRole": {"controlledTerm": "DENOMINATOR"}, "operationId": "OP_CAT_DENOM"},
                ],
            },
        ],
    }


def _column_annotations_for_shell(shell: dict, col_vars: list[dict], *, total_rule: str = "") -> list[dict[str, Any]]:
    """Align column_variables to Shell data columns (handles 1-to-1, 1-to-many treatment var, and multi-header tables)."""
    table = shell.get("table") or {}
    rows = table.get("rows") or []
    stub_count = max(1, int(table.get("row_label_columns") or 1))
    col_count = int(table.get("column_count") or (len(rows[0]["cells"]) if rows else stub_count))
    data_col_count = max(0, col_count - stub_count)
    header_rows = [r.get("cells") or [] for r in rows if r.get("is_header")]

    col_headers: list[str] = []
    for c_idx in range(stub_count, col_count):
        parts = []
        for hr in header_rows:
            val = re.sub(r"\s+", " ", str(hr[c_idx] if c_idx < len(hr) else "")).strip()
            if val and (not parts or parts[-1] != val):
                parts.append(val)
        col_headers.append(" / ".join(parts) or f"列 {c_idx}")

    aligned: list[dict[str, Any]] = []
    if len(col_vars) == data_col_count:
        for hdr, cv in zip(col_headers, col_vars):
            aligned.append(_format_col_card(hdr, cv))
        return aligned

    if len(col_vars) == 1 and data_col_count > 1:
        primary_cv = col_vars[0]
        for hdr in col_headers:
            if re.search(r"\b(?:overall|total|all\s+subjects|combined)\b|合计|总计", hdr, re.I):
                short_total = (total_rule[:42] + "…") if len(total_rule) > 44 else total_rule
                aligned.append({
                    "header": hdr,
                    "label": hdr,
                    "var_ref": "全体合并",
                    "dataset": str(primary_cv.get("dataset") or ""),
                    "variable": "",
                    "usage": total_rule,
                    "summary": short_total or "合并所有治疗组",
                })
            else:
                aligned.append(_format_col_card(hdr, primary_cv))
        return aligned

    # Fuzzy match by label substring when column_variables count differs from Shell columns
    for idx, hdr in enumerate(col_headers):
        hdr_cf = _normalize_row_label(hdr)
        matched = None
        for cv in col_vars:
            lbl = _normalize_row_label(cv.get("label") or "")
            if lbl and lbl in hdr_cf:
                matched = cv
                break
        if matched is None and idx < len(col_vars):
            matched = col_vars[idx]
        aligned.append(_format_col_card(hdr, matched or {}))
    return aligned


def _format_col_card(header: str, cv: dict) -> dict[str, Any]:
    ds = str(cv.get("dataset") or "").strip()
    var = str(cv.get("variable") or "").strip()
    usage = str(cv.get("usage") or "").strip()
    label = str(cv.get("label") or "").strip()
    var_ref = f"{ds}.{var}" if ds and var else (var or ds)
    return {
        "header": header,
        "label": label or header,
        "var_ref": var_ref,
        "dataset": ds,
        "variable": var,
        "usage": usage,
        "summary": usage or var_ref or "未单独指定",
    }


def _classify_row(
    label_raw: str,
    shell_cells: list[str],
    stub_count: int,
    rd: dict | None,
    *,
    dynamic_labels: set[str],
    conditional_labels: set[str],
    required_set: set[str],
    aliases: set[str],
) -> dict[str, Any]:
    norm = _normalize_row_label(label_raw)
    has_values = any(label_text(c).strip() for c in shell_cells[stub_count:])
    row_kind = (rd or {}).get("row_kind") or ""
    variables = list((rd or {}).get("variables") or [])
    cond_node = (rd or {}).get("condition")
    cond_human = human_condition(cond_node)
    is_dynamic = any(_is_shell_placeholder_label(v) for v in aliases) or bool(aliases & dynamic_labels)
    is_conditional = bool(aliases & conditional_labels)
    is_required = bool(aliases & required_set)

    if not norm and not has_values:
        kind, badge, css = "spacer", "", "spacer"
    elif is_conditional:
        kind, badge, css = "conditional", "条件显示", "cond"
    elif is_dynamic:
        kind, badge, css = "data_driven", "动态展开", "dynamic"
    elif row_kind == "total" or (norm.startswith("subjects with") or norm == "total"):
        kind, badge, css = "total", "汇总/合计", "total"
    elif row_kind == "stat" or norm in _STAT_LABELS:
        kind, badge, css = "stat", "统计指标", "stat"
    elif row_kind == "note":
        kind, badge, css = "note", "注释行", "note"
    elif row_kind == "header" or not has_values:
        kind, badge, css = "header", "分组标题", "header"
    else:
        kind, badge, css = "category", "固定分类", "fixed"

    # Compose human explanation for this row
    if kind == "spacer":
        explanation = ""
    elif is_conditional:
        explanation = f"满足条件时才展示：{cond_human or '见编程说明 / 缺失值规则'}"
    elif is_dynamic:
        var_str = "、".join(variables) if variables else "数据实际值"
        explanation = f"按 {var_str} 动态展开实际项" + (f"（筛选：{cond_human}）" if cond_human else "")
    elif cond_human:
        explanation = cond_human
    elif kind == "stat":
        var_str = "、".join(variables) if variables else ""
        explanation = f"计算 {label_raw.strip()}" + (f"（变量：{var_str}）" if var_str else "")
    elif kind == "header":
        explanation = "分组标题行（无数值列）"
    else:
        explanation = "按表级统计方法计算"

    return {
        "label": label_raw,
        "cells": shell_cells,
        "kind": kind,
        "badge": badge,
        "css": css,
        "is_required": is_required,
        "variables": variables,
        "explanation": explanation,
        "matched_definition": rd is not None,
    }


def _build_annotated_rows(shell: dict, annotation: dict, data: dict) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Align Shell body rows 1-to-1 with row_definitions, returning (annotated_rows, extra_row_defs)."""
    display = annotation.get("display") or {}
    displayed = shell_for_display(shell, display)
    table = displayed.get("table") or {}
    indexed = {row["row_index"]: row for row in shell_rows_with_ids(displayed)}
    original = {row["row_index"]: row["row_label"] for row in shell_rows_with_ids(shell)} if displayed is not shell else {}
    stub_count = max(1, int(table.get("row_label_columns") or 1))
    body = [(i, r) for i, r in enumerate(table.get("rows") or []) if not r.get("is_header")]
    stubs = [[label_text(c) for c in (r.get("cells") or [])[:stub_count]] for _, r in body]
    _, composites = _multi_stub_entries(stubs)
    row_defs = list(data.get("row_definitions") or [])
    required_set = {_normalize_row_label(x) for x in display.get("required_row_labels") or []}
    raw_shell_labels = [_normalize_row_label(c) for row in stubs for c in row if c.strip()]
    dynamic_labels = _dynamic_annotation_labels(annotation, required_set)
    conditional_labels = _conditional_shell_labels(shell, annotation, raw_shell_labels, required_set)

    # Use the frozen row index (including headers and spacers). Only legacy
    # definitions without IDs may be consumed by label, in occurrence order.
    by_id = {}
    queues: dict[str, list[tuple[int, dict]]] = {}
    for idx, rd in enumerate(row_defs):
        if not isinstance(rd, dict):
            continue
        if rd.get("row_id"):
            by_id[rd["row_id"]] = (idx, rd)
        else:
            key = _normalize_row_label(rd.get("row_label") or "")
            queues.setdefault(key, []).append((idx, rd))

    used_indices: set[int] = set()
    annotated: list[dict[str, Any]] = []
    for (idx, r), stub, composite in zip(body, stubs, composites):
        cells = list(r.get("cells") or [])
        parts = [c for c in stub if c.strip()]
        leaf = parts[-1] if parts else ""
        index = r.get("index", idx)
        row = indexed.get(index, {})
        label = row.get("row_label", "") if stub_count > 1 else leaf
        original_label = original.get(index, "")
        match = by_id.get(row.get("row_id"))
        if not match:
            for key in map(_normalize_row_label, (label, original_label, leaf)):
                if key and queues.get(key):
                    match = queues[key].pop(0)
                    break
        if match:
            used_indices.add(match[0])
        entry = _classify_row(
            leaf, cells, stub_count, match[1] if match else None,
            dynamic_labels=dynamic_labels,
            conditional_labels=conditional_labels,
            required_set=required_set,
            aliases=set(map(_normalize_row_label, parts)) | set(composite),
        )
        entry["label"] = label
        entry["indent_level"] = row.get("indent_level", 0)
        annotated.append(entry)

    # Any row_definitions not matching a literal Shell row (e.g. concrete Visits replacing "Visit 1")
    extras: list[dict[str, Any]] = []
    for idx, rd in enumerate(row_defs):
        if idx in used_indices or not isinstance(rd, dict):
            continue
        lbl = str(rd.get("row_label") or "").strip()
        if not lbl:
            continue
        extras.append({
            "label": lbl,
            "row_kind": rd.get("row_kind") or "",
            "variables": list(rd.get("variables") or []),
            "explanation": human_condition(rd.get("condition")) or "补充定义行",
            "is_required": _normalize_row_label(lbl) in required_set,
        })
    return annotated, extras


def _dedup_register(registry: dict[str, dict], ordered: list[dict], sig: str, factory) -> dict:
    if sig not in registry:
        entry = factory(len(ordered) + 1)
        registry[sig] = entry
        ordered.append(entry)
    return registry[sig]


def build_study_ars_bundle(study_id: str, tasks: list[dict]) -> dict[str, Any]:
    """Project all annotated tasks in a study into CDISC ARS v1.0 ReportingEvent + human review views."""
    as_reg: dict[str, dict] = {}
    as_list: list[dict] = []
    as_tables: dict[str, list[dict]] = {}

    ds_reg: dict[str, dict] = {}
    ds_list: list[dict] = []
    ds_tables: dict[str, list[dict]] = {}

    gf_reg: dict[str, dict] = {}
    gf_list: list[dict] = []
    gf_tables: dict[str, list[dict]] = {}

    meth_reg: dict[str, dict] = {}
    meth_list: list[dict] = []
    meth_tables: dict[str, list[dict]] = {}

    ars_analyses: list[dict] = []
    ars_outputs: list[dict] = []
    toc_items: list[dict] = []
    table_views: dict[str, dict] = {}
    per_table_ars: dict[str, dict] = {}

    for order_idx, task in enumerate(tasks, start=1):
        annotation = task.get("spec")
        if not isinstance(annotation, dict):
            continue
        payload = task.get("payload") or {}
        shell = payload.get("shell") or {}
        tid = str(task.get("id") or f"T{order_idx:02d}")
        tnum = str(payload.get("number") or tid)
        has_schemas = all(ds in (payload.get("schemas") or {}) for ds in (annotation.get("analysis") or {}).get("datasets", []))
        data = {**(review_fields(annotation, payload) if has_schemas else {}), **annotation}
        analysis = annotation.get("analysis") or {}
        display = annotation.get("display") or {}
        title = str(display.get("title") or (shell.get("title") or {}).get("text") or tnum)
        table_ref = {"id": tid, "number": tnum, "title": title}

        # 1. AnalysisSet (Population)
        pop = analysis.get("population") or {}
        pop_ds = str(pop.get("dataset") or "ADSL")
        pop_var = str(pop.get("variable") or "")
        pop_vals = [str(v) for v in (pop.get("values") or [])]
        pop_desc = str(pop.get("description") or "").strip() or (f"{pop_ds}.{pop_var}" if pop_var else "All Subjects")
        pop_cond = (
            {"op": "in" if len(pop_vals) > 1 else "eq", "variable": pop_var,
             **({"values": pop_vals} if len(pop_vals) > 1 else {"value": pop_vals[0]})}
            if pop_var and pop_vals else ({"op": "not_missing", "variable": pop_var} if pop_var else None)
        )
        pop_human = human_condition(pop_cond, dataset=pop_ds) if pop_cond else pop_desc
        as_sig = canonical({"ds": pop_ds, "var": pop_var, "vals": sorted(pop_vals), "desc": pop_desc.casefold()})
        as_obj = _dedup_register(as_reg, as_list, as_sig, lambda n: {
            "id": f"AS_{n:02d}_{_slug(pop_var or pop_desc, 'POP')}",
            "name": pop_desc,
            "label": f"{pop_desc}（{pop_human}）" if pop_human and pop_human != pop_desc else pop_desc,
            "level": 1,
            "order": n,
            **({"condition": _dsl_to_where_clause(pop_cond, dataset=pop_ds, variable=pop_var)["condition"]}
               if pop_cond else {}),
            "_human": pop_human,
            "_dataset": pop_ds,
            "_variable": pop_var,
            "_values": pop_vals,
        })
        as_tables.setdefault(as_obj["id"], []).append(table_ref)

        # 2. DataSubsets (non-population filter_variables)
        task_subset_objs: list[dict] = []
        for f_idx, flt in enumerate(data.get("filter_variables") or [], start=1):
            if not isinstance(flt, dict):
                continue
            f_ds = str(flt.get("dataset") or (analysis.get("datasets") or ["ADSL"])[0])
            f_var = str(flt.get("variable") or "")
            f_cond = flt.get("condition")
            # Skip duplicate of the AnalysisSet population filter
            if (pop_var and f_ds.upper() == pop_ds.upper() and f_var.upper() == pop_var.upper()
                    and isinstance(f_cond, dict) and str(f_cond.get("variable") or f_var).upper() == pop_var.upper()):
                op = f_cond.get("op")
                values = [f_cond.get("value")] if op == "eq" else f_cond.get("values", []) if op == "in" else []
                if (pop_vals and set(map(str, values)) == set(pop_vals)) or (not pop_vals and op == "not_missing"):
                    continue
            f_reason = str(flt.get("usage") or flt.get("reason") or "").strip()
            f_human = human_condition(f_cond, dataset=f_ds) if f_cond else (f"{f_ds}.{f_var}" if f_var else f_reason)
            wc = _dsl_to_where_clause(f_cond or f_reason, dataset=f_ds, variable=f_var)
            ds_sig = canonical({"ds": f_ds, "var": f_var, "wc": wc})
            ds_obj = _dedup_register(ds_reg, ds_list, ds_sig, lambda n, _ds=f_ds, _v=f_var, _r=f_reason, _h=f_human, _wc=wc: {
                "id": f"DS_{n:02d}_{_slug(f'{_ds}_{_v}', 'SUB')}",
                "name": _r or _h or f"{_ds}.{_v}",
                "label": f"{_r}（{_h}）" if _r and _h and _r != _h else (_h or _r),
                "level": 1,
                "order": n,
                **({k: v for k, v in _wc.items() if k in ("condition", "compoundExpression", "description")}),
                "_human": _h,
                "_dataset": _ds,
                "_variable": _v,
                "_reason": _r,
            })
            task_subset_objs.append(ds_obj)
            ds_tables.setdefault(ds_obj["id"], []).append(table_ref)

        # 3. Column GroupingFactor (Treatment / Column groups)
        col_vars = list(data.get("column_variables") or [])
        trt = analysis.get("treatment") or {}
        trt_ds = str(trt.get("dataset") or (analysis.get("datasets") or ["ADSL"])[0])
        trt_var = str(trt.get("variable") or (col_vars[0].get("variable") if col_vars else "TRT01P"))
        selection = (trt.get("selection") or {}).get("display_labels") or {}
        grouped_levels = {}
        if selection:
            for value, label in selection.items():
                grouped_levels.setdefault(label, []).append(value)
        else:
            schema = (payload.get("schemas") or {}).get(trt_ds, {})
            field = next((v for v in schema.get("variables", []) if v["name"] == trt_var), {})
            profile = field.get("profile") or {}
            if not profile.get("values_omitted"):
                from .treatment import _map_levels_to_shell_groups, _non_total_shell_groups

                levels = [str(level) for level in profile.get("levels", []) if level != "<MISSING>"]
                mapping = _map_levels_to_shell_groups(levels, _non_total_shell_groups(shell))
                for level in levels:
                    label = (mapping or {}).get(level, level)
                    grouped_levels.setdefault(label, []).append(level)
        col_groups = []
        for g_idx, (g_lbl, levels) in enumerate(grouped_levels.items(), start=1):
            col_groups.append({
                "id": f"GRP_{g_idx:02d}_{_slug(g_lbl, 'G')}",
                "name": g_lbl,
                "label": g_lbl,
                "level": 1,
                "order": g_idx,
                "condition": {
                    "dataset": trt_ds,
                    "variable": trt_var,
                    "comparator": "EQ" if len(levels) == 1 else "IN",
                    "value": levels,
                },
            })
        col_labels_summary = " | ".join(g["name"] for g in col_groups) or trt_var
        gf_col_sig = canonical({"var": trt_var, "ds": trt_ds, "groups": grouped_levels})
        gf_col = _dedup_register(gf_reg, gf_list, gf_col_sig, lambda n: {
            "id": f"GF_COL_{n:02d}_{_slug(trt_var, 'TRT')}",
            "name": f"Columns by {trt_var}",
            "label": col_labels_summary,
            "groupingVariable": trt_var,
            "dataDriven": not col_groups,
            **({"groups": col_groups} if col_groups else {}),
            "_axis": "column",
            "_dataset": trt_ds,
            "_summary": col_labels_summary,
        })
        gf_tables.setdefault(gf_col["id"], []).append(table_ref)

        # 4. Row GroupingFactor(s) (fixed or dataDriven)
        annotated_rows, extra_row_defs = _build_annotated_rows(shell, annotation, data)
        row_grouping_refs: list[dict] = []
        dynamic_row_vars = []
        for ar in annotated_rows:
            if ar["kind"] == "data_driven":
                for v in ar["variables"]:
                    if v and v not in dynamic_row_vars:
                        dynamic_row_vars.append(v)
        for dv in dynamic_row_vars:
            primary_ds = next((d for d in (analysis.get("datasets") or []) if d != "ADSL"), pop_ds)
            gf_r_sig = canonical({"axis": "row_dynamic", "ds": primary_ds, "var": dv})
            gf_r = _dedup_register(gf_reg, gf_list, gf_r_sig, lambda n, _ds=primary_ds, _v=dv: {
                "id": f"GF_ROW_{n:02d}_{_slug(_v, 'ROW')}",
                "name": f"Dynamic rows by {_ds}.{_v}",
                "label": f"按 {_ds}.{_v} 数据驱动动态展开",
                "groupingVariable": _v,
                "dataDriven": True,
                "_axis": "row",
                "_dataset": _ds,
                "_summary": f"动态展开：{_ds}.{_v}",
            })
            gf_tables.setdefault(gf_r["id"], []).append(table_ref)
            row_grouping_refs.append(gf_r)

        # 5. AnalysisMethod + Operations
        m_prof = _infer_method_profile(shell, analysis)
        meth_obj = _dedup_register(meth_reg, meth_list, m_prof["key"], lambda n: {
            "id": m_prof["key"],
            "name": m_prof["name"],
            "label": m_prof["badge"],
            "description": m_prof["summary"],
            "operations": m_prof["operations"],
            "_badge": m_prof["badge"],
            "_summary": m_prof["summary"],
        })
        meth_tables.setdefault(meth_obj["id"], []).append(table_ref)

        # 6. ARS Analysis object
        primary_ds = next((d for d in (analysis.get("datasets") or []) if d != "ADSL"), pop_ds)
        primary_var = dynamic_row_vars[0] if dynamic_row_vars else str(analysis.get("subject_key") or "USUBJID")
        ordered_groupings = [{"order": 1, "groupingId": gf_col["id"], "resultsByGroup": True}]
        for r_ord, gf_r in enumerate(row_grouping_refs, start=2):
            ordered_groupings.append({"order": r_ord, "groupingId": gf_r["id"], "resultsByGroup": True})

        analysis_id = f"AN_{_slug(tid)}"
        purpose_term = "SAFETY" if str(annotation.get("family") or "").lower() == "safety" else "CHARACTERIZATION"
        ars_analysis = {
            "id": analysis_id,
            "version": ARS_STANDARD_VERSION,
            "name": f"{tnum} {title}",
            "label": title,
            "description": str(analysis.get("methods") or "").strip(),
            "reason": {"controlledTerm": "SPECIFIED IN SAP"},
            "purpose": {"controlledTerm": purpose_term},
            "dataset": primary_ds,
            "variable": primary_var,
            "analysisSetId": as_obj["id"],
            **({"dataSubsetId": task_subset_objs[0]["id"]} if len(task_subset_objs) == 1 else {}),
            **({"dataSubsets": [s["id"] for s in task_subset_objs]} if len(task_subset_objs) > 1 else {}),
            "orderedGroupings": ordered_groupings,
            "methodId": meth_obj["id"],
            "results": [],
        }
        ars_analyses.append(ars_analysis)

        # 7. ARS Output + OutputDisplay
        output_id = f"OUT_{_slug(tid)}"
        display_sections = [
            {
                "sectionType": "Title",
                "orderedSubSections": [{"order": 1, "subSection": {"id": f"SS_{_slug(tid)}_TITLE", "text": title}}],
            },
            {
                "sectionType": "Rowlabel",
                "orderedSubSections": [
                    {
                        "order": r_i,
                        "subSection": {
                            "id": f"SS_{_slug(tid)}_R{r_i:02d}",
                            "text": ar["label"].strip() or "(blank)",
                        },
                    }
                    for r_i, ar in enumerate(annotated_rows, start=1)
                    if ar["label"].strip()
                ],
            },
            {
                "sectionType": "Footnote",
                "orderedSubSections": [
                    {"order": f_i, "subSection": {"id": f"SS_{_slug(tid)}_FN{f_i:02d}", "text": str(fn)}}
                    for f_i, fn in enumerate(display.get("footnotes") or [], start=1)
                ],
            },
        ]
        if shell.get("programming_note"):
            display_sections.append({
                "sectionType": "Legend",
                "orderedSubSections": [{
                    "order": 1,
                    "subSection": {"id": f"SS_{_slug(tid)}_PN", "text": f"Programming Note: {shell['programming_note']}"},
                }],
            })
        ars_output = {
            "id": output_id,
            "version": ARS_STANDARD_VERSION,
            "name": f"{output_kind(shell)} {tnum}",
            "label": title,
            "categoryIds": [str(annotation.get("family") or "General")],
            "fileSpecifications": [
                {"name": f"{tid}.pdf", "fileType": {"controlledTerm": "PDF"}},
                {"name": f"{tid}.xpt", "fileType": {"controlledTerm": "XPT"}},
            ],
            "displays": [
                {
                    "order": 1,
                    "display": {
                        "id": f"DISP_{_slug(tid)}",
                        "name": f"{output_kind(shell)} {tnum}",
                        "displayTitle": title,
                        "displaySections": display_sections,
                    },
                }
            ],
        }
        ars_outputs.append(ars_output)
        toc_items.append({
            "name": f"{output_kind(shell)} {tnum} - {title}",
            "order": order_idx,
            "level": 1,
            "outputId": output_id,
            "analysisId": analysis_id,
        })

        # Per-table standalone ReportingEvent JSON (clean subset for single-table export/QC)
        table_gfs = [gf_col, *row_grouping_refs]
        per_table_ars[tid] = _strip_private({
            "id": f"RE_{_slug(study_id, 'STUDY')}_{_slug(tid)}",
            "name": f"{study_id} · {output_kind(shell)} {tnum}",
            "version": ARS_STANDARD_VERSION,
            "referenceDocuments": [
                {"id": "DOC_SHELL", "name": str(shell.get("source_document") or "shell.docx")},
                {"id": "DOC_SPEC", "name": f"shell_annotation:{tid}"},
            ],
            "mainListOfContents": {"name": f"{output_kind(shell)} {tnum}", "contentsList": {"listItems": [toc_items[-1]]}},
            "analysisSets": [as_obj],
            "dataSubsets": task_subset_objs,
            "analysisGroupings": table_gfs,
            "methods": [meth_obj],
            "analyses": [ars_analysis],
            "outputs": [ars_output],
        })

        # 8. Human-readable Annotated Shell View Model for review_page.py (Plan A)
        table_views[tid] = {
            "ars_ids": {
                "analysis_id": analysis_id,
                "output_id": output_id,
                "analysis_set_id": as_obj["id"],
                "data_subset_ids": [s["id"] for s in task_subset_objs],
                "column_grouping_id": gf_col["id"],
                "row_grouping_ids": [g["id"] for g in row_grouping_refs],
                "method_id": meth_obj["id"],
            },
            "population": {
                "id": as_obj["id"],
                "name": pop_desc,
                "rule": pop_human,
                "shared_count": len(as_tables.get(as_obj["id"], [])),
            },
            "subsets": [
                {"id": s["id"], "name": s["name"], "rule": s["_human"], "reason": s["_reason"]}
                for s in task_subset_objs
            ],
            "method": {
                "id": meth_obj["id"],
                "badge": meth_obj["_badge"],
                "summary": meth_obj["_summary"],
                "detail": str(analysis.get("methods") or "").strip(),
                "operations": [op["label"] for op in meth_obj["operations"]],
            },
            "counting": {
                "subject_key": str(data.get("counting_method", {}).get("subject_key") or analysis.get("subject_key") or "USUBJID"),
                "numerator": str(data.get("counting_method", {}).get("numerator") or analysis.get("count_unit") or ""),
                "denominator": str(data.get("counting_method", {}).get("denominator") or analysis.get("denominator") or ""),
                "overall": str(data.get("counting_method", {}).get("overall") or analysis.get("total_rule") or ""),
                "missing_rule": str(analysis.get("missing_rule") or ""),
            },
            "guardrails": {
                "check_subject_counts": bool(display.get("check_subject_counts")),
                "check_group_totals": bool(display.get("check_group_totals")),
                "allow_all_zero": bool(display.get("allow_all_zero")),
                "orientation": str(display.get("orientation") or "landscape"),
            },
            "datasets": [
                {
                    "name": str(sd.get("sas_member") or ""),
                    "file": str(sd.get("file_name") or ""),
                    "role": str(sd.get("role") or ""),
                }
                for sd in (data.get("source_datasets") or [])
            ],
            "annotated_columns": _column_annotations_for_shell(shell, col_vars, total_rule=str(analysis.get("total_rule") or "")),
            "annotated_rows": annotated_rows,
            "extra_row_definitions": extra_row_defs,
            "footnotes": list(display.get("footnotes") or []),
            "programming_note": str(shell.get("programming_note") or "").strip(),
        }

    # Update shared_count after all tasks are scanned
    for tid, view in table_views.items():
        as_id = view["population"]["id"]
        view["population"]["shared_count"] = len(as_tables.get(as_id, []))

    reporting_event = _strip_private({
        "id": f"RE_{_slug(study_id, 'STUDY')}",
        "name": study_id,
        "version": ARS_STANDARD_VERSION,
        "mainListOfContents": {
            "name": "Study TFL Analysis & Output Plan",
            "contentsList": {"listItems": toc_items},
        },
        "analysisSets": as_list,
        "dataSubsets": ds_list,
        "analysisGroupings": gf_list,
        "methods": meth_list,
        "analyses": ars_analyses,
        "outputs": ars_outputs,
    })

    study_summary = {
        "study_id": study_id,
        "ars_version": ARS_STANDARD_VERSION,
        "table_count": len(ars_outputs),
        "ars_sha256": digest(reporting_event),
        "analysis_sets": [
            {
                "id": item["id"], "name": item["name"], "rule": item["_human"],
                "tables": as_tables.get(item["id"], []),
            }
            for item in as_list
        ],
        "data_subsets": [
            {
                "id": item["id"], "name": item["name"], "rule": item["_human"],
                "tables": ds_tables.get(item["id"], []),
            }
            for item in ds_list
        ],
        "column_groupings": [
            {
                "id": item["id"], "name": item["name"], "summary": item["_summary"],
                "tables": gf_tables.get(item["id"], []),
            }
            for item in gf_list if item.get("_axis") == "column"
        ],
        "methods": [
            {
                "id": item["id"], "badge": item["_badge"], "summary": item["_summary"],
                "tables": meth_tables.get(item["id"], []),
            }
            for item in meth_list
        ],
    }

    return {
        "reporting_event": reporting_event,
        "per_table_ars": per_table_ars,
        "study_summary": study_summary,
        "table_views": table_views,
    }


def _strip_private(value: Any) -> Any:
    """Remove internal '_' helper keys so exported JSON strictly conforms to CDISC ARS v1.0 keys."""
    if isinstance(value, list):
        return [_strip_private(item) for item in value]
    if isinstance(value, dict):
        return {k: _strip_private(v) for k, v in value.items() if not str(k).startswith("_")}
    return value
