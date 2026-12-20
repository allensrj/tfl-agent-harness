"""Annotation JSON 的版本化结构校验（CR-07）。

校验对象：LLM 生成、人工 Web 编辑、磁盘加载的 annotation JSON 三方共用。

两层约束：
1. 结构约束（errors，一律拒绝）：必填字段、字段类型、非空约束、枚举取值、
   嵌套结构（column_variables / row_definitions / filter_variables /
   counting_method / source_datasets）。
2. 筛选条件 DSL（见 CONDITION_OPS）：
   - row_definitions[].condition 与 filter_variables[].condition 必须是
     结构化 DSL 对象，不再是完全自由文本；
   - 历史遗留的自由文本字符串：``strict_dsl=True``（LLM 新产物、Web 保存）
     视为 error；``strict_dsl=False``（加载旧文件）降级为 warning，
     保证旧 annotation 仍可加载并提示重新生成；
   - ``expr`` 是唯一逃生舱（worst 记录推导等确实无法结构化的条件），
     必须给出非空 text，且始终产生 warning 提示人工确认。

DSL 定义：
    逻辑：{"op": "and"|"or", "conditions": [<condition>, ...]}（至少 1 个）
          {"op": "not", "condition": <condition>}
    比较：{"op": "eq"|"ne"|"gt"|"ge"|"lt"|"le", "variable": "VAR", "value": <标量>}
    集合：{"op": "in"|"not_in", "variable": "VAR", "values": [<标量>, ...]}（至少 1 个）
    缺失：{"op": "missing"|"not_missing", "variable": "VAR"}
    逃生：{"op": "expr", "text": "无法结构化的推导说明"}（warning）
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import Any

SCHEMA_VERSION = "1.0"
_ROW_KINDS = {"header", "stat", "category", "total", "note"}


def coerce_json_value(value: Any, expected_type: type) -> Any:
    """Parse stringified JSON objects/arrays emitted by some tool-calling gateways."""
    if isinstance(value, str):
        text = value.strip()
        if (expected_type is dict and text.startswith("{")) or (expected_type is list and text.startswith("[")):
            try:
                parsed = json.loads(text)
            except ValueError:
                return value
            if isinstance(parsed, expected_type):
                return parsed
    return value


def sanitize_row_entry(item: Any) -> Any:
    """Normalize empty-container serialization artifacts (e.g. '' for []/null) in a row_definitions entry."""
    item = coerce_json_value(item, dict)
    if not isinstance(item, dict):
        return item
    out = dict(item)
    if "variables" in out:
        if out["variables"] in ("", None):
            out["variables"] = []
        else:
            out["variables"] = coerce_json_value(out["variables"], list)
    if "condition" in out:
        cond = out["condition"]
        if cond == "" and out.get("row_kind") in {"header", "note"}:
            out["condition"] = None
        elif isinstance(cond, str) and cond.strip().startswith("{"):
            out["condition"] = coerce_json_value(cond, dict)
    return out


def sanitize_annotation_payload(value: Any) -> Any:
    """Defensively normalize empty-container serialization bugs from upstream LLM gateways.

    Some OpenAI-compatible tool-call gateways serialize nested empty arrays ``[]`` or empty
    objects ``{}`` as empty strings ``""`` (or stringify the whole nested object). We only
    restore unambiguously empty containers (``""`` / ``None`` -> ``[]`` / ``{}``); non-empty
    values such as non-empty ``questions`` remain untouched and are strictly validated.
    """
    value = coerce_json_value(value, dict)
    if not isinstance(value, dict):
        return value
    spec = dict(value)

    # Top-level empty-allowed list fields
    if "questions" not in spec or spec["questions"] in ("", None):
        spec["questions"] = []
    else:
        spec["questions"] = coerce_json_value(spec["questions"], list)

    for list_key in ("uncertainties", "filter_variables"):
        if list_key in spec:
            if spec[list_key] in ("", None):
                spec[list_key] = []
            else:
                spec[list_key] = coerce_json_value(spec[list_key], list)
                if list_key == "filter_variables" and isinstance(spec[list_key], list):
                    sanitized_filters = []
                    for item in spec[list_key]:
                        if isinstance(item, dict) and isinstance(item.get("condition"), str):
                            cond_str = item["condition"].strip()
                            if cond_str.startswith("{"):
                                item = {**item, "condition": coerce_json_value(cond_str, dict)}
                        sanitized_filters.append(item)
                    spec[list_key] = sanitized_filters

    for list_key in ("column_variables", "source_datasets", "sources"):
        if list_key in spec and isinstance(spec[list_key], str):
            spec[list_key] = coerce_json_value(spec[list_key], list)

    if "row_definitions" in spec:
        rd = spec["row_definitions"]
        if rd in ("", None):
            spec["row_definitions"] = []
        else:
            rd = coerce_json_value(rd, list)
            if isinstance(rd, list):
                spec["row_definitions"] = [sanitize_row_entry(item) for item in rd]

    if "display" in spec:
        disp = coerce_json_value(spec["display"], dict)
        if isinstance(disp, dict):
            disp = dict(disp)
            for list_key in ("required_row_labels", "footnotes"):
                if list_key in disp:
                    if disp[list_key] in ("", None):
                        disp[list_key] = []
                    else:
                        disp[list_key] = coerce_json_value(disp[list_key], list)
            if "row_label_overrides" in disp:
                if disp["row_label_overrides"] in ("", None):
                    disp["row_label_overrides"] = {}
                else:
                    disp["row_label_overrides"] = coerce_json_value(disp["row_label_overrides"], dict)
            spec["display"] = disp

    if "analysis" in spec:
        ana = coerce_json_value(spec["analysis"], dict)
        if isinstance(ana, dict):
            ana = dict(ana)
            if isinstance(ana.get("datasets"), str):
                ana["datasets"] = coerce_json_value(ana["datasets"], list)
            pop = coerce_json_value(ana.get("population"), dict)
            if isinstance(pop, dict):
                pop = dict(pop)
                if "values" in pop:
                    if pop["values"] in ("", None):
                        pop["values"] = []
                    else:
                        pop["values"] = coerce_json_value(pop["values"], list)
                ana["population"] = pop
            trt = coerce_json_value(ana.get("treatment"), dict)
            if isinstance(trt, dict):
                trt = dict(trt)
                sel = coerce_json_value(trt.get("selection"), dict)
                if isinstance(sel, dict):
                    sel = dict(sel)
                    if "display_labels" in sel:
                        if sel["display_labels"] in ("", None):
                            sel["display_labels"] = {}
                        else:
                            sel["display_labels"] = coerce_json_value(sel["display_labels"], dict)
                    if "evidence" in sel:
                        if sel["evidence"] in ("", None):
                            sel["evidence"] = []
                        else:
                            sel["evidence"] = coerce_json_value(sel["evidence"], list)
                    trt["selection"] = sel
                ana["treatment"] = trt
            spec["analysis"] = ana

    return normalize_annotation(spec)


def normalize_annotation(value: Any) -> Any:
    """Missing optional labels are empty text, never a weakened analysis rule."""
    if isinstance(value, dict) and isinstance(value.get("column_variables"), list):
        for item in value["column_variables"]:
            if isinstance(item, dict) and item.get("label") is None:
                item["label"] = ""
    return value

_LOGICAL_OPS = {"and", "or"}
_COMPARISON_OPS = {"eq", "ne", "gt", "ge", "lt", "le"}
_SET_OPS = {"in", "not_in"}
_MISSING_OPS = {"missing", "not_missing"}
_CONDITION_OPS = _LOGICAL_OPS | _COMPARISON_OPS | _SET_OPS | _MISSING_OPS | {"not", "expr"}

_SOURCE_DATASET_ROLES = {"analysis", "supplementary"}

_MAX_DEPTH = 10  # DSL 递归深度上限，防止畸形嵌套耗尽栈


@dataclass
class AnnotationValidation:
    """校验结果：errors 非空即不可用；warnings 仅提示（不阻断）。"""

    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_scalar(value: Any) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def validate_condition(
    condition: Any,
    path: str,
    errors: list[str],
    warnings: list[str],
    *,
    strict_dsl: bool,
    depth: int = 0,
) -> None:
    """校验单个 condition 节点（递归）。"""
    if depth > _MAX_DEPTH:
        errors.append(f"{path}: condition 嵌套超过 {_MAX_DEPTH} 层")
        return
    if isinstance(condition, str):
        # 历史自由文本：strict 拒绝，非 strict 降级为 warning（兼容旧 annotation）
        message = f"{path}: condition 是自由文本字符串，应为结构化 DSL 对象"
        if strict_dsl:
            errors.append(f"{message}（请重新生成 annotation 或改写为 DSL）")
        elif condition.strip():
            warnings.append(f"{message}（旧格式，建议重新生成 annotation）")
        else:
            errors.append(f"{path}: condition 字符串不能为空")
        return
    if not isinstance(condition, dict):
        errors.append(
            f"{path}: condition 必须是 DSL 对象，实际为 {type(condition).__name__}"
        )
        return

    op = condition.get("op")
    if not _is_non_empty_str(op):
        errors.append(f"{path}: condition 缺少非空 op 字段")
        return
    if op not in _CONDITION_OPS:
        errors.append(f"{path}: 未知 op '{op}'（支持 {sorted(_CONDITION_OPS)}）")
        return

    if op in _LOGICAL_OPS:
        children = condition.get("conditions")
        if not isinstance(children, list) or not children:
            errors.append(f"{path}: op '{op}' 需要非空 conditions 数组")
            return
        for index, child in enumerate(children):
            validate_condition(
                child,
                f"{path}.conditions[{index}]",
                errors,
                warnings,
                strict_dsl=strict_dsl,
                depth=depth + 1,
            )
    elif op == "not":
        if "condition" not in condition:
            errors.append(f"{path}: op 'not' 需要 condition 字段")
            return
        validate_condition(
            condition["condition"],
            f"{path}.condition",
            errors,
            warnings,
            strict_dsl=strict_dsl,
            depth=depth + 1,
        )
    elif op in _COMPARISON_OPS:
        if not _is_non_empty_str(condition.get("variable")):
            errors.append(f"{path}: op '{op}' 需要非空 variable 字段")
        if "value" not in condition or not _is_scalar(condition["value"]):
            errors.append(f"{path}: op '{op}' 需要标量 value 字段")
    elif op in _SET_OPS:
        if not _is_non_empty_str(condition.get("variable")):
            errors.append(f"{path}: op '{op}' 需要非空 variable 字段")
        values = condition.get("values")
        if not isinstance(values, list) or not values:
            errors.append(f"{path}: op '{op}' 需要非空 values 数组")
        elif any(not _is_scalar(item) for item in values):
            errors.append(f"{path}: op '{op}' 的 values 只能是标量")
    elif op in _MISSING_OPS:
        if not _is_non_empty_str(condition.get("variable")):
            errors.append(f"{path}: op '{op}' 需要非空 variable 字段")
    elif op == "expr":
        if not _is_non_empty_str(condition.get("text")):
            errors.append(f"{path}: op 'expr' 需要非空 text 字段")
        else:
            warnings.append(
                f"{path}: 使用 expr 自由文本逃生舱（请确认该条件确实无法结构化）"
            )


def _require_fields(
    item: dict[str, Any], required: list[str], path: str, errors: list[str]
) -> None:
    for key in required:
        if not _is_non_empty_str(item.get(key)):
            errors.append(f"{path}: 缺少非空字段 {key}")


def validate_annotation(
    annotation: Any, *, strict_dsl: bool = True, fields: set[str] | None = None
) -> AnnotationValidation:
    """校验 annotation JSON 的结构与条件 DSL。

    ``strict_dsl=True``：自由文本 condition 视为 error（LLM 新产物、Web 保存）；
    ``strict_dsl=False``：自由文本 condition 降级为 warning（加载历史文件）。
    ``fields`` 限制校验范围，用于审阅旧版标注中已实际填写的字段。
    """
    result = AnnotationValidation()
    errors, warnings = result.errors, result.warnings

    if not isinstance(annotation, dict):
        errors.append(f"annotation 顶层必须是对象，实际为 {type(annotation).__name__}")
        return result

    version = annotation.get("schema_version")
    if version is not None and not _is_non_empty_str(version):
        errors.append("schema_version 必须是非空字符串")

    if fields is None or "table_summary" in fields:
        _require_fields(annotation, ["table_summary"], "annotation", errors)

    if fields is None or "column_variables" in fields:
        # ---- column_variables：必填、非空数组 ----
        column_variables = annotation.get("column_variables")
        if not isinstance(column_variables, list) or not column_variables:
            errors.append("column_variables: 必填且必须是非空数组")
        else:
            for index, item in enumerate(column_variables):
                path = f"column_variables[{index}]"
                if not isinstance(item, dict):
                    errors.append(f"{path}: 必须是对象")
                    continue
                _require_fields(item, ["variable", "dataset", "usage"], path, errors)
                if "label" in item and not isinstance(item["label"], str):
                    errors.append(f"{path}: label 必须是字符串")

    if fields is None or "row_definitions" in fields:
        # ---- row_definitions：必填、非空数组；header/note 行允许空 variables 与 condition=null ----
        row_definitions = annotation.get("row_definitions")
        if not isinstance(row_definitions, list) or not row_definitions:
            errors.append("row_definitions: 必填且必须是非空数组")
        else:
            for index, item in enumerate(row_definitions):
                path = f"row_definitions[{index}]"
                if not isinstance(item, dict):
                    errors.append(f"{path}: 必须是对象")
                    continue
                _require_fields(item, ["row_label"], path, errors)
                row_kind = item.get("row_kind")
                if row_kind is not None and (not isinstance(row_kind, str) or row_kind not in _ROW_KINDS):
                    errors.append(f"{path}: row_kind 必须是 {sorted(_ROW_KINDS)} 之一")
                structural_only = row_kind in {"header", "note"}
                variables = item.get("variables")
                if structural_only:
                    if variables is not None and (
                        not isinstance(variables, list) or any(not _is_non_empty_str(v) for v in variables)
                    ):
                        errors.append(f"{path}: variables 必须是字符串数组")
                else:
                    if not isinstance(variables, list) or not variables:
                        errors.append(f"{path}: variables 必须是非空数组")
                    elif any(not _is_non_empty_str(v) for v in variables):
                        errors.append(f"{path}: variables 元素必须是非空字符串")
                if "condition" not in item:
                    if not structural_only:
                        errors.append(f"{path}: 缺少 condition（无筛选条件时用 DSL 显式表达；纯标题行可设 row_kind='header'）")
                elif item["condition"] is None and structural_only:
                    pass
                else:
                    validate_condition(
                        item["condition"], f"{path}.condition", errors, warnings,
                        strict_dsl=strict_dsl,
                    )

    if fields is None or "filter_variables" in fields:
        # ---- filter_variables：必填数组（可为空数组）；元素结构与 condition DSL ----
        filter_variables = annotation.get("filter_variables")
        if not isinstance(filter_variables, list):
            errors.append(f"filter_variables: 必填且必须是数组（无筛选变量时用 []；实际收到 {type(filter_variables).__name__}）")
        else:
            for index, item in enumerate(filter_variables):
                path = f"filter_variables[{index}]"
                if not isinstance(item, dict):
                    errors.append(f"{path}: 必须是对象")
                    continue
                _require_fields(item, ["variable", "dataset"], path, errors)
                if "reason" in item and not isinstance(item["reason"], str):
                    errors.append(f"{path}: reason 必须是字符串")
                if "condition" not in item:
                    errors.append(f"{path}: 缺少 condition")
                else:
                    validate_condition(
                        item["condition"], f"{path}.condition", errors, warnings,
                        strict_dsl=strict_dsl,
                    )

    if fields is None or "counting_method" in fields:
        # ---- counting_method：必填对象，四个字段非空 ----
        counting_method = annotation.get("counting_method")
        if not isinstance(counting_method, dict):
            errors.append("counting_method: 必填且必须是对象")
        else:
            _require_fields(
                counting_method,
                ["subject_key", "numerator", "denominator", "overall"],
                "counting_method",
                errors,
            )

    if fields is None or "uncertainties" in fields:
        # ---- uncertainties：可选，字符串数组 ----
        uncertainties = annotation.get("uncertainties", [])
        if not isinstance(uncertainties, list) or any(
            not isinstance(item, str) for item in uncertainties
        ):
            errors.append(f"uncertainties: 必须是字符串数组（实际收到 {type(uncertainties).__name__}）")

    if fields is None or "source_datasets" in fields:
        # ---- source_datasets：可选；role 枚举 ----
        source_datasets = annotation.get("source_datasets")
        if source_datasets is not None:
            if not isinstance(source_datasets, list) or not source_datasets:
                errors.append("source_datasets: 提供时必须是非空数组")
            else:
                for index, item in enumerate(source_datasets):
                    path = f"source_datasets[{index}]"
                    if not isinstance(item, dict):
                        errors.append(f"{path}: 必须是对象")
                        continue
                    _require_fields(item, ["sas_member"], path, errors)
                    role = item.get("role")
                    if role is not None and (not isinstance(role, str) or role not in _SOURCE_DATASET_ROLES):
                        errors.append(
                            f"{path}: role 必须是 {sorted(_SOURCE_DATASET_ROLES)} 之一"
                        )

    return result


def format_validation(validation: AnnotationValidation) -> str:
    """把校验结果格式化为单行/多行人类可读文本（用于报错与日志）。"""
    parts = []
    if validation.errors:
        parts.append("错误：\n" + "\n".join(f"  - {e}" for e in validation.errors))
    if validation.warnings:
        parts.append("警告：\n" + "\n".join(f"  - {w}" for w in validation.warnings))
    return "\n".join(parts)
