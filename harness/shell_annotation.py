"""Workbench review fields and public names for persisted annotation records."""
from collections import defaultdict, deque
import json
import re

from .common import HarnessError, canonical, digest
from .reused.annotation_schema import validate_annotation
from .row_definitions import shell_rows_with_ids


EDITABLE_FIELDS = ("table_summary", "source_datasets", "column_variables", "row_definitions",
                   "filter_variables", "counting_method")
EXTRA_EDITABLE_SECTIONS = ("analysis_rules", "display_rules")
ALL_EDITABLE_KEYS = (*EDITABLE_FIELDS, *EXTRA_EDITABLE_SECTIONS)
ROW_FIELDS = {
    "source_datasets": ("sas_member", "file_name", "role"),
    "column_variables": ("variable", "dataset", "label", "usage"),
    "row_definitions": ("row_id", "row_label", "row_kind", "variables", "condition"),
    "filter_variables": ("variable", "dataset", "condition", "reason"),
}
OPTIONAL_CELLS = {"file_name", "role", "label", "reason", "row_kind", "row_id"}
COUNT_FIELDS = ("subject_key", "numerator", "denominator", "overall")
ANALYSIS_RULE_FIELDS = ("methods", "missing_rule")
DISPLAY_RULE_FIELDS = ("title", "allow_all_zero", "check_subject_counts", "check_group_totals", "required_row_labels")


def review_fields(annotation, task):
    analysis = annotation["analysis"]
    group = analysis["treatment"]
    pop = analysis["population"]
    row_defs = []
    for row in shell_rows_with_ids(task["shell"]):
        entry = {"row_label": row["row_label"], "variables": [], "condition": None}
        if not row["has_values"]:
            entry["row_kind"] = "header"
        row_defs.append(entry)
    return {
        "table_summary": annotation["display"]["title"],
        "source_datasets": [{"file_name": task["schemas"][name]["file"],
                             "sas_member": task["schemas"][name].get("sas_member") or name}
                            for name in analysis["datasets"]],
        "column_variables": [{"dataset": group["dataset"], "variable": group["variable"],
                              "label": "", "usage": "治疗分组"}],
        "row_definitions": row_defs,
        "filter_variables": [{"dataset": pop["dataset"], "variable": pop["variable"], "reason": "分析人群",
                              "condition": {"op": "in", "variable": pop["variable"], "values": pop.get("values", [])}}
                             ] if pop.get("variable") else [],
        "counting_method": {"subject_key": analysis["subject_key"], "numerator": ("计数单位：" + analysis["count_unit"] + "（未单列分子定义）") if analysis["count_unit"] else "",
                            "denominator": analysis["denominator"], "overall": analysis["total_rule"]},
        "uncertainties": annotation.get("questions", []),
    }


def validate_review_fields(annotation, *, fields=None):
    result = validate_annotation(annotation, fields=fields)
    if result.errors:
        raise HarnessError("SHELL_ANNOTATION_INVALID", "请补全 shell_annotation 的审阅字段。", errors=result.errors)
    return result.warnings


def _edited_datasets(task, sources):
    result = []
    for row in sources:
        filename = row.get("file_name")
        member = row["sas_member"]
        matches = [
            name for name, schema in task["schemas"].items()
            if member.casefold() == (schema.get("sas_member") or name).casefold()
            and (filename is None or isinstance(filename, str)
                 and (not filename or filename.casefold() == schema["file"].casefold()))
        ]
        if len(matches) != 1:
            raise HarnessError("SHELL_ANNOTATION_INVALID", f"无法在当前任务的冻结数据中唯一匹配源数据集 {member}，请核对文件名和 SAS 成员名。")
        result.append(matches[0])
    return result


def _editor_text(value):
    return value.replace("\r\n", "\n") if isinstance(value, str) else value


def _editor_row(field, row):
    if not isinstance(row, dict):
        return row
    result = {}
    for key in ROW_FIELDS[field]:
        if key not in row or (key in OPTIONAL_CELLS and row[key] in (None, "")):
            continue
        value = _editor_text(row[key])
        if key == "condition" and isinstance(value, str):
            condition = value.strip()
            if not condition or condition == "null":
                value = None
            elif not condition.startswith(("{", "[")):
                value = {"op": "expr", "text": condition}
            else:
                try:
                    value = json.loads(condition)
                except ValueError:
                    pass
        result[key] = value
    return result


def _editor_projection(field, value):
    if field == "source_datasets" and value is None:
        return []
    if field in ROW_FIELDS and isinstance(value, list):
        return [_editor_row(field, row) for row in value]
    if field == "counting_method" and isinstance(value, dict):
        return {key: _editor_text(value[key]) for key in COUNT_FIELDS if key in value}
    return _editor_text(value)


def _restore_hidden_values(field, previous, projection):
    if field == "counting_method" and isinstance(previous, dict) and isinstance(projection, dict):
        hidden = {key: value for key, value in previous.items() if key not in COUNT_FIELDS}
        return {**hidden, **projection}
    if field in ROW_FIELDS and isinstance(previous, list) and isinstance(projection, list):
        if field == "row_definitions":
            by_id = {row["row_id"]: row for row in previous if isinstance(row, dict) and row.get("row_id")}
            if by_id:
                return [
                    {**{key: value for key, value in by_id[row["row_id"]].items() if key not in ROW_FIELDS[field]}, **row}
                    for row in projection
                ]
        old_rows = defaultdict(deque)
        for row in previous:
            old_rows[canonical(_editor_row(field, row))].append(row)
        restored = []
        for row in projection:
            previous_rows = old_rows[canonical(row)]
            restored.append(previous_rows.popleft() if previous_rows else row)
        return restored
    return projection


def _matching_row_replacement(field, previous, updated, current_rule, *, match_values=False):
    """Find an unambiguous edited row matching current_rule, supporting both single-row and multi-row tables."""
    if not isinstance(previous, list) or not isinstance(updated, list) or not previous or not updated:
        return None
    if len(previous) == 1 and len(updated) == 1:
        old, new = previous[0], updated[0]
        if isinstance(old, dict) and all(old.get(k) == current_rule.get(k) for k in ("dataset", "variable")):
            return old, new
        return None
    # Multi-row unambiguous replacement: same row count, exactly one prior row matches current_rule,
    # and every other row is unchanged.
    if len(previous) != len(updated):
        return None
    matches = []
    for idx, row in enumerate(previous):
        if not isinstance(row, dict):
            continue
        if not all(row.get(k) == current_rule.get(k) for k in ("dataset", "variable")):
            continue
        if match_values:
            old_vals = _population_values(row)
            if old_vals is None or old_vals != current_rule.get("values"):
                continue
        matches.append(idx)
    if len(matches) != 1:
        return None
    target = matches[0]
    for idx in range(len(previous)):
        if idx == target:
            continue
        if canonical(_editor_row(field, previous[idx])) != canonical(_editor_row(field, updated[idx])):
            return None
    return previous[target], updated[target]


def _population_values(row):
    condition = row.get("condition")
    if not isinstance(condition, dict) or condition.get("variable") != row.get("variable"):
        return None
    if condition.get("op") == "eq" and "value" in condition:
        return [condition["value"]]
    if condition.get("op") == "in":
        return condition.get("values")
    return None


def review_revision(task, edits):
    if not isinstance(edits, dict) or any(field not in ALL_EDITABLE_KEYS for field in edits):
        raise HarnessError("SHELL_ANNOTATION_INVALID", "本审阅页仅支持修改指定的标注区块。")
    if not edits:
        return None
    spec, payload = task["spec"], task["payload"]
    prior = {**review_fields(spec, payload), **spec}
    try:
        changed = {}
        for field in EDITABLE_FIELDS:
            if field not in edits:
                continue
            projection = _editor_projection(field, edits[field])
            if field == "row_definitions" and isinstance(projection, list):
                previous_ids = {row.get("row_id") for row in prior[field] if isinstance(row, dict)} - {None}
                if previous_ids or any(isinstance(row, dict) and "row_id" in row for row in projection):
                    frozen_ids = {row["row_id"] for row in shell_rows_with_ids(payload["shell"])}
                    valid_ids = previous_ids & frozen_ids
                    submitted_ids = [row.get("row_id") if isinstance(row, dict) else None for row in projection]
                    if (any(not isinstance(row_id, str) or row_id not in valid_ids for row_id in submitted_ids)
                            or len(submitted_ids) != len(valid_ids) or set(submitted_ids) != valid_ids):
                        raise HarnessError("SHELL_ROW_COVERAGE", "行标识与当前冻结表壳不符。",
                                           errors=["请保留所有原有行及其唯一 row_id，并刷新审阅页后重试。"])
            if canonical(projection) != canonical(_editor_projection(field, prior[field])):
                changed[field] = _restore_hidden_values(field, prior[field], projection)
    except (ValueError, TypeError, RecursionError) as e:
        raise HarnessError("SHELL_ANNOTATION_INVALID", "审阅值必须是有效的有限 JSON 数据。") from e

    # Optional direct edits to execution/display rules (Single Source of Truth)
    analysis_edits = {}
    if "analysis_rules" in edits:
        raw_analysis = edits["analysis_rules"]
        if not isinstance(raw_analysis, dict) or any(k not in ANALYSIS_RULE_FIELDS for k in raw_analysis):
            raise HarnessError("SHELL_ANNOTATION_INVALID", "执行规则仅支持修改 methods 与 missing_rule。")
        for key, value in raw_analysis.items():
            text = _editor_text(value)
            if text != spec["analysis"].get(key):
                analysis_edits[key] = text

    display_edits = {}
    if "display_rules" in edits:
        raw_display = edits["display_rules"]
        if not isinstance(raw_display, dict) or any(k not in DISPLAY_RULE_FIELDS for k in raw_display):
            raise HarnessError("SHELL_ANNOTATION_INVALID", "展示规则包含不支持的字段。")
        for key, value in raw_display.items():
            if key == "title":
                text = _editor_text(value)
                if text != spec["display"].get("title"):
                    display_edits["title"] = text
            elif key in {"allow_all_zero", "check_subject_counts", "check_group_totals"}:
                if not isinstance(value, bool):
                    raise HarnessError("SHELL_ANNOTATION_INVALID", f"display.{key} 必须是布尔值。")
                if value != bool(spec["display"].get(key, False)):
                    display_edits[key] = value
            elif key == "required_row_labels":
                if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                    raise HarnessError("SHELL_ANNOTATION_INVALID", "display.required_row_labels 必须是字符串数组。")
                cleaned = [item.strip() for item in value if item.strip()]
                if cleaned != list(spec["display"].get("required_row_labels", [])):
                    display_edits["required_row_labels"] = cleaned

    if not changed and not analysis_edits and not display_edits:
        return None
    updated = {**spec, **changed}
    # Old versions may have shown synthesized read-only blocks. Validate actual saved data
    # and the new edits while keeping synthetic blocks out of the persisted annotation.
    validate_review_fields(updated, fields=set(updated))
    analysis = {**spec["analysis"], **analysis_edits}
    display = {**spec["display"], **display_edits}
    source_fields = set(changed) | {f"analysis.{k}" for k in analysis_edits} | {f"display.{k}" for k in display_edits}
    if "source_datasets" in changed:
        analysis["datasets"] = _edited_datasets(payload, updated["source_datasets"])
        source_fields.add("analysis.datasets")
    if "column_variables" in changed:
        treatment = analysis["treatment"]
        replacement = _matching_row_replacement("column_variables", prior["column_variables"], updated["column_variables"], treatment)
        if replacement:
            _, row = replacement
            updated_rule = {**treatment, "dataset": row["dataset"], "variable": row["variable"]}
            if updated_rule != treatment:
                if (updated_rule.get("dataset") != treatment.get("dataset")
                        or updated_rule.get("variable") != treatment.get("variable")):
                    selection = updated_rule.get("selection")
                    if isinstance(selection, dict):
                        cleaned_sel = {k: v for k, v in selection.items() if k not in {"basis", "period", "display_labels"}}
                        if cleaned_sel:
                            updated_rule["selection"] = cleaned_sel
                        else:
                            updated_rule.pop("selection", None)
                analysis["treatment"] = updated_rule
                source_fields.add("analysis.treatment")
    if "filter_variables" in changed:
        population = analysis["population"]
        replacement = _matching_row_replacement(
            "filter_variables", prior["filter_variables"], updated["filter_variables"], population, match_values=True,
        )
        if replacement:
            old_row, row = replacement
            old_values, new_values = _population_values(old_row), _population_values(row)
            if old_values is not None and old_values == population.get("values") and new_values is not None:
                updated_rule = {**population, "dataset": row["dataset"], "variable": row["variable"], "values": new_values}
                if updated_rule != population:
                    analysis["population"] = updated_rule
                    source_fields.add("analysis.population")
    if "counting_method" in changed:
        prior_counts = prior["counting_method"]
        if not isinstance(prior_counts, dict):
            prior_counts = {}
        for review_field, analysis_field in (("subject_key", "subject_key"), ("numerator", "count_unit"),
                                             ("denominator", "denominator"), ("overall", "total_rule")):
            value = updated["counting_method"][review_field]
            if value != prior_counts.get(review_field):
                analysis[analysis_field] = value
                source_fields.add(f"analysis.{analysis_field}")
    updated["analysis"] = analysis
    updated["display"] = display
    evidence = list(spec["sources"])
    for field in sorted(source_fields):
        entry = {"field": field, "source": "USER", "location": "localhost shell_annotation 人工审阅"}
        if entry not in evidence:
            evidence.append(entry)
    updated["sources"] = evidence
    edited_field_names = [*changed, *(f"analysis.{k}" for k in analysis_edits), *(f"display.{k}" for k in display_edits)]
    return {"spec": updated, "spec_hash": digest({"snapshot": task["snapshot"], "spec": updated}),
            "fields": edited_field_names}


KEYS = {"spec": "shell_annotation", "spec_hash": "shell_annotation_hash", "spec_template": "shell_annotation_template",
        "spec_review_feedback": "shell_annotation_review_feedback", "spec_approval_feedback": "shell_annotation_approval_feedback",
        "spec_path": "shell_annotation_path"}

_STANDALONE_SPEC = re.compile(r"(?<![A-Za-z])Spec(?![A-Za-z])")


def public_result(value):
    if isinstance(value, list):
        return [public_result(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        if key in {"state", "annotation_state", "code"} and isinstance(item, str):
            item = item.replace("SPEC_", "SHELL_ANNOTATION_").replace("NEEDS_SPEC", "NEEDS_SHELL_ANNOTATION")
        if key in {"next_action", "message"} and isinstance(item, str):
            item = item.replace("tfl_confirm_spec", "tfl_confirm_shell_annotation").replace("save spec", "save shell_annotation")
            item = _STANDALONE_SPEC.sub("shell_annotation", item).replace("规格", "标注")
        # Preserve material, authored annotation, ARS metadata and SAS report schemas verbatim.
        result[KEYS.get(key, key)] = item if key in {"task", "spec", "spec_template", "report_spec", "reporting_event"} else public_result(item)
    return result
