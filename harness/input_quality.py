"""Input checks expose column names and issue classes, never observed values or keys."""
from __future__ import annotations

from collections import Counter
from decimal import Decimal, InvalidOperation


def normalize_code(value, numeric=False):
    text = str(value).strip()
    if numeric:
        try:
            parsed = Decimal(text)
            if parsed.is_finite():
                return parsed
        except InvalidOperation:
            pass
    return text.casefold()


def key_columns(name, definition):
    ordered = sorted((int(v["key_sequence"]), v["name"].upper())
                     for v in definition.get("variables", []) if str(v.get("key_sequence", "")).isdigit())
    if ordered:
        return [field for _, field in ordered]
    return ["USUBJID"] if name == "ADSL" else []


def inspect_dataset(schema, definition, data, missing):
    name = schema["dataset"]
    columns = {v["name"].upper(): v for v in schema["variables"]}
    defined = {v["name"].upper(): v for v in definition.get("variables", [])}
    values = {k.upper(): col for k, col in data.items()}
    issues = []

    def issue(code, *fields):
        issues.append({"code": code, "variables": list(fields)})

    if not definition:
        issue("DATASET_NOT_IN_DEFINE")
    if schema["row_count"] == 0:
        issue("EMPTY_DATASET")
    for var in sorted(defined.keys() - columns.keys()):
        issue("MISSING_VARIABLE", var)
    if definition:
        for var in sorted(columns.keys() - defined.keys()):
            issue("VARIABLE_NOT_IN_DEFINE", var)
    keys = key_columns(name, definition)
    if keys and not set(keys) <= values.keys():
        issue("MISSING_KEY_COLUMN", *keys)
    elif keys:
        seen = set()
        has_missing = duplicate = False
        for key in zip(*(values[k] for k in keys)):
            if any(missing(v) for v in key):
                has_missing = True
            elif key in seen:
                duplicate = True
            else:
                seen.add(key)
        if has_missing:
            issue("MISSING_KEY", *keys)
        if duplicate:
            issue("DUPLICATE_KEY", *keys)
    for var, column in columns.items():
        field = defined.get(var, {})
        numeric = column.get("type") not in ("string", "string_ref", None)
        expected = field.get("data_type", "").lower()
        if (numeric and expected in {"text", "string"}) or (not numeric and expected in {"integer", "float", "double"}):
            issue("TYPE_MISMATCH", var)
        codes = field.get("codelist_values") or []
        if not codes or var not in values:
            continue
        if not numeric:
            column["controlled_codes"] = codes
            column["display_labels"] = [v["decode"] for v in field.get("codelist_items", ()) if v.get("decode")]
        exact = set(codes)
        normalized = {normalize_code(v, numeric) for v in codes}
        labels = {normalize_code(v["decode"]) for v in field.get("codelist_items", ()) if v.get("decode")}
        problems = set()
        if len(normalized) < len(exact):
            problems.add("AMBIGUOUS_CODELIST")
        for value in values[var]:
            if missing(value) or str(value) in exact:
                continue
            if normalize_code(value, numeric) in normalized:
                if not numeric:
                    problems.add("CODE_CASE_OR_SPACE")
            elif normalize_code(value) in labels:
                problems.add("DECODE_AS_CODE")
            else:
                problems.add("UNDEFINED_CODE")
        if "CODE_CASE_OR_SPACE" in problems:
            column["code_variants"] = True
        if problems & {"UNDEFINED_CODE", "DECODE_AS_CODE"} and column.get("profile"):
            column["profile"].update(levels=[], values_omitted=True)
        for problem in sorted(problems):
            issue(problem, var)
    return {"dataset": name, "rows": schema["row_count"], "columns": len(columns),
            "key": keys, "issues": issues}


def quality_report(snapshot, schemas, definitions, untracked):
    reports = [s["input_quality"] for s in schemas.values()]
    missing = sorted(set(definitions) - schemas.keys())
    counts = Counter(issue["code"] for report in reports for issue in report["issues"])
    if missing:
        counts["DEFINED_DATASET_MISSING"] = len(missing)
    if untracked:
        counts["UNTRACKED_SHELL"] = len(untracked)
    return {"snapshot": snapshot, "summary": {"datasets": len(reports), "issues": sum(counts.values()),
            "by_code": dict(counts)}, "datasets": reports, "missing_datasets": missing,
            "untracked_shells": untracked}


def literal_conflict(field, value, transforms=()):
    """Reject a known label or wrong spelling, without outlawing valid zero-count categories."""
    if not isinstance(value, str) or not value.strip() or not field.get("controlled_codes"):
        return None
    codes = set(field["controlled_codes"])
    labels = set(field.get("display_labels", []))
    for transform in transforms:
        codes = {transform(v) for v in codes}
        labels = {transform(v) for v in labels}
    if value in codes:
        return None
    normalized = normalize_code(value)
    if any(normalize_code(v) == normalized for v in codes):
        return "筛选常量与 Define 编码的大小写或首尾空格不一致"
    if any(normalize_code(v) == normalized for v in labels):
        return "筛选常量使用了 Define 展示标签，请改用受控编码"
    return None


ISSUE_LABELS = {
    "MISSING_KEY_COLUMN": "缺少主键列",
    "MISSING_KEY": "主键含缺失值",
    "DUPLICATE_KEY": "存在重复主键",
    "EMPTY_DATASET": "数据集为空",
    "MISSING_VARIABLE": "Define 已定义，数据中缺失",
    "VARIABLE_NOT_IN_DEFINE": "数据中存在，Define 未定义",
    "DATASET_NOT_IN_DEFINE": "Define 缺少数据集",
    "TYPE_MISMATCH": "变量类型不一致",
    "AMBIGUOUS_CODELIST": "受控编码标准化后存在歧义",
    "CODE_CASE_OR_SPACE": "实际值与编码的大小写或空格不一致",
    "DECODE_AS_CODE": "实际值疑似使用了展示标签",
    "UNDEFINED_CODE": "存在受控列表之外的值",
    "DEFINED_DATASET_MISSING": "Define 中的数据集未提供",
    "UNTRACKED_SHELL": "表壳未列入 Tracker",
}


def render_report(report):
    from html import escape

    summary = report["summary"]
    sections = []
    for dataset in report["datasets"]:
        issues = "".join(
            f'<li>{escape(ISSUE_LABELS[item["code"]])} <code>{escape(", ".join(item["variables"]))}</code></li>'
            for item in dataset["issues"]
        )
        keys = escape(", ".join(dataset["key"])) or "未指定，未检查重复键"
        rows = dataset["rows"] if dataset["rows"] is not None else "未知"
        sections.append(f'<section><h2>{escape(dataset["dataset"])}</h2><p>{rows} 行 · {dataset["columns"]} 列 · 主键 {keys}</p>'
                        f'<ul>{issues}</ul></section>')
    for field, code in (("missing_datasets", "DEFINED_DATASET_MISSING"), ("untracked_shells", "UNTRACKED_SHELL")):
        if report[field]:
            sections.append(f'<section><h2>{ISSUE_LABELS[code]}</h2>{escape("、".join(report[field]))}</section>')
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>输入数据质量报告</title><style>
body{{max-width:940px;margin:32px auto;padding:0 18px;font:16px/1.6 system-ui;color:#15334c;background:#f6f8fa}}
section{{background:white;border:1px solid #dce6ef;padding:14px 24px;margin:14px 0;border-radius:10px}}
h2,p{{margin:4px 0}}h2{{font-size:18px}}code{{overflow-wrap:anywhere}}li{{color:#92400e}}
</style><h1>输入数据质量报告</h1><p>{summary["datasets"]} 个数据集 · {summary["issues"]} 项提示</p>
<p>请在标注前核对相关变量和编码。检查范围限于已提供的元数据、主键和受控编码，不能替代统计复核。</p>
<code>{escape(report["snapshot"])}</code>{"".join(sections)}</html>"""
