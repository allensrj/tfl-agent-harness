"""Multi-candidate treatment variable discovery, equivalent planned-group detection, and selection validation."""
from __future__ import annotations

import re
from typing import Any

from .common import HarnessError


_TRT_PATTERNS: tuple[tuple[re.Pattern[str], str, bool], ...] = (
    # (regex, basis, is_numeric)
    (re.compile(r"^TRT(\d{2})P$"), "planned", False),
    (re.compile(r"^TRT(\d{2})A$"), "actual", False),
    (re.compile(r"^TRT(\d{2})PN$"), "planned", True),
    (re.compile(r"^TRT(\d{2})AN$"), "actual", True),
    (re.compile(r"^TRTP$"), "planned", False),
    (re.compile(r"^TRTA$"), "actual", False),
    (re.compile(r"^TRTPN$"), "planned", True),
    (re.compile(r"^TRTAN$"), "actual", True),
    (re.compile(r"^ARM$"), "planned", False),
    (re.compile(r"^ACTARM$"), "actual", False),
    (re.compile(r"^ARMCD$"), "planned", False),
    (re.compile(r"^ACTARMCD$"), "actual", False),
)

_TOTAL_HEADER_RE = re.compile(r"^(?:total|overall|all\s+(?:subjects?|patients?|treated|randomized|active|doses?))\b", re.I)
_ITT_POP_RE = re.compile(r"\b(?:intent(?:ion)?[\s\-]*to[\s\-]*treat|itt|mitt|full\s+analysis\s+set|fas|all\s+randomized)\b", re.I)
_SAFETY_POP_RE = re.compile(r"\b(?:safety|as[\s\-]*treated|all\s+treated)\b", re.I)
_ALLOWED_BASIS = {"planned", "actual", "arm", "other"}


def classify_treatment_variable(name: str) -> dict[str, Any] | None:
    """Return classification metadata if ``name`` is a standard ADaM treatment variable."""
    upper = str(name or "").strip().upper()
    for pattern, basis, is_numeric in _TRT_PATTERNS:
        m = pattern.match(upper)
        if m:
            period = int(m.group(1)) if m.groups() else None
            return {"variable": upper, "basis": basis, "period": period, "is_numeric": is_numeric}
    return None


def _define_var_map(define: dict[str, Any] | None) -> dict[tuple[str, str], dict[str, Any]]:
    mapping: dict[tuple[str, str], dict[str, Any]] = {}
    for ds in (define or {}).get("datasets") or []:
        ds_name = str(ds.get("name") or "").upper()
        for var in ds.get("variables") or []:
            var_name = str(var.get("name") or "").upper()
            if ds_name and var_name:
                mapping[(ds_name, var_name)] = var
    return mapping


def _non_total_shell_groups(shell: dict[str, Any] | None) -> list[str]:
    groups = (shell or {}).get("treatment_groups") or []
    return [g.strip() for g in groups if isinstance(g, str) and g.strip() and not _TOTAL_HEADER_RE.match(g.strip())]


def _normalize_label(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text or "").casefold()).strip()


def _map_levels_to_shell_groups(levels: list[str], shell_groups: list[str]) -> dict[str, str] | None:
    """Check whether every observed non-missing level maps unambiguously to one Shell treatment group."""
    if not levels or not shell_groups:
        return None
    norm_shell = {g: _normalize_label(g) for g in shell_groups}
    mapping: dict[str, str] = {}
    for lvl in levels:
        if lvl == "<MISSING>":
            continue
        nlvl = _normalize_label(lvl)
        if not nlvl:
            continue
        # 1. Exact normalized match
        exact = [g for g, ng in norm_shell.items() if ng == nlvl]
        if len(exact) == 1:
            mapping[lvl] = exact[0]
            continue
        # 2. Substring / prefix match (e.g. "KarXT 100mg" -> "KarXT", "Placebo" -> "Placebo")
        sub = [g for g, ng in norm_shell.items() if ng and (ng in nlvl or nlvl in ng)]
        if len(sub) == 1:
            mapping[lvl] = sub[0]
            continue
        return None
    if not mapping:
        return None
    # Every Shell group should be represented by at least one mapped level
    if not set(shell_groups) <= set(mapping.values()):
        return None
    return mapping


def build_treatment_context(
    task_payload: dict[str, Any],
    *,
    prior_spec: dict[str, Any] | None = None,
    current_spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Discover all treatment candidates across task datasets and surface clinical selection cues."""
    schemas = task_payload.get("schemas") or {}
    define_map = _define_var_map(task_payload.get("define"))
    shell = task_payload.get("shell") or {}
    shell_headers = list(shell.get("treatment_groups") or [])
    shell_non_total = _non_total_shell_groups(shell)

    candidates: list[dict[str, Any]] = []
    for ds_name, schema in schemas.items():
        if not isinstance(schema, dict):
            continue
        for field in schema.get("variables") or []:
            info = classify_treatment_variable(field.get("name", ""))
            if not info or info["is_numeric"]:
                continue
            profile = field.get("profile") if isinstance(field.get("profile"), dict) else {}
            levels = [lvl for lvl in (profile.get("levels") or []) if lvl != "<MISSING>"]
            dvar = define_map.get((ds_name.upper(), field["name"].upper()), {})
            candidate: dict[str, Any] = {
                "dataset": ds_name,
                "variable": field["name"],
                "basis": info["basis"],
                "period": info["period"],
                "label": field.get("label") or dvar.get("label") or "",
                "observed_levels": levels,
                "values_omitted": bool(profile.get("values_omitted", False)),
            }
            if dvar.get("origin"):
                candidate["define_origin"] = dvar["origin"]
            if dvar.get("derivation"):
                candidate["define_derivation"] = dvar["derivation"]
            if dvar.get("codelist_values"):
                candidate["define_codelist"] = dvar["codelist_values"]
            candidates.append(candidate)

    # Sort deterministically: ADSL first, then planned/actual, then period ascending
    candidates.sort(key=lambda c: (
        0 if c["dataset"].upper() == "ADSL" else 1,
        c["dataset"],
        0 if c["period"] is not None else 1,
        c["period"] or 99,
        0 if c["basis"] == "planned" else 1,
        c["variable"],
    ))

    # Population cue
    pop_text = " ".join(filter(None, [
        shell.get("analysis_population"),
        (shell.get("title") or {}).get("population"),
        (shell.get("title") or {}).get("text"),
    ]))
    population_cue = (
        "itt_or_randomized" if _ITT_POP_RE.search(pop_text)
        else "safety_or_treated" if _SAFETY_POP_RE.search(pop_text)
        else "unspecified"
    )

    # Detect equivalent planned groups across periods / ARM when all map cleanly to Shell treatment headers
    planned_mapped: list[tuple[dict[str, Any], dict[str, str]]] = []
    for cand in candidates:
        if cand["basis"] != "planned" or cand["values_omitted"]:
            continue
        level_map = _map_levels_to_shell_groups(cand["observed_levels"], shell_non_total)
        if level_map is not None:
            planned_mapped.append((cand, level_map))

    equivalent_planned: dict[str, Any] | None = None
    if population_cue == "itt_or_randomized" and len(planned_mapped) >= 2:
        # Prefer earliest period TRT01P if present, else first ADSL planned candidate
        ranked = sorted(
            planned_mapped,
            key=lambda pair: (
                0 if pair[0]["dataset"].upper() == "ADSL" else 1,
                0 if pair[0]["period"] is not None else 1,
                pair[0]["period"] or 99,
                pair[0]["variable"],
            ),
        )
        earliest, earliest_map = ranked[0]
        equivalent_planned = {
            "applicable": True,
            "earliest_candidate": f"{earliest['dataset']}.{earliest['variable']}",
            "period": earliest["period"],
            "equivalent_variables": [f"{c['dataset']}.{c['variable']}" for c, _ in ranked],
            "shell_groups": shell_non_total,
            "suggested_display_labels": earliest_map,
            "note": (
                "ITT/随机人群表若无相反的表级指令，多个计划治疗变量均可完整映射到相同的 Shell 展示组，"
                f"默认可优先核查最早可代表这些组的计划治疗变量 {earliest['dataset']}.{earliest['variable']}。"
            ),
        }

    prior_treatment = None
    for src_label, src_spec in (("current", current_spec), ("prior_approved", prior_spec)):
        if not isinstance(src_spec, dict):
            continue
        trt = (src_spec.get("analysis") or {}).get("treatment")
        if isinstance(trt, dict) and trt.get("dataset") and trt.get("variable"):
            prior_treatment = {
                "source": src_label,
                "dataset": trt["dataset"],
                "variable": trt["variable"],
                **({"selection": trt["selection"]} if isinstance(trt.get("selection"), dict) else {}),
            }
            if src_label == "prior_approved":
                break

    return {
        "shell_treatment_headers": shell_headers,
        "shell_non_total_groups": shell_non_total,
        "population_cue": population_cue,
        "candidates": candidates,
        "multi_candidate": len(candidates) > 1,
        "equivalent_planned_groups": equivalent_planned,
        "prior_treatment": prior_treatment,
    }


def validate_treatment_selection(
    spec: dict[str, Any],
    task_payload: dict[str, Any],
    *,
    prior_spec: dict[str, Any] | None = None,
) -> list[str]:
    """Validate optional ``analysis.treatment.selection`` against dataset profiles, period, and Shell headers.

    Raises ``HarnessError("TREATMENT_SELECTION_INVALID", ...)`` on structural or semantic violations.
    Returns non-blocking warning messages (if any) when ``selection`` is omitted on multi-candidate tables.
    """
    analysis = spec.get("analysis") if isinstance(spec, dict) else None
    treatment = analysis.get("treatment") if isinstance(analysis, dict) else None
    if not isinstance(treatment, dict):
        return []

    dataset = treatment.get("dataset")
    variable = treatment.get("variable")
    selection = treatment.get("selection")
    errors: list[str] = []
    if selection is not None and not isinstance(selection, dict):
        raise HarnessError("TREATMENT_SELECTION_INVALID", "analysis.treatment.selection 必须是 JSON 对象。")

    prior_trt = ((prior_spec or {}).get("analysis") or {}).get("treatment") or {}
    if (prior_trt.get("dataset") and prior_trt.get("variable")
            and (prior_trt["dataset"], prior_trt["variable"]) != (dataset, variable)):
        reason = (selection or {}).get("change_reason")
        if not isinstance(reason, str) or not reason.strip():
            errors.append(
                f"治疗变量从先前已批准的 {prior_trt['dataset']}.{prior_trt['variable']} 变更为 "
                f"{dataset}.{variable}，请在 selection.change_reason 中说明变更理由及依据。"
            )
    if selection is None:
        if errors:
            raise HarnessError("TREATMENT_SELECTION_INVALID", "治疗分组变量选择校验未通过。", errors=errors)
        return []

    info = classify_treatment_variable(str(variable or ""))
    basis = selection.get("basis")
    if basis is not None:
        if not isinstance(basis, str) or basis not in _ALLOWED_BASIS:
            errors.append(f"selection.basis 必须是 {sorted(_ALLOWED_BASIS)} 之一。")
        elif info is not None and basis in {"planned", "actual"} and info["basis"] != basis:
            errors.append(
                f"所选变量 {dataset}.{variable} 属于 {info['basis']} 治疗变量，与 selection.basis='{basis}' 冲突。"
            )

    period = selection.get("period")
    if period is not None:
        if type(period) is not int or period < 1:
            errors.append("selection.period 必须是正整数或 null。")
        elif info is not None and info["period"] is not None and info["period"] != period:
            errors.append(
                f"所选变量 {dataset}.{variable} 对应第 {info['period']} 期，与 selection.period={period} 冲突。"
            )

    display_labels = selection.get("display_labels")
    if display_labels is not None:
        if not isinstance(display_labels, dict) or not display_labels:
            errors.append("selection.display_labels 提供时必须是非空对象（原始治疗值 -> Shell 展示组名）。")
        else:
            schema = (task_payload.get("schemas") or {}).get(dataset or "", {})
            var_field = next((v for v in schema.get("variables", []) if v.get("name") == variable), None)
            profile = (var_field or {}).get("profile") if isinstance(var_field, dict) else None
            observed = None
            if isinstance(profile, dict) and not profile.get("values_omitted") and profile.get("levels"):
                observed = {str(lvl) for lvl in profile["levels"] if lvl != "<MISSING>"}
            shell_groups = _non_total_shell_groups(task_payload.get("shell"))
            shell_group_cf = {_normalize_label(g) for g in shell_groups}
            for raw_val, target_label in display_labels.items():
                if not isinstance(raw_val, str) or not raw_val.strip() or not isinstance(target_label, str) or not target_label.strip():
                    errors.append("selection.display_labels 的键与值都必须是非空字符串。")
                    continue
                if observed is not None and raw_val not in observed:
                    errors.append(
                        f"selection.display_labels 的原始取值 {raw_val!r} 不在 {dataset}.{variable} 冻结数据取值 {sorted(observed)} 中；"
                        "不要把基线类别或额外标签拼入治疗原始值。"
                    )
                if shell_group_cf and _normalize_label(target_label) not in shell_group_cf:
                    # Also allow substring match against any Shell header (e.g., group part of multi-level header)
                    all_headers_norm = {_normalize_label(h) for h in (task_payload.get("shell") or {}).get("treatment_groups") or []}
                    target_norm = _normalize_label(target_label)
                    if not any(target_norm == h or target_norm in h for h in all_headers_norm):
                        errors.append(
                            f"selection.display_labels 的目标展示组 {target_label!r} 未匹配当前 Shell 治疗组表头 {shell_groups}。"
                        )

    evidence = selection.get("evidence")
    if evidence is not None:
        if not isinstance(evidence, list) or not evidence:
            errors.append("selection.evidence 提供时必须是非空数组，每项须含 source 与 location。")
        else:
            for idx, item in enumerate(evidence):
                if (not isinstance(item, dict)
                        or not isinstance(item.get("source"), str) or not item["source"].strip()
                        or not isinstance(item.get("location"), str) or not item["location"].strip()):
                    errors.append(f"selection.evidence[{idx}] 必须包含非空 source 和 location。")
                elif "quote" in item and not isinstance(item["quote"], str):
                    errors.append(f"selection.evidence[{idx}].quote 必须是字符串。")

    if errors:
        raise HarnessError("TREATMENT_SELECTION_INVALID", "治疗分组变量选择校验未通过。", errors=errors)
    return []
