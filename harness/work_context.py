"""Scenario-specific task package projections for multi-agent context efficiency.

Supported ``detail`` modes for ``get-task``:
- ``annotation``: Focused view for authoring ``shell_annotation`` — Shell rows with stable ``row_id``,
  headers/footnotes, tracker, compact variable index, targeted ``variables=[...]`` Define-XML expansion,
  ``treatment_context``, and ``row_draft`` token/progress.
- ``repair``: Focused view for fixing R or SAS execution/check failures — language-specific failure
  stage, diagnostics, draft path, contract, approved annotation, and compact Shell column/footnote cues.
- ``summary``: Balanced compact view retaining all variables, Define business fields, and Shell rows.
- ``full``: Complete raw task package including full Shell matrix, full Define, and templates.
"""
from __future__ import annotations

from typing import Any

from .common import HarnessError
from .materials import tracker_footnotes
from .reused.character_filters import ANNOTATION_RULE
from .row_definitions import get_row_draft_state, shell_rows_with_ids
from .treatment import build_treatment_context


VALID_DETAILS = ("annotation", "repair", "summary", "full")


def _compact_define_variable(variable: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value for key, value in variable.items()
        if key == "name" or (value not in (None, "", [], {}) and key not in {"oid", "mandatory"})
    }


def _shell_layout_cues(table: dict[str, Any]) -> dict[str, Any]:
    header_rows = int(table.get("header_rows") or 1)
    col_count = int(table.get("column_count") or 0)
    header_spans = [
        s for s in (table.get("header_spans") or [])
        if int(s.get("colspan") or 1) > 1 or int(s.get("rowspan") or 1) > 1
    ]
    has_multilevel = bool(header_rows >= 2 and (header_spans or col_count >= 8))
    if not has_multilevel and header_rows >= 2:
        hdr_cells = [r.get("cells") or [] for r in (table.get("rows") or []) if r.get("is_header")]
        stub_count = max(1, int(table.get("row_label_columns") or 1))
        for hr in hdr_cells[:-1]:
            non_empty = [" ".join(str(c).split()) for c in hr[stub_count:] if str(c).strip()]
            if len(non_empty) >= 2 and len(set(non_empty)) < len(non_empty):
                has_multilevel = True
                break
    has_indent = any(
        int(r.get("indent_level") or 0) > 0
        or (
            not r.get("is_header")
            and bool((r.get("cells") or [""])[0])
            and str((r.get("cells") or [""])[0]).startswith(" ")
        )
        for r in (table.get("rows") or [])
        if not r.get("is_header")
    )
    return {
        "has_multilevel_headers": has_multilevel,
        "has_stub_indentation": has_indent,
        "recommended_pdf_mode": "report_spec",
        **({"merged_header_spans": header_spans} if header_spans else {}),
    }


def _annotation_projection(
    package: dict[str, Any],
    *,
    project,
    task_record: dict[str, Any],
    variables: list[str] | None = None,
) -> dict[str, Any]:
    payload = package["task"]
    shell = payload["shell"]
    table = shell["table"]
    row_draft = get_row_draft_state(project, task_record)
    prior_spec = (task_record.get("prior_spec") or {}).get("spec") if isinstance(task_record.get("prior_spec"), dict) else None
    treatment_ctx = build_treatment_context(payload, prior_spec=prior_spec, current_spec=task_record.get("spec"))

    # Compact variable index per dataset (name, label, type, and compact levels if small)
    variables_index: dict[str, list[dict[str, Any]]] = {}
    analysis_catalogs: dict[str, Any] = {}
    for ds_name, schema in (payload.get("schemas") or {}).items():
        if schema.get("analysis_catalog"):
            analysis_catalogs[ds_name] = schema["analysis_catalog"]
        var_list = []
        for field in schema.get("variables") or []:
            item: dict[str, Any] = {"name": field["name"]}
            if field.get("label"):
                item["label"] = field["label"]
            if field.get("type"):
                item["type"] = field["type"]
            profile = field.get("profile")
            if isinstance(profile, dict):
                if profile.get("values_omitted"):
                    item["distinct_count"] = profile.get("distinct_count")
                elif profile.get("levels"):
                    item["levels"] = profile["levels"]
            var_list.append(item)
        variables_index[ds_name] = var_list

    # Targeted Define-XML expansion when caller passes variables=[...]
    requested_vars: set[str] | None = None
    if variables is not None:
        if not isinstance(variables, list) or any(not isinstance(v, str) or not v.strip() for v in variables):
            raise HarnessError("INVALID_REQUEST", "variables 必须是非空变量名字符串数组。")
        requested_vars = {v.strip().upper() for v in variables}

    define_lookup: dict[str, list[dict[str, Any]]] = {}
    if requested_vars:
        for ds in (payload.get("define") or {}).get("datasets") or []:
            ds_name = ds.get("name", "")
            matched = [
                _compact_define_variable(v)
                for v in ds.get("variables") or []
                if str(v.get("name", "")).upper() in requested_vars
            ]
            if matched:
                define_lookup[ds_name] = matched

    layout_cues = _shell_layout_cues(table)
    shell_view = {
        "table_number": shell.get("table_number"),
        "tfl_type": shell.get("tfl_type"),
        "raw_title": shell.get("raw_title"),
        "page_orientation": shell.get("page_orientation"),
        "title": shell.get("title"),
        "analysis_population": shell.get("analysis_population"),
        "treatment_groups": shell.get("treatment_groups"),
        "source": shell.get("source"),
        "programming_note": shell.get("programming_note"),
        "footnotes": shell.get("footnotes"),
        "table": {
            "row_count": table.get("row_count"),
            "column_count": table.get("column_count"),
            "header_rows": table.get("header_rows"),
            "row_label_columns": table.get("row_label_columns"),
            "columns": table.get("columns"),
            "header_cells": [r["cells"] for r in table.get("rows") or [] if r.get("is_header")],
            **layout_cues,
            "body_rows": row_draft["shell_rows"],
        },
    }

    tracker_view = {
        **(payload.get("tracker") or {}),
        "parsed_footnotes": tracker_footnotes(payload.get("tracker")),
    }

    result = {
        "tfl_id": package["tfl_id"],
        "state": package["state"],
        "target_languages": package.get("target_languages", []),
        "requires_revalidation": package.get("requires_revalidation", []),
        "annotation_state": package["annotation_state"],
        "snapshot": package["snapshot"],
        "pdf_orientation": package["pdf_orientation"],
        "task_detail": "annotation",
        "shell": shell_view,
        "tracker": tracker_view,
        "datasets": payload.get("datasets", []),
        "dataset_files": {ds: s.get("file") for ds, s in (payload.get("schemas") or {}).items()},
        "dataset_sas_members": {ds: s.get("sas_member") or ds for ds, s in (payload.get("schemas") or {}).items()},
        "variables_index": variables_index,
        "input_quality": {ds: s["input_quality"] for ds, s in (payload.get("schemas") or {}).items()
                          if "input_quality" in s},
        "character_filter_rule": ANNOTATION_RULE,
        "analysis_catalogs": analysis_catalogs,
        "define_variables": define_lookup,
        "treatment_context": treatment_ctx,
        "row_draft": {
            "row_draft_token": row_draft["row_draft_token"],
            "total_rows": row_draft["total_rows"],
            "drafted_count": row_draft["drafted_count"],
            "remaining_count": row_draft["remaining_count"],
            "drafted_rows": row_draft["drafted_rows"],
            "remaining_rows": row_draft["remaining_rows"],
        },
        "shell_artifacts": package["shell_artifacts"],
        "shell_annotation_archive": package["shell_annotation_archive"],
        "spec": package["spec"],
        "spec_hash": package["spec_hash"],
        "spec_review_feedback": package["spec_review_feedback"],
        "spec_approval_feedback": package["spec_approval_feedback"],
        "annotation_coding_issues": package["annotation_coding_issues"],
        "annotation_warnings": package["annotation_warnings"],
        "next_action": package["next_action"],
        "detail_available": (
            "annotation 视图专为编写/修订 shell_annotation 设计。传 variables=['VAR1',...] 可按需展开对应变量的完整 Define-XML 派生、编码与参数级元数据；"
            "可用 tfl_task(action='update_rows') 凭 row_draft_token 分批填写长表行定义；需全量 Schema/Define 时选 detail='summary' 或 'full'。"
        ),
    }
    if not package["spec"]:
        result["spec_template"] = package["spec_template"]
        result["annotation_examples"] = {
            "note": "仅示意字段结构，请按实际材料填写。动态分类应按全部符合条件的类别展开，不按示例行数截断。",
            "filter_variables": [{"dataset": "DS", "variable": "FLAG", "reason": "分析人群",
                                  "condition": {"op": "eq", "variable": "FLAG", "value": "Y"}}],
            "sources": [{"field": "population", "source": "SHELL", "location": "段落位置", "quote": "原文"}],
            "record_check_example": {"cohort": "eligible", "variables": ["SUBJID", "SEQ"], "columns": [1, 3],
                                     "carry": [1], "detail_column": 3},
            "analysis.input_variables": {"ADSL": ["USUBJID", "SAFFL", "TRT01A", "AGE"]},
            "analysis.qc_rules": {"cohorts": {"eligible": {"dataset": "DS", "filters": {"FLAG": ["Y"]}}},
                                  "categories": [{"cohort": "eligible", "variable": "CATEGORY", "stub": 1}]},
        }
    if "previous_shell_annotation" in package:
        result["previous_shell_annotation"] = package["previous_shell_annotation"]
    if "supplemental_evidence" in package:
        result["supplemental_evidence"] = package["supplemental_evidence"]
    return result


def _repair_projection(
    package: dict[str, Any],
    *,
    language: str | None = None,
) -> dict[str, Any]:
    lang = language
    if lang is None:
        latest = package.get("latest_feedback") or {}
        lang = latest.get("language") or "r"
    if lang not in ("r", "sas"):
        raise HarnessError("LANGUAGE_INVALID", "detail='repair' 的 language 必须为 r 或 sas。")

    from .specs import shell_for_display
    shell = shell_for_display(package["task"]["shell"], (package.get("spec") or {}).get("display") or {})
    table = shell["table"]
    lang_feedback = (package.get("feedback_by_language") or {}).get(lang)
    lang_status = (package.get("languages") or {}).get(lang, {})

    return {
        "tfl_id": package["tfl_id"],
        "state": package["state"],
        "target_languages": package.get("target_languages", []),
        "requires_revalidation": package.get("requires_revalidation", []),
        "annotation_state": package["annotation_state"],
        "snapshot": package["snapshot"],
        "pdf_orientation": package["pdf_orientation"],
        "task_detail": "repair",
        "language": lang,
        "spec_hash": package["spec_hash"],
        "spec": package["spec"],
        "draft_program_path": package["draft_sas_program_path"] if lang == "sas" else package["draft_program_path"],
        "contract": package["sas_contract"] if lang == "sas" else package["r_contract"],
        "language_status": lang_status,
        "latest_feedback": lang_feedback,
        "dataset_files": {ds: s.get("file") for ds, s in (package["task"].get("schemas") or {}).items()},
        "dataset_sas_members": {ds: s.get("sas_member") or ds for ds, s in (package["task"].get("schemas") or {}).items()},
        "shell_layout": {
            "table_number": shell.get("table_number"),
            "title": shell.get("title"),
            "column_count": table.get("column_count"),
            "header_rows": table.get("header_rows"),
            "row_label_columns": table.get("row_label_columns"),
            "columns": table.get("columns"),
            "header_cells": [r["cells"] for r in table.get("rows") or [] if r.get("is_header")],
            "body_rows": [{"row_id": r["row_id"], "label": r["raw_row_label"],
                           "raw_row_labels": r["raw_row_labels"], "cells": r["cell_patterns"]}
                          for r in shell_rows_with_ids(shell)],
            **_shell_layout_cues(table),
            "footnotes": shell.get("footnotes"),
        },
        "annotation_coding_issues": package["annotation_coding_issues"],
        "annotation_warnings": package["annotation_warnings"],
        "next_action": (lang_feedback.get("next_action") if lang_feedback and lang_feedback.get("failure_stage") == "approved_rules"
                        else "当前语言额度已用完，停止并报告该项，继续其他可执行任务。" if lang_status.get("remaining_attempts") == 0
                        and not lang_status.get("validated_attempt") else
                        (lang_feedback or {}).get("next_action", "根据本语言反馈修复草稿。")
                        if lang_status.get("latest_status") == "AUTO_CHECK_FAILED"
                        else package["next_action"]),
        "detail_available": (
            f"repair 视图聚焦 {lang.upper()} 程序的最近失败阶段、诊断与契约，省去完整 Define 与原始矩阵。"
            "需查具体子报告可调用 tfl_status(tfl_id=..., attempt_id=..., report_id=...)；需改标注逻辑时先切回 detail='annotation'。"
        ),
    }


def project_task_package(
    package: dict[str, Any],
    detail: str,
    *,
    project,
    task_record: dict[str, Any],
    variables: list[str] | None = None,
    language: str | None = None,
    summarize_fn=None,
) -> dict[str, Any]:
    """Project a full task package into ``annotation``, ``repair``, ``summary``, or ``full``."""
    if detail not in VALID_DETAILS:
        raise HarnessError("DETAIL_INVALID", f"get-task 的 detail 必须为 {' / '.join(VALID_DETAILS)}。")
    if detail == "annotation":
        return _annotation_projection(package, project=project, task_record=task_record, variables=variables)
    if detail == "repair":
        return _repair_projection(package, language=language)

    # Enrich summary and full packages with lightweight row_draft_token & treatment_context cues
    row_draft = get_row_draft_state(project, task_record)
    prior_spec = (task_record.get("prior_spec") or {}).get("spec") if isinstance(task_record.get("prior_spec"), dict) else None
    treatment_ctx = build_treatment_context(package["task"], prior_spec=prior_spec, current_spec=task_record.get("spec"))
    package["row_draft_token"] = row_draft["row_draft_token"]
    package["row_draft_progress"] = {
        "total_rows": row_draft["total_rows"],
        "drafted_count": row_draft["drafted_count"],
        "remaining_count": row_draft["remaining_count"],
    }
    package["treatment_context"] = treatment_ctx

    if detail == "summary" and summarize_fn is not None:
        return summarize_fn(package)
    package["task_detail"] = "full"
    return package
