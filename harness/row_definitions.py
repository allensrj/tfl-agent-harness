"""Per-Shell-row stable row_id indexing, incremental row drafting, and row coverage validation.

Each non-header, non-blank body row in a frozen Shell table gets a deterministic
``row_id`` (``row_<index>``) anchored to its original row position in the parsed Shell.
Agents can author long tables incrementally via ``update_rows`` guarded by an
optimistic-lock ``row_draft_token`` persisted under ``.tfl/row_drafts/<tfl_id>.json``,
or submit full inline ``row_definitions`` directly (100% backward compatible).
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from .common import HarnessError, atomic_json, digest, read_json, safe_id
from .reused.row_labels import clean_label, label_text
from .reused.annotation_schema import _ROW_KINDS, validate_condition


def _clean_text(value: Any) -> str:
    return " ".join(label_text(value).split())


def shell_rows_with_ids(shell: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract ordered, non-header, non-blank Shell body rows with stable row_ids."""
    table = (shell or {}).get("table") or {}
    raw_rows = table.get("rows") or []
    stub_count = max(1, int(table.get("row_label_columns") or 1))
    current_section: str | None = None
    result: list[dict[str, Any]] = []

    stub_idx = stub_count - 1
    body_leads = []
    for row in raw_rows:
        if row.get("is_header"):
            continue
        cells = row.get("cells") or []
        raw_stub = label_text(cells[stub_idx]) if stub_idx < len(cells) else ""
        first_line = next((line for line in raw_stub.splitlines() if line.strip()), "")
        lead = len(first_line) - len(first_line.lstrip(" ")) if first_line else 0
        if lead > 0:
            body_leads.append(lead)
    min_step = max(2, min(4, min(body_leads))) if body_leads else 2

    for fallback_idx, row in enumerate(raw_rows):
        if row.get("is_header"):
            continue
        cells = row.get("cells") or []
        if not any(_clean_text(c) for c in cells):
            continue
        row_index = row.get("index", fallback_idx)
        row_id = f"row_{row_index}"
        raw_labels = [label_text(c) for c in cells[:stub_count]]
        raw_labels.extend([""] * (stub_count - len(raw_labels)))
        stub_parts = [clean_label(c) for c in raw_labels if c.strip()]
        row_label = " / ".join(stub_parts) if stub_parts else f"Row {row_index + 1}"
        raw_stub = label_text(cells[stub_idx]) if stub_idx < len(cells) else ""
        first_line = next((line for line in raw_stub.splitlines() if line.strip()), "")
        lead = len(first_line) - len(first_line.lstrip(" ")) if first_line else 0
        explicit_indent = row.get("indent_level")
        indent_level = (
            explicit_indent
            if isinstance(explicit_indent, int) and explicit_indent >= 0
            else (0 if lead <= 0 else max(1, round(lead / min_step)))
        )
        value_cells = [_clean_text(c) for c in cells[stub_count:] if _clean_text(c)]
        has_values = bool(value_cells)
        value_examples = list(dict.fromkeys(value_cells))[:4]
        if not has_values:
            current_section = row_label
            section = None
        else:
            section = current_section
        result.append({
            "row_id": row_id,
            "row_index": row_index,
            "row_label": row_label,
            "raw_row_label": raw_stub,
            "raw_row_labels": raw_labels,
            "indent_level": indent_level,
            "section": section,
            "has_values": has_values,
            "value_examples": value_examples,
            "cell_patterns": [_clean_text(c) for c in cells[stub_count:]],
            "suggested_row_kind": None if has_values else "header",
        })
    return result


def _draft_path(project, task_id: str) -> Path:
    return project.state / "row_drafts" / f"{safe_id(task_id)}.json"


def _compute_token(snapshot: str, task_id: str, rows_by_id: dict[str, dict[str, Any]]) -> str:
    return digest({"snapshot": snapshot, "tfl_id": task_id, "rows": rows_by_id})[:24]


def _label_aliases(row, overrides):
    """A frozen composite may be proposed with original or approved per-column labels."""
    if not isinstance(overrides, dict):
        raise HarnessError("SPEC_INVALID", "row_label_overrides 必须为对象。")
    raw = row["raw_row_labels"]
    original = " / ".join(_clean_text(c) for c in raw if c.strip())
    mapped = " / ".join(clean_label(overrides.get(c.strip(), c)) for c in raw if c.strip())
    return {v.casefold() for v in (row["row_label"], original, mapped) if v}


def _seed_rows_from_spec(spec: dict[str, Any] | None, shell_rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Map existing spec row_definitions back to shell row_ids (by row_id, or by label + occurrence order)."""
    if not isinstance(spec, dict) or not isinstance(spec.get("row_definitions"), list):
        return {}
    valid_ids = {r["row_id"] for r in shell_rows}
    by_label: dict[str, list[str]] = {}
    overrides = (spec.get("display") or {}).get("row_label_overrides") or {}
    for sr in shell_rows:
        for label in _label_aliases(sr, overrides):
            by_label.setdefault(label, []).append(sr["row_id"])

    used: set[str] = set()
    seeded: dict[str, dict[str, Any]] = {}
    for entry in spec["row_definitions"]:
        if not isinstance(entry, dict):
            continue
        rid = entry.get("row_id")
        if isinstance(rid, str) and rid in valid_ids and rid not in used:
            used.add(rid)
            seeded[rid] = dict(entry)
            continue
        label = _clean_text(entry.get("row_label"))
        candidates = [c for c in by_label.get(label.casefold(), []) if c not in used]
        if candidates:
            rid = candidates[0]
            used.add(rid)
            seeded[rid] = {**entry, "row_id": rid}
    return seeded


def _load_draft_rows(project, task: dict[str, Any], shell_rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    path = _draft_path(project, task["id"])
    valid_ids = {r["row_id"] for r in shell_rows}
    if path.is_file() and not path.is_symlink():
        try:
            saved = read_json(path)
            if (isinstance(saved, dict)
                    and saved.get("snapshot") == task["snapshot"]
                    and saved.get("tfl_id") == task["id"]
                    and isinstance(saved.get("rows"), dict)):
                return {rid: dict(entry) for rid, entry in saved["rows"].items() if rid in valid_ids and isinstance(entry, dict)}
        except (OSError, ValueError):
            pass
    return _seed_rows_from_spec(task.get("spec"), shell_rows)


def get_row_draft_state(project, task: dict[str, Any]) -> dict[str, Any]:
    """Return current row draft token, Shell row index, drafted rows, and remaining rows."""
    shell_rows = shell_rows_with_ids(task["payload"]["shell"])
    draft_rows = _load_draft_rows(project, task, shell_rows)
    token = _compute_token(task["snapshot"], task["id"], draft_rows)
    remaining = [
        {k: sr[k] for k in ("row_id", "row_label", "section", "has_values", "suggested_row_kind")}
        for sr in shell_rows
        if sr["row_id"] not in draft_rows
    ]
    ordered_drafted = [draft_rows[sr["row_id"]] for sr in shell_rows if sr["row_id"] in draft_rows]
    return {
        "row_draft_token": token,
        "total_rows": len(shell_rows),
        "drafted_count": len(draft_rows),
        "remaining_count": len(remaining),
        "shell_rows": shell_rows,
        "drafted_rows": ordered_drafted,
        "remaining_rows": remaining,
    }


def _known_variables(task_payload: dict[str, Any]) -> set[str]:
    return {
        v["name"]
        for schema in (task_payload.get("schemas") or {}).values()
        if isinstance(schema, dict)
        for v in schema.get("variables") or []
        if isinstance(v, dict) and isinstance(v.get("name"), str)
    }


def _check_condition_vars(node, path, known, errors):
    if not known or not isinstance(node, dict):
        return
    name = node.get("variable")
    if isinstance(name, str) and name and name not in known:
        errors.append(f"{path}: 任务数据集中不存在变量 {name}。")
    if isinstance(node.get("conditions"), list):
        for i, child in enumerate(node["conditions"]):
            _check_condition_vars(child, f"{path}.conditions[{i}]", known, errors)
    if "condition" in node:
        _check_condition_vars(node["condition"], f"{path}.condition", known, errors)


def _normalize_row_updates(rows: Any) -> list[tuple[str, dict[str, Any] | None]]:
    """Accept either {row_id: {...}} mapping or [{row_id: ..., ...}] list."""
    items: list[tuple[str, dict[str, Any] | None]] = []
    if isinstance(rows, dict):
        for rid, entry in rows.items():
            if not isinstance(rid, str) or not rid.strip():
                raise HarnessError("SHELL_ROW_COVERAGE", "rows 映射的键必须是非空 row_id。")
            if entry is not None and not isinstance(entry, dict):
                raise HarnessError("SHELL_ROW_COVERAGE", f"{rid}: 行定义必须是对象或 null。")
            items.append((rid.strip(), entry))
    elif isinstance(rows, list):
        for idx, entry in enumerate(rows):
            if not isinstance(entry, dict):
                raise HarnessError("SHELL_ROW_COVERAGE", f"rows[{idx}] 必须是包含 row_id 的对象。")
            rid = entry.get("row_id")
            if not isinstance(rid, str) or not rid.strip():
                raise HarnessError("SHELL_ROW_COVERAGE", f"rows[{idx}] 缺少非空 row_id。")
            items.append((rid.strip(), None if entry.get("delete") is True else entry))
    else:
        raise HarnessError("SHELL_ROW_COVERAGE", "rows 必须是按 row_id 索引的对象或含 row_id 的对象数组。")
    if not items:
        raise HarnessError("SHELL_ROW_COVERAGE", "rows 不能为空。")
    return items


def _validate_single_row_entry(
    rid: str,
    entry: dict[str, Any],
    shell_row: dict[str, Any],
    known_vars: set[str],
) -> tuple[dict[str, Any], list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    label = _clean_text(entry.get("row_label")) or shell_row["row_label"]
    row_kind = entry.get("row_kind")
    if row_kind is not None and (not isinstance(row_kind, str) or row_kind not in _ROW_KINDS):
        errors.append(f"{rid}: row_kind 必须是 {sorted(_ROW_KINDS)} 之一。")
    structural_only = row_kind in {"header", "note"}
    variables = entry.get("variables")
    if structural_only:
        if variables is None:
            variables = []
        elif not isinstance(variables, list) or any(not isinstance(v, str) or not v.strip() for v in variables):
            errors.append(f"{rid}: variables 必须是字符串数组。")
    else:
        if not isinstance(variables, list) or not variables:
            errors.append(f"{rid} ({label}): variables 必须是非空字符串数组；纯标题行请设 row_kind='header'。")
        elif any(not isinstance(v, str) or not v.strip() for v in variables):
            errors.append(f"{rid} ({label}): variables 元素必须是非空字符串。")

    if isinstance(variables, list) and known_vars:
        unknown_vars = [v for v in variables if isinstance(v, str) and v.strip() and v not in known_vars]
        if unknown_vars:
            errors.append(f"{rid} ({label}): 任务数据集中不存在变量 {unknown_vars}。")

    if "condition" not in entry:
        if structural_only:
            condition = None
        else:
            errors.append(f"{rid} ({label}): 缺少 condition（无额外筛选时可用 DSL 显式表达，纯标题行可设 row_kind='header'）。")
            condition = None
    else:
        condition = entry["condition"]
        if condition is None and structural_only:
            pass
        else:
            validate_condition(condition, f"{rid}.condition", errors, warnings, strict_dsl=True)
            if not errors:
                _check_condition_vars(condition, f"{rid}.condition", known_vars, errors)

    normalized: dict[str, Any] = {
        "row_id": rid,
        "row_label": label,
        "variables": [v.strip() for v in variables] if isinstance(variables, list) else [],
        "condition": condition,
    }
    if row_kind is not None:
        normalized["row_kind"] = row_kind
    return normalized, errors, warnings


def update_row_draft(
    project,
    task: dict[str, Any],
    *,
    expected_token: str | None,
    rows: Any,
) -> dict[str, Any]:
    """Incrementally update per-row definitions with optimistic locking via row_draft_token."""
    shell_rows = shell_rows_with_ids(task["payload"]["shell"])
    shell_by_id = {sr["row_id"]: sr for sr in shell_rows}
    current_rows = _load_draft_rows(project, task, shell_rows)
    current_token = _compute_token(task["snapshot"], task["id"], current_rows)

    if not isinstance(expected_token, str) or not expected_token.strip():
        raise HarnessError(
            "ROW_DRAFT_CHANGED",
            "update_rows 必须提供当前的 row_draft_token，请先读取任务包获取最新 token。",
            current_row_draft_token=current_token,
        )
    if expected_token.strip() != current_token:
        remaining = [
            {k: sr[k] for k in ("row_id", "row_label", "section", "has_values")}
            for sr in shell_rows if sr["row_id"] not in current_rows
        ]
        raise HarnessError(
            "ROW_DRAFT_CHANGED",
            "行草稿已被更新，row_draft_token 已过期。请重新读取最新行草稿后再提交。",
            current_row_draft_token=current_token,
            remaining_rows=remaining,
        )

    updates = _normalize_row_updates(rows)
    known_vars = _known_variables(task["payload"])
    next_rows = dict(current_rows)
    errors: list[str] = []
    warnings: list[str] = []
    updated_ids: list[str] = []
    seen_ids: set[str] = set()

    for rid, entry in updates:
        if rid in seen_ids:
            errors.append(f"{rid}: 同一次 update_rows 中重复出现。")
            continue
        seen_ids.add(rid)
        if rid not in shell_by_id:
            errors.append(f"{rid}: 冻结 Shell 中不存在该 row_id。")
            continue
        if entry is None:
            next_rows.pop(rid, None)
            updated_ids.append(rid)
            continue
        normalized, row_errors, row_warnings = _validate_single_row_entry(rid, entry, shell_by_id[rid], known_vars)
        errors.extend(row_errors)
        warnings.extend(row_warnings)
        if not row_errors:
            next_rows[rid] = normalized
            updated_ids.append(rid)

    if errors:
        raise HarnessError("SHELL_ROW_COVERAGE", "逐行定义校验未通过。", errors=errors)

    path = _draft_path(project, task["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, {"snapshot": task["snapshot"], "tfl_id": task["id"], "rows": next_rows})
    new_token = _compute_token(task["snapshot"], task["id"], next_rows)
    remaining = [
        {k: sr[k] for k in ("row_id", "row_label", "section", "has_values", "suggested_row_kind")}
        for sr in shell_rows if sr["row_id"] not in next_rows
    ]
    return {
        "tfl_id": task["id"],
        "row_draft_token": new_token,
        "updated_row_ids": updated_ids,
        "total_rows": len(shell_rows),
        "drafted_count": len(next_rows),
        "remaining_count": len(remaining),
        "remaining_rows": remaining,
        **({"warnings": warnings} if warnings else {}),
    }


def materialize_row_draft(
    project,
    task: dict[str, Any],
    spec: dict[str, Any],
    *,
    row_draft_token: str | None = None,
) -> dict[str, Any]:
    """If row_draft_token is provided and row_definitions is omitted/empty, merge from persisted row draft."""
    if not row_draft_token:
        return spec
    if not isinstance(spec, dict):
        return spec
    shell_rows = shell_rows_with_ids(task["payload"]["shell"])
    draft_rows = _load_draft_rows(project, task, shell_rows)
    current_token = _compute_token(task["snapshot"], task["id"], draft_rows)
    if str(row_draft_token).strip() != current_token:
        raise HarnessError(
            "ROW_DRAFT_CHANGED",
            "保存标注时提供的 row_draft_token 已过期，请重新读取最新行草稿。",
            current_row_draft_token=current_token,
        )
    if spec.get("row_definitions"):
        raise HarnessError("ROW_DRAFT_CONFLICT", "请勿同时提交 row_draft_token 和非空 row_definitions，行草稿已保留。")
    missing = [
        {"row_id": sr["row_id"], "row_label": sr["row_label"], "section": sr["section"]}
        for sr in shell_rows if sr["row_id"] not in draft_rows
    ]
    if missing:
        raise HarnessError(
            "SHELL_ROW_COVERAGE",
            f"行草稿尚未覆盖全部冻结 Shell 正文行（缺少 {len(missing)} 行），请先用 update_rows 补齐。",
            missing_rows=missing,
            errors=[f"缺少行 {m['row_id']} ({m['row_label']})" for m in missing[:20]],
        )
    ordered = [draft_rows[sr["row_id"]] for sr in shell_rows]
    return {**spec, "row_definitions": ordered}


def clear_row_draft(project, task_id: str) -> None:
    path = _draft_path(project, task_id)
    if path.is_file() and not path.is_symlink():
        path.unlink(missing_ok=True)


def check_row_coverage(spec: dict[str, Any], task_payload: dict[str, Any], *, require_complete: bool = False) -> dict[str, Any]:
    """Inspect row_definitions coverage against frozen Shell body rows.

    Returns ``{"errors": [...], "warnings": [...], "missing_rows": [...], "covered": int, "total": int}``.
    Always errors on duplicate or unknown ``row_id``s. When ``require_complete=True`` (or when
    ``row_definitions`` uses explicit ``row_id``s), missing Shell body rows and unknown variables
    are reported as errors; for legacy specs without ``row_id``, missing rows are non-blocking warnings.
    """
    shell_rows = shell_rows_with_ids(task_payload.get("shell") or {})
    shell_by_id = {sr["row_id"]: sr for sr in shell_rows}
    row_defs = spec.get("row_definitions") if isinstance(spec, dict) else None
    if not isinstance(row_defs, list):
        return {"errors": [], "warnings": [], "missing_rows": [], "covered": 0, "total": len(shell_rows)}

    errors: list[str] = []
    warnings: list[str] = []
    known_vars = _known_variables(task_payload)
    has_row_ids = any(isinstance(r, dict) and r.get("row_id") for r in row_defs)
    strict = require_complete or has_row_ids
    for i, row in enumerate(row_defs):
        if isinstance(row, dict):
            rid = row.get("row_id") or f"row_definitions[{i}]"
            _check_condition_vars(row.get("condition"), f"{rid}.condition", known_vars, errors)
    if not shell_rows:
        return {"errors": errors, "warnings": [], "missing_rows": [], "covered": 0, "total": 0}

    if has_row_ids:
        seen_ids: Counter[str] = Counter()
        for idx, entry in enumerate(row_defs):
            if not isinstance(entry, dict):
                continue
            rid = entry.get("row_id")
            if not isinstance(rid, str) or not rid.strip():
                errors.append(f"row_definitions[{idx}]: 混用了带 row_id 与不带 row_id 的行定义，请统一填写 row_id。")
                continue
            seen_ids[rid] += 1
            if rid not in shell_by_id:
                errors.append(f"row_definitions[{idx}]: 冻结 Shell 中不存在 row_id '{rid}'。")
            if known_vars:
                unknown = [v for v in (entry.get("variables") or []) if isinstance(v, str) and v not in known_vars]
                if unknown:
                    errors.append(f"{rid}: 任务数据集中不存在变量 {unknown}。")
        for rid, count in seen_ids.items():
            if count > 1:
                errors.append(f"row_definitions 中重复定义了 row_id '{rid}'（共 {count} 次）。")
        missing = [
            {"row_id": sr["row_id"], "row_label": sr["row_label"], "section": sr["section"]}
            for sr in shell_rows if sr["row_id"] not in seen_ids
        ]
        covered = sum(1 for sr in shell_rows if sr["row_id"] in seen_ids)
    else:
        # Legacy label + occurrence matching
        overrides = ((spec.get("display") or {}).get("row_label_overrides") or {})
        available: dict[str, list[dict[str, Any]]] = {}
        for sr in shell_rows:
            for label in _label_aliases(sr, overrides):
                available.setdefault(label, []).append(sr)
        matched_ids: set[str] = set()
        for entry in row_defs:
            if not isinstance(entry, dict):
                continue
            lbl = _clean_text(entry.get("row_label")).casefold()
            matched = next((r for r in available.get(lbl, ()) if r["row_id"] not in matched_ids), None)
            if matched:
                matched_ids.add(matched["row_id"])
        missing = [
            {"row_id": sr["row_id"], "row_label": sr["row_label"], "section": sr["section"]}
            for sr in shell_rows if sr["row_id"] not in matched_ids
        ]
        covered = len(matched_ids)

    if missing:
        summary = ", ".join(f"{m['row_id']}({m['row_label']})" for m in missing[:6])
        if len(missing) > 6:
            summary += f" 等共 {len(missing)} 行"
        msg = f"row_definitions 未覆盖全部冻结 Shell 正文行，缺少：{summary}。"
        if strict:
            errors.append(msg)
        else:
            warnings.append(msg)

    return {
        "errors": errors,
        "warnings": warnings,
        "missing_rows": missing,
        "covered": covered,
        "total": len(shell_rows),
    }


def bind_new_rows(spec, payload):
    """Resolve complete inline proposals before hashing. Never rewrite an older approval."""
    definitions = spec.get("row_definitions", [])
    explicit = any(r.get("row_id") for r in definitions)
    rows = shell_rows_with_ids(payload["shell"])
    overrides = spec.get("display", {}).get("row_label_overrides", {})
    if not rows:
        return spec
    if not isinstance(overrides, dict):
        raise HarnessError("SPEC_INVALID", "row_label_overrides 必须为对象。")
    by_id = {r["row_id"]: r for r in rows}
    bound = []
    for row, item in zip(rows, definitions):
        if explicit:
            row = by_id.get(item.get("row_id")) if isinstance(item.get("row_id"), str) else None
            if row is None:
                raise HarnessError("SHELL_ROW_COVERAGE", "请为每一行填写冻结 Shell 中存在的 row_id。")
        label = row["row_label"]
        if clean_label(item.get("row_label")).casefold() not in _label_aliases(row, overrides):
            raise HarnessError("SHELL_ROW_COVERAGE", f"请按冻结行序填写 {row['row_id']} ({label})，或显式提供 row_id。")
        bound.append({**item, "row_id": row["row_id"]})
    if len(definitions) != len(rows):
        raise HarnessError("SHELL_ROW_COVERAGE", "逐行标注必须覆盖全部非空正文行，请按 row_id 补齐。")
    return {**spec, "row_definitions": bound}
