"""A deliberately small, explicit spec contract; the agent proposes, user confirms."""
from __future__ import annotations

import re

from .common import HarnessError
from .input_dependencies import dependency_errors
from .input_quality import ISSUE_LABELS, literal_conflict


PDF_ORIENTATION = "landscape"

_KNOWN_SYNONYMS = {
    "y": "yes", "yes": "y",
    "n": "no", "no": "n",
    "m": "male", "male": "m",
    "f": "female", "female": "f",
}


def shell_for_display(shell, display):
    """Apply only explicitly approved substitutions to literal body labels."""
    replacements = display.get("row_label_overrides")
    if (not isinstance(replacements, dict) or not replacements
            or not all(isinstance(v, str) for v in replacements.values())):
        return shell
    table = shell["table"]
    stub_count = max(1, int(table.get("row_label_columns") or 1))
    rows = []
    for row in table["rows"]:
        cells = row["cells"]
        if not row.get("is_header"):
            updated = None
            for col_idx in range(min(stub_count, len(cells))):
                label = str(cells[col_idx]).strip()
                if label in replacements:
                    if updated is None:
                        updated = list(cells)
                    orig = str(updated[col_idx])
                    lead = orig[: len(orig) - len(orig.lstrip(" "))]
                    new_val = replacements[label]
                    updated[col_idx] = (lead + new_val) if (lead and not new_val.startswith(" ")) else new_val
            if updated is not None:
                row = {**row, "cells": updated, "row_labels": updated[:stub_count]}
        rows.append(row)
    return {**shell, "table": {**table, "rows": rows, "matrix": [row["cells"] for row in rows]}}


def _check_value_against_profile(ds: str, variable: str, values: list, field: dict, errors: list[str]) -> None:
    for value in values:
        if problem := literal_conflict(field, value):
            message = f"{ds}.{variable} {problem}。"
            if message not in errors:
                errors.append(message)
    profile = field.get("profile")
    if not isinstance(profile, dict) or profile.get("values_omitted") or profile.get("truncated"):
        return
    levels = profile.get("levels", [])
    if not levels or (profile.get("distinct_count") or 0) > len(levels):
        return
    levels_by_cf = {str(lvl).strip().casefold(): str(lvl) for lvl in levels if lvl != "<MISSING>"}
    for value in values:
        if (not isinstance(value, str) or value in levels
                or (field.get("code_variants") and value in field.get("controlled_codes", []))):
            continue
        cf = value.strip().casefold()
        # Catch case-only mismatch (e.g. "severe" vs "SEVERE") or known synonym (Y/Yes, N/No, M/Male, F/Female).
        actual = levels_by_cf.get(cf)
        if actual is None and cf in _KNOWN_SYNONYMS:
            actual = levels_by_cf.get(_KNOWN_SYNONYMS[cf])
        if actual is not None:
            message = f"{ds}.{variable} 条件使用 {value!r}，冻结数据实际编码含 {actual!r}，请按实际编码筛选，Shell 标签仅用于展示。"
            if message not in errors:
                errors.append(message)


def flag_coding_errors(spec, schemas):
    """Flag known coding/case mismatches across population, filters, and row definitions for any profiled variable."""
    errors: list[str] = []
    if not isinstance(spec, dict) or not isinstance(schemas, dict):
        return errors
    analysis = spec.get("analysis") if isinstance(spec.get("analysis"), dict) else {}
    default_datasets = analysis.get("datasets", [])
    if not isinstance(default_datasets, list):
        default_datasets = []

    # 1. Check analysis.population.values against the dataset profile
    population = analysis.get("population")
    if isinstance(population, dict) and population.get("dataset") and population.get("variable"):
        ds = population["dataset"]
        var = population["variable"]
        vals = population.get("values")
        if isinstance(ds, str) and isinstance(var, str) and isinstance(vals, list):
            for field in schemas.get(ds, {}).get("variables", []):
                if field.get("name") == var:
                    _check_value_against_profile(ds, var, vals, field, errors)
                    break

    qc = analysis.get("qc_rules")
    cohorts = qc.get("cohorts") if isinstance(qc, dict) else None
    for cohort in cohorts.values() if isinstance(cohorts, dict) else ():
        if not isinstance(cohort, dict) or not isinstance(cohort.get("filters"), dict):
            continue
        ds = cohort.get("dataset")
        if not isinstance(ds, str):
            continue
        insensitive = cohort.get("case_insensitive_filters")
        for field in schemas.get(ds, {}).get("variables", []):
            var = field["name"]
            vals = cohort["filters"].get(var)
            if not isinstance(vals, list):
                continue
            if isinstance(insensitive, list) and var in insensitive:
                for val in vals:
                    if isinstance(val, str) and (problem := literal_conflict(
                            field, val.strip().upper(), (str.strip, str.upper))):
                        errors.append(f"{ds}.{var} {problem}。")
            else:
                _check_value_against_profile(ds, var, vals, field, errors)

    # 2. Check all structured equality and membership conditions in filter_variables and row_definitions
    for section in ("filter_variables", "row_definitions"):
        entries = spec.get(section)
        for item in entries if isinstance(entries, list) else []:
            if not isinstance(item, dict):
                continue
            pending = [item.get("condition")]
            while pending:
                condition = pending.pop()
                if not isinstance(condition, dict):
                    continue
                if isinstance(condition.get("conditions"), list):
                    pending.extend(condition["conditions"])
                if "condition" in condition:
                    pending.append(condition["condition"])
                op = condition.get("op")
                var = condition.get("variable")
                if op not in ("eq", "ne", "in", "not_in") or not isinstance(var, str) or not var:
                    continue
                names = [item["dataset"]] if isinstance(item.get("dataset"), str) else default_datasets
                fields = [
                    (ds, f)
                    for ds in names if isinstance(ds, str)
                    for f in schemas.get(ds, {}).get("variables", [])
                    if f.get("name") == var
                ]
                values = condition.get("values", []) if op in ("in", "not_in") else [condition.get("value")]
                if not isinstance(values, list) or not fields:
                    continue
                if len(fields) == 1:
                    ds, field = fields[0]
                    _check_value_against_profile(ds, var, values, field, errors)
                else:
                    per_field = []
                    for ds, field in fields:
                        field_errors: list[str] = []
                        _check_value_against_profile(ds, var, values, field, field_errors)
                        per_field.append(field_errors)
                    if all(per_field):
                        errors.extend(per_field[0])
    return errors


_PROG_NOTE_VISITS_RE = re.compile(
    r"\bVisits?(?:\s+for\s+[^.;:]{1,90})?\s+include\s+([^.;]+)",
    re.IGNORECASE,
)
_PROG_NOTE_INCLUDE_VISITS_RE = re.compile(
    r"\bInclude\s+((?:Baseline|Screening|Worst|Weeks?|Days?|Months?|Visits?|Cycles?)\b[^.;]+)",
    re.IGNORECASE,
)
_PROG_NOTE_SHOW_VISITS_RE = re.compile(
    r"\bShow\s+((?:Worst|Baseline)\b[^.;]*\b(?:Weeks?|Days?|Months?|Visits?|Cycles?)\b[^.;]+)",
    re.IGNORECASE,
)
_PROG_NOTE_PLURAL_VISITS_RE = re.compile(
    r"\b(?:for|at)\s+((?:Weeks|Days|Months|Cycles)\s+\d+(?:\s*,\s*\d+)*(?:\s*,?\s*and\s+\d+)?"
    r"(?:\s*,?\s*and\s+End\s+of\s+(?:Treatment|Study))?)",
    re.IGNORECASE,
)
_PLURAL_VISIT_UNITS = {
    "weeks": "Week",
    "days": "Day",
    "months": "Month",
    "cycles": "Cycle",
    "visits": "Visit",
}
_TIMEPOINT_CUE_RE = re.compile(r"\b(?:predose|post[- ]?dose|\d+\s*(?:h|hr|hrs|hour|hours|min))\b", re.IGNORECASE)


def normalize_visit_text(text: str) -> str:
    """Normalize Shell and PDF visit punctuation, retaining readable visit labels."""
    text = re.sub(r"\s*[–—−-]\s*", " - ", " ".join(text.split()))
    return re.sub(r"\s*/\s*", "/", text)


def extract_programming_note_visits(programming_note: str | None) -> list[str]:
    """Extract explicit visit names enumerated in Shell programming notes (including plural 'Weeks 2, 4, ...')."""
    text = str(programming_note or "").strip()
    if not text:
        return []
    clauses: list[str] = []
    for pattern in (
        _PROG_NOTE_VISITS_RE,
        _PROG_NOTE_INCLUDE_VISITS_RE,
        _PROG_NOTE_SHOW_VISITS_RE,
        _PROG_NOTE_PLURAL_VISITS_RE,
    ):
        for match in pattern.finditer(text):
            clauses.append(match.group(1))
    visits: list[str] = []
    for clause in clauses:
        # Strip parenthetical notes like "(AVISITN = 99)" or "(both Change from Baseline and Change from Predose)"
        clause = re.sub(r"\([^)]*\)", "", clause)
        clause = re.sub(r"\b(?:by\s+AVISITN|in\s+this\s+order|first|then)\b", " ", clause, flags=re.IGNORECASE)
        raw_parts = re.split(r",\s*(?:and\s+)?|\s+and\s+", clause)
        active_unit: str | None = None
        for part in raw_parts:
            cleaned = normalize_visit_text(part).strip(" ,.;:")
            if not cleaned or len(cleaned) > 60:
                continue
            plural_match = re.match(r"^(Weeks|Days|Months|Cycles|Visits)\s+(\d+)$", cleaned, re.IGNORECASE)
            if plural_match:
                active_unit = _PLURAL_VISIT_UNITS[plural_match.group(1).lower()]
                visit = f"{active_unit} {plural_match.group(2)}"
                if visit not in visits:
                    visits.append(visit)
                continue
            if active_unit and re.fullmatch(r"\d+", cleaned):
                visit = f"{active_unit} {cleaned}"
                if visit not in visits:
                    visits.append(visit)
                continue
            active_unit = None
            if not re.search(r"\b(?:baseline|day|week|month|visit|cycle|screening|early\s*term|follow|end\s+of)\b", cleaned, re.I):
                continue
            if cleaned not in visits:
                visits.append(cleaned)
    return visits


def extract_programming_note_parameters(programming_note: str | None, schemas: dict | None) -> list[tuple[str, str]]:
    """Extract explicitly enumerated (PARAMCD, PARAM) pairs from programming_note verified against frozen schemas."""
    text = str(programming_note or "").strip()
    if not text or not isinstance(schemas, dict):
        return []
    known: dict[str, str] = {}
    for info in schemas.values():
        if not isinstance(info, dict):
            continue
        catalog = (info.get("analysis_catalog") or {}).get("parameters") or {}
        for item in catalog.get("values") or []:
            if isinstance(item, dict) and item.get("PARAMCD") and item.get("PARAM"):
                known[str(item["PARAMCD"]).upper()] = str(item["PARAM"])
    if not known:
        return []
    clauses: list[str] = []
    for sentence in re.split(r"(?<=[.!?;])\s+", text):
        if re.match(r"^\s*Exclude\b", sentence, re.IGNORECASE):
            continue
        for match in re.finditer(r"\bShow\s+([A-Z0-9_]+(?:\s*,\s*[A-Z0-9_]+)+(?:\s*,?\s*and\s+[A-Z0-9_]+)?)", sentence):
            clauses.append(match.group(1))
        for match in re.finditer(r"\bTake\s+([A-Z0-9_]+(?:\s*(?:,|and)\s*[A-Z0-9_]+)+)\s+from\b", sentence):
            clauses.append(match.group(1))
        for match in re.finditer(r"\bfrom\s+[A-Z0-9_]+\s+and\s+([A-Z0-9_]+(?:\s*(?:,|and)\s*[A-Z0-9_]+)*)\s+from\b", sentence):
            clauses.append(match.group(1))
        for match in re.finditer(r"\bPARAMCD\s+in(?:\s+this\s+order)?\s*\(([^)]+)\)", sentence, re.IGNORECASE):
            clauses.append(match.group(1))
    seen: list[str] = []
    for clause in clauses:
        for token in re.findall(r"\b[A-Z][A-Z0-9_]{0,15}\b", clause):
            if token in known and token not in seen:
                seen.append(token)
    return [(code, known[code]) for code in seen]


def match_programming_note_parameter(code: str, param_label: str, text_blob: str) -> bool:
    """Check whether a known ADaM parameter (or its PARAMCD) appears in stub/label text."""
    norm_blob = re.sub(r"\s+", " ", text_blob).casefold()
    base = re.sub(r"\s*\([^)]*\)\s*", " ", param_label).strip()
    base = re.sub(r"\s+", " ", base).casefold()
    if base and base in norm_blob:
        return True
    if re.search(rf"(?<!\w){re.escape(code.casefold())}(?!\w)", norm_blob):
        return True
    words = [w for w in re.findall(r"[a-z]{4,}", base) if w not in {"from", "with", "total", "value"}]
    return len(words) >= 2 and all(w in norm_blob for w in words[:2])


def _shell_has_header_n(shell: dict | None) -> bool:
    table = (shell or {}).get("table") or {}
    for row in table.get("rows") or []:
        if not row.get("is_header"):
            continue
        if any(re.search(r"\bN\s*=\s*", str(cell or ""), re.I) for cell in (row.get("cells") or [])):
            return True
    return False


def annotation_warnings(spec, schemas, task: dict | None = None) -> list[str]:
    """Collect non-blocking semantic warnings (DSL expr escape hatches, unknown review variables, unresolved uncertainties, statistical guardrails)."""
    from .reused.annotation_schema import validate_annotation

    if not isinstance(spec, dict):
        return []
    warnings: list[str] = []
    for dataset, schema in (schemas or {}).items():
        issues = schema.get("input_quality", {}).get("issues", [])
        if issues:
            codes = [ISSUE_LABELS.get(i["code"], i["code"]) + " " + ",".join(i["variables"]) for i in issues[:8]]
            warnings.append(f"{dataset} 输入质量提示（共 {len(issues)} 项）：" + "，".join(codes))
    # Include annotation_schema warnings (e.g., expr escape hatch notices)
    validation = validate_annotation(spec, fields=set(spec))
    warnings.extend(validation.warnings)

    analysis = spec.get("analysis") if isinstance(spec.get("analysis"), dict) else {}
    display = spec.get("display") if isinstance(spec.get("display"), dict) else {}
    default_datasets = analysis.get("datasets", []) if isinstance(analysis.get("datasets"), list) else []
    schema_cols = {
        ds: {v["name"] for v in info.get("variables", [])}
        for ds, info in (schemas or {}).items()
        if isinstance(info, dict)
    }
    all_cols = set().union(*schema_cols.values()) if schema_cols else set()

    # Warn if column_variables or filter_variables reference unknown variables in known datasets
    filter_vars = set()
    for section in ("column_variables", "filter_variables"):
        for idx, item in enumerate(spec.get(section) or []):
            if not isinstance(item, dict):
                continue
            ds, var = item.get("dataset"), item.get("variable")
            if section == "filter_variables" and isinstance(var, str) and var:
                filter_vars.add(var.upper())
            if isinstance(ds, str) and ds in schema_cols and isinstance(var, str) and var and var not in schema_cols[ds]:
                warnings.append(f"{section}[{idx}]: 数据集 {ds} 中未找到变量 {var}，请核对变量名。")

    for idx, item in enumerate(spec.get("row_definitions") or []):
        if not isinstance(item, dict):
            continue
        for var in item.get("variables") or []:
            if isinstance(var, str) and var and all_cols and var not in all_cols:
                warnings.append(f"row_definitions[{idx}]: 所选数据集 {default_datasets} 中未找到变量 {var}，请核对。")

    # Warn when multi-BASETYPE datasets exist but BASETYPE is never constrained in filters/methods.
    methods_text = f"{analysis.get('methods', '')} {analysis.get('missing_rule', '')}"
    for ds in default_datasets:
        for field in (schemas or {}).get(ds, {}).get("variables", []):
            if str(field.get("name", "")).upper() != "BASETYPE":
                continue
            levels = [lvl for lvl in (field.get("profile") or {}).get("levels", []) if lvl != "<MISSING>"]
            if len(levels) >= 1 and "BASETYPE" not in filter_vars and not re.search(r"\bBASETYPE\b", methods_text, re.I):
                warnings.append(
                    f"数据集 {ds} 包含多基线变量 BASETYPE（{levels[:4]}），但 filter_variables 与 methods 均未声明 BASETYPE 过滤条件，易导致基线重复计数。"
                )

    # Warn when a top total row filters a subset variable (e.g. SEVERITY='IPD') absent from filter_variables.
    row_defs = spec.get("row_definitions") or []
    if len(row_defs) >= 2 and isinstance(row_defs[0], dict):
        cond0 = row_defs[0].get("condition")
        if (isinstance(cond0, dict) and cond0.get("op") in ("eq", "in")
                and isinstance(cond0.get("variable"), str)
                and cond0["variable"].upper() in {"SEVERITY", "TRTEMFL", "ONTRTFL", "PREFL", "CONFL"}
                and cond0["variable"].upper() not in filter_vars):
            warnings.append(
                f"首行汇总条件使用了 {cond0['variable']}，但 filter_variables 未纳入该过滤条件；若整表明细均须受其约束，请补入 filter_variables。"
            )

    if isinstance(task, dict):
        from .materials import tracker_footnotes
        from .row_definitions import check_row_coverage

        if _shell_has_header_n(task.get("shell")) and not display.get("check_subject_counts"):
            warnings.append("Shell 表头含 (N=...) 但 display.check_subject_counts 为 false；如每列为按受试者汇总，建议开启以防 n > N 重复计数。")
        tracker_fns = tracker_footnotes(task.get("tracker"))
        spec_fns_blob = re.sub(r"\s+", " ", " ".join(str(f) for f in (display.get("footnotes") or []))).casefold()
        study_specific = [
            fn for fn in tracker_fns
            if re.search(r"\bsubject\s+\d+|\b100\d{4,}\b", fn, re.I)
            and re.sub(r"\s+", " ", fn).casefold()[:30] not in spec_fns_blob
        ]
        if study_specific:
            warnings.append(f"Tracker 包含研究特异脚注未写入 display.footnotes：{study_specific[0][:100]}")
        if isinstance(task.get("shell"), dict) and isinstance(spec.get("row_definitions"), list):
            coverage = check_row_coverage(spec, task, require_complete=False)
            warnings.extend(coverage["warnings"])
            # Cross-check explicit "Visits include ..." in programming_note against ATPT & required_row_labels
            pn_visits = extract_programming_note_visits(task["shell"].get("programming_note"))
            if pn_visits:
                has_tp_visit = any(_TIMEPOINT_CUE_RE.search(v) for v in pn_visits)
                has_atpt_col = any("ATPT" in cols for cols in schema_cols.values())
                mentioned_vars = {
                    str(v).upper()
                    for item in (spec.get("column_variables") or []) + (spec.get("filter_variables") or [])
                    if isinstance(item, dict) for v in ([item.get("variable")] if item.get("variable") else [])
                } | {
                    str(v).upper()
                    for item in (spec.get("row_definitions") or [])
                    if isinstance(item, dict) for v in (item.get("variables") or [])
                }
                if has_tp_visit and has_atpt_col and "ATPT" not in mentioned_vars and not re.search(r"\bATPT\b", methods_text, re.I):
                    warnings.append(
                        f"Shell programming_note 明确列出了含时间点的访视（如 {pn_visits[0]}），且数据集含 ATPT 变量，但标注未引用 ATPT，易漏拆时间点（如 Predose / 2 h）。"
                    )
                table = task["shell"].get("table") or {}
                stub_count = max(1, int(table.get("row_label_columns") or 1))
                shell_body_norm = {
                    re.sub(r"\s+", " ", str(cell)).strip().casefold()
                    for r in table.get("rows") or [] if not r.get("is_header")
                    for cell in (r.get("cells") or [])[:stub_count]
                }
                has_visit_placeholder = any(
                    re.match(r"^visit\s*(?:1|\d+|…|\.{2,})$", lbl, re.I) for lbl in shell_body_norm
                )
                has_ellipsis_placeholder = any(
                    re.match(r"^(?:…|\.{3,})$", lbl) for lbl in shell_body_norm
                )
                req_labels = display.get("required_row_labels") or []
                req_norm = {
                    normalize_visit_text(part).casefold()
                    for lbl in req_labels
                    for part in ([str(lbl), *str(lbl).split(" / ")] if stub_count > 1 else [str(lbl)])
                }
                if has_visit_placeholder or (has_ellipsis_placeholder and req_labels):
                    missing_req = [v for v in pn_visits if v.casefold() not in req_norm]
                    if missing_req:
                        sample = "、".join(missing_req[:5]) + (" 等" if len(missing_req) > 5 else "")
                        warnings.append(
                            f"Shell 使用 Visit 占位行且 programming_note 明确列出 {len(pn_visits)} 个访视，但 display.required_row_labels 未包含：{sample}；建议补入以防编程漏访视。"
                        )
            pn_params = extract_programming_note_parameters(task["shell"].get("programming_note"), schemas)
            req_labels = display.get("required_row_labels") or []
            if len(pn_params) >= 2 and req_labels:
                req_blob = " ".join(str(x) for x in req_labels)
                present_params = [c for c, lbl in pn_params if match_programming_note_parameter(c, lbl, req_blob)]
                if present_params and len(present_params) < len(pn_params):
                    missing_p = [c for c, _ in pn_params if c not in present_params]
                    sample_p = "、".join(missing_p[:6]) + (" 等" if len(missing_p) > 6 else "")
                    warnings.append(
                        f"Shell programming_note 明确列出了 {len(pn_params)} 个参数，但 display.required_row_labels 仅包含其中 {len(present_params)} 个（缺少 {sample_p}），易导致编程阶段漏掉其余参数。"
                    )

    uncertainties = spec.get("uncertainties")
    if isinstance(uncertainties, list) and any(isinstance(u, str) and u.strip() for u in uncertainties):
        warnings.append("标注仍包含未清空的 uncertainties，请确认所有疑义均已明确。")
    return list(dict.fromkeys(warnings))


def validate_spec(spec: dict, task: dict, *, prior_spec: dict | None = None, strict_row_coverage: bool = False,
                  returning_draft: bool = False) -> dict:
    from .reused.sas_reports import (
        METHOD_PATTERN, _is_shell_placeholder_label, _multi_stub_entries, _normalize_row_label,
        approved_identity, required_row_label_order_errors, shell_stub_rows, validate_row_blocks,
    )
    from .row_definitions import check_row_coverage
    from .treatment import validate_treatment_selection

    errors = []
    if not isinstance(spec, dict):
        raise HarnessError("SPEC_INVALID", "spec 必须是 JSON 对象。")
    if spec.get("schema_version") not in ("1.0", "1.1") or spec.get("tfl_id") != task["id"]:
        errors.append("schema_version 必须为 1.0，tfl_id 必须匹配当前任务。")
    analysis, display = spec.get("analysis"), spec.get("display")
    if not isinstance(analysis, dict) or not isinstance(display, dict):
        raise HarnessError("SPEC_INVALID", "需要 analysis 与 display 对象。")
    names = analysis.get("datasets")
    if not isinstance(names, list) or not names or any(not isinstance(n, str) for n in names):
        errors.append("analysis.datasets 必须为非空数据集数组。")
        names = []
    if set(names) - set(task["schemas"]):
        errors.append("Spec 使用了当前任务包以外的数据集；先确认 Tracker 的 Source。")
    if len(set(names)) != len(names):
        errors.append("analysis.datasets 不能重复。")
    for field in ("subject_key", "count_unit", "denominator", "methods", "missing_rule", "total_rule"):
        if not isinstance(analysis.get(field), str) or not analysis[field].strip():
            errors.append(f"analysis.{field} 必须明确填写，不能靠 Agent 猜测。")
    for field in ("population", "treatment"):
        value = analysis.get(field)
        if not isinstance(value, dict):
            errors.append(f"analysis.{field} 必须是包含 dataset、variable 的对象。")
            continue
        dataset, variable = value.get("dataset"), value.get("variable")
        if dataset not in names:
            errors.append(f"analysis.{field}.dataset 必须属于 analysis.datasets。")
            continue
        columns = {v["name"] for v in task["schemas"][dataset]["variables"]}
        if variable is None and field == "population":
            if not value.get("description"):
                errors.append("无筛选人群必须填写 population.description（例如所有随机受试者）。")
        elif variable not in columns:
            errors.append(f"{dataset} 不存在变量 {variable}。")
        if field == "population" and variable is not None and (not isinstance(value.get("values"), list) or not value.get("values")):
            errors.append("population.values 需要列出纳入的人群标志值。")
        subject = analysis.get("subject_key")
        if isinstance(subject, str) and subject not in columns:
            errors.append(f"{dataset} 不存在受试者键 {subject}。")
    errors.extend(dependency_errors(spec, task["schemas"]))
    errors.extend(flag_coding_errors(spec, task["schemas"]))
    if not isinstance(display.get("title"), str) or not display["title"].strip():
        errors.append("display.title 必填。")
    if display.get("orientation") != PDF_ORIENTATION:
        errors.append("display.orientation 必须为 landscape，所有发布 PDF 统一横版。")
    for key, pattern in (("analysis_method", METHOD_PATTERN), ("parameter", r"[A-Za-z_][A-Za-z0-9_]{0,7}")):
        if key in display and (not isinstance(display[key], str) or not re.fullmatch(pattern, display[key])):
            errors.append(f"display.{key} 应使用与 report_spec 相同的标识格式。")
    if not errors:
        try:
            approved_identity(display)
        except ValueError as exc:
            errors.append(str(exc))
    if display.get("paired_count_source") not in (None, "displayed", "external"):
        errors.append("display.paired_count_source 仅支持 displayed 或 external。")
    if display.get("percentage_denominator") not in (None, "header_n"):
        errors.append("display.percentage_denominator 仅支持 header_n，其他分母请用 qc_rules 按格声明。")
    source_table = (task.get("shell") or {}).get("table") or {}
    stub_count = max(1, int(source_table.get("row_label_columns") or 1))

    def contains_placeholder(label):
        text = _normalize_row_label(label)
        return _is_shell_placeholder_label(text) or (
            stub_count > 1 and any(_is_shell_placeholder_label(part) for part in text.split(" / "))
        )

    blocks = display.get("required_row_blocks", {})
    from .reused.shell_parser import output_kind
    listing = output_kind(task.get("shell")) == "Listing"
    partitions = display.get("exhaustive_row_blocks", [])
    if (not isinstance(partitions, list) or partitions and
            (stub_count != 1 or listing or not isinstance(blocks, dict)
             or any(not isinstance(p, str) or p not in blocks for p in partitions))):
        errors.append("exhaustive_row_blocks 仅支持单标签汇总表，须列出 required_row_blocks 中互斥且穷尽的父行。")
    mandatory = display.get("required_listing_columns", [])
    if (not isinstance(mandatory, list) or mandatory and (not listing or any(
            type(i) is not int or not 1 <= i <= task["shell"]["table"]["column_count"] for i in mandatory))):
        errors.append("required_listing_columns 须为 Listing 的必填展示列号数组，从 1 开始。")
    if (not isinstance(blocks, dict) or len(blocks) > 500 or any(
            not isinstance(parent, str) or not parent.strip() or not isinstance(children, list)
            or not 1 <= len(children) <= 500 or any(not isinstance(x, str) or not x.strip() for x in children)
            for parent, children in blocks.items())):
        errors.append("display.required_row_blocks 应将父行名映射到有序的必需子行名称数组。")
    elif any(contains_placeholder(item) for parent, children in blocks.items() for item in [parent, *children]):
        errors.append("Shell 占位或示例行不得写入 display.required_row_blocks。")
    elif blocks and isinstance(task.get("shell"), dict):
        table = shell_for_display(task["shell"], display)["table"]
        rows = shell_stub_rows(table)
        raw = [r[-1] for r in rows]
        multi_stub = _multi_stub_entries(rows) if stub_count > 1 else None
        fixed = {_normalize_row_label(v) for row in rows for v in row}
        if multi_stub:
            fixed.update(alias for aliases in multi_stub[1] for alias in aliases)
        for parent, children in blocks.items():
            if all(_normalize_row_label(x) in fixed for x in [parent, *children]):
                try:
                    validate_row_blocks(raw, {parent: children}, multi_stub=multi_stub)
                except ValueError as exc:
                    errors.append(str(exc))
    labels = display.get("required_row_labels", [])
    if (not isinstance(labels, list) or len(labels) > 500
            or any(not isinstance(label, str) or not label.strip() or len(label) > 200 for label in labels)):
        errors.append("display.required_row_labels 必须是最多 500 项的非空行标签数组，每项最多 200 字符。")
    else:
        placeholders = [label for label in labels if contains_placeholder(label)]
        if placeholders:
            errors.append("Shell 占位或示例行不得写入 display.required_row_labels："
                          + "、".join(placeholders[:5]) + "。请填写实际数据分类或 programming_note 指定的访视。")
        elif isinstance(task.get("shell"), dict) and labels:
            errors.extend(required_row_label_order_errors(
                shell_for_display(task["shell"], display), labels, annotation=spec,
            ))
    if isinstance(labels, list) and any(isinstance(label, str) and label.casefold() == "no data" for label in labels):
        context = [analysis.get("methods"), analysis.get("missing_rule")]
        if isinstance(spec.get("sources"), list):
            context.extend(source.get("quote") for source in spec["sources"] if isinstance(source, dict))
        conditional_en = r"(?:if|when)\s+(?:there (?:are|is) )?no data\b[^.;]{0,75}\b(?:display|show|print)\s+['‘“\"]?no data\b"
        conditional_zh = r"(?:无数据|没有数据|若无|如无|当无)[^。；;]{0,40}(?:显示|展示|输出|打印)\s*['‘“\"「『]?no\s*data\b"
        if any(
            re.search(conditional_en, item, re.I) or re.search(conditional_zh, item, re.I)
            for item in context if isinstance(item, str)
        ):
            errors.append("No Data 仅在无数据时出现，请从 required_row_labels 移除并保留触发规则。")
    replacements = display.get("row_label_overrides", {})
    if (not isinstance(replacements, dict) or len(replacements) > 100 or
            any(any(not isinstance(value, str) or not value or value != value.strip() or
                    len(value) > 300 or "\n" in value for value in (old, new)) or old == new
                for old, new in replacements.items())):
        errors.append("display.row_label_overrides 必须是原始行标签到新标签的映射，两者均须是不同的非空单行文本。")
    elif replacements:
        literals = [
            str(row["cells"][col_idx]).strip()
            for row in source_table["rows"]
            if not row.get("is_header")
            for col_idx in range(min(stub_count, len(row["cells"])))
            if str(row["cells"][col_idx]).strip()
        ]
        if any(literals.count(old) != 1 for old in replacements):
            errors.append("display.row_label_overrides 的每个原标签必须唯一匹配 Shell 正文行。")
    for field in ("check_subject_counts", "check_group_totals"):
        if not isinstance(display.get(field, False), bool):
            errors.append(f"display.{field} 必须为布尔值。")
    if not isinstance(display.get("allow_all_zero", False), bool):
        errors.append("display.allow_all_zero 必须为布尔值。")
    footnotes = display.get("footnotes")
    if not isinstance(footnotes, list) or any(not isinstance(s, str) for s in footnotes):
        errors.append("display.footnotes 必须是字符串数组。")
    sources = spec.get("sources")
    required_sources = {"population", "treatment", "denominator", "methods", "missing_rule", "total_rule"}
    sourced = set()
    if isinstance(sources, list):
        for source in sources:
            if isinstance(source, dict) and all(isinstance(source.get(k), str) and source[k].strip() for k in ("field", "source", "location")):
                sourced.add(source["field"].removeprefix("analysis."))
    if required_sources - sourced:
        errors.append(f"缺少关键统计口径的来源定位：{sorted(required_sources - sourced)}。用户答复可记为 source=USER。")
    if isinstance(replacements, dict) and replacements and not (
            isinstance(sources, list) and any(
                isinstance(source, dict) and source.get("field") == "display.row_label_overrides"
                and source.get("source") == "USER" and isinstance(source.get("location"), str)
                and source["location"].strip() for source in sources)):
        errors.append("修改 Shell 正文标签时，须为 display.row_label_overrides 记录 USER 的决定和位置。")
    questions_val = spec.get("questions")
    if questions_val != []:
        preview = repr(questions_val)
        if len(preview) > 80:
            preview = preview[:77] + "..."
        errors.append(
            f"questions 必须为空数组（实际收到 {type(questions_val).__name__}: {preview}）。请先就歧义询问用户，再保存完整规格。"
        )
    if errors:
        raise HarnessError("SPEC_INVALID", "规格尚不能执行。", errors=errors)
    from .rule_checks import rules_for
    if not returning_draft:
        rules_for(spec, task)
    validate_treatment_selection(spec, task, prior_spec=prior_spec)
    coverage = check_row_coverage(spec, task, require_complete=strict_row_coverage)
    if coverage["errors"]:
        raise HarnessError(
            "SHELL_ROW_COVERAGE",
            "逐行覆盖校验未通过。",
            errors=coverage["errors"],
            missing_rows=coverage["missing_rows"],
        )
    return spec


def template(task: dict) -> dict:
    dataset = "ADSL" if "ADSL" in task["datasets"] else task["datasets"][0]
    has_header_n = _shell_has_header_n(task.get("shell"))
    result = {"schema_version": "1.0", "tfl_id": task["id"], "family": task["category"],
            "analysis": {"datasets": task["datasets"], "subject_key": "USUBJID", "count_unit": "",
                         "population": {"dataset": dataset, "variable": None, "values": [], "description": ""},
                         "treatment": {"dataset": dataset, "variable": ""}, "denominator": "", "methods": "",
                         "missing_rule": "", "total_rule": ""},
            "display": {"title": task["shell"]["title"]["text"], "orientation": PDF_ORIENTATION,
                        "required_row_labels": [], "row_label_overrides": {}, "check_subject_counts": has_header_n,
                        "check_group_totals": False,
                        "footnotes": task["shell"]["footnotes"], "allow_all_zero": False},
            "sources": [], "questions": ["确认人群、治疗变量、分母、统计方法、缺失值与 Total 规则及依据。"]}

    from .shell_annotation import review_fields
    result.update(review_fields(result, task))
    return result
