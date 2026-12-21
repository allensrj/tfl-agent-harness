"""Checks on displayed values shared by direct PDF and report-spec paths."""
import re
from collections import Counter

from .row_labels import label_text, normalize_row_label
from .shell_parser import output_kind
from .statistical_checks import RATIO, as_count, _AE_PLACEHOLDER_RE, _AE_SEVERITY_CHILD_RE


def check_listing_days(data, columns, headers):
    number = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?"
    for col, header in zip(columns, headers):
        day = re.search(r"\bstudy\s*days?\b|\bA(?:ST|EN)?DY\b", header, re.I)
        if not day:
            continue
        standalone = re.fullmatch(r"(?:study\s*days?|A(?:ST|EN)?DY)\s*(?:\[\d+\])?", header.strip(), re.I)
        for i, value in enumerate(data[col], 1):
            text = label_text(value).strip()
            tokens = re.findall(rf"\(\s*({number})\s*\)", text)
            if standalone and isinstance(value, str) and re.fullmatch(number + r"\*?", text):
                tokens.append(text.rstrip("*"))
            if any(re.search(r"[Ee.]", token) for token in tokens):
                raise ValueError(f"第 {i} 行 {col} 的 Study Day 必须显示为完整整数，检测到科学计数法或小数。"
                                 "检查日期差和输出宽度，SAS 可使用 strip(put(day,best32.))。")


def check_max_severity(data, columns, stubs, context, warnings):
    """Only consecutive, distinct categories immediately under a counted parent."""
    if re.search(r"\b(?:not|except|exclude)\s+(?:the\s+)?(?:max(?:imum)?|worst|highest)\b", context, re.I):
        return
    if not re.search(r"\b(?:max(?:imum)?|worst|highest)\s+(?:(?:ae|toxicity|adverse event)\s+)?"
                     r"(?:severity|aesev|grade)\b", context, re.I):
        return
    labels = [normalize_row_label(x) for x in data[columns[stubs-1]]]
    for start, label in enumerate(labels):
        if not label or _AE_SEVERITY_CHILD_RE.fullmatch(label):
            continue
        end = start + 1
        while end < len(labels) and _AE_SEVERITY_CHILD_RE.fullmatch(labels[end]):
            if any(label_text(data[c][end]).strip() for c in columns[:stubs-1]):
                break
            end += 1
        levels = labels[start+1:end]
        if len(set(levels)) != len(levels) or len(levels) < 2:
            continue
        if not (all(re.fullmatch(r"grade\s*[1-5]", x) for x in levels)
                or set(levels) <= {"mild", "moderate", "severe", "life threatening", "life-threatening", "fatal"}):
            continue
        for col in columns[stubs:]:
            total, *parts = [as_count(x) for x in data[col][start:end]]
            if total and None not in parts and not any(parts):
                warnings.append(f"{col} 第 {start+1} 行最高等级子项全零，请确认等级缺失、编码与筛选。")
            if total is not None and None not in parts and sum(parts) > total:
                raise ValueError(f"{col} 第 {start+1} 行人数 {total}，第 {start+2}–{end} 行互斥最高严重程度合计 "
                                 f"{sum(parts)} 超过父行。请在当前层级按受试者取最高等级，"
                                 "将严重程度放入去重键（如 NODUPKEY）仍会重复计人。")


def event_count_warning(data, columns, stubs):
    """An exact match across multiple populated arms is suspicious, not a proof."""
    subjects, events = {}, {}
    for i, raw in enumerate(data[columns[stubs-1]]):
        label = re.sub(r"\s*\[\d+\]$", "", normalize_row_label(raw))
        match = re.fullmatch(r"(at least one|number of|total number of) (teae|ae|adverse event|event)s?", label)
        if not match:
            continue
        values = tuple(as_count(data[c][i]) for c in columns[stubs:])
        if None in values or sum(v > 0 for v in values) < 2:
            continue
        key = match[2], values
        if match[1] == "at least one":
            subjects[key] = i+1
        else:
            events[key] = i+1
    return [f"第 {events[key]} 行事件数与第 {subjects[key]} 行至少一次事件的人数逐列相同。"
            "请核对是否误按受试者去重，可用 event_count 和 event_key 独立复算。"
            for key in events if key in subjects]


def display_diagnostics(data, columns, shell, display, limits, *, annotation=None, schemas=None):
    table = shell.get("table") or {}
    headers = [str(c.get("header") or "") for c in table.get("columns", ())]
    if output_kind(shell) == "Listing":
        from .listing_checks import listing_diagnostics, listing_date_columns
        check_listing_days(data, columns, headers)
        warnings = listing_diagnostics(data, columns, headers)
        warnings.extend(listing_date_columns(data, columns, headers, table))
        for position in display.get("required_listing_columns", []):
            col = columns[position-1]
            if not any(normalize_row_label(x) not in {"", ".", "-", "--", "n/a", "na", "ne"} for x in data[col]):
                from ..diagnostics import ValidationIssue
                raise ValidationIssue("LISTING_REQUIRED_EMPTY", f"获批必填列 {col} 全空，核对字段选择及关联键。", column=col)
        return warnings
    stubs = int(table.get("row_label_columns") or 1)
    if stubs >= len(columns):
        return []
    note = shell.get("programming_note") or ""
    title = shell.get("title") or {}
    context = " ".join(str(item or "") for item in (
        title.get("text") if isinstance(title, dict) else title, display.get("title"), note,
    ))
    warnings = check_child_counts(data, columns, stubs, display)
    warnings.extend(event_count_warning(data, columns, stubs))
    check_max_severity(data, columns, stubs, context, warnings)
    if display.get("allow_all_zero"):
        return warnings
    rows = [r.get("cells", []) for r in table.get("rows", ()) if not r.get("is_header")]
    warnings.extend(visit_coverage_warning(data, columns, shell, schemas))
    values = columns[stubs:]
    if limits and display.get("check_subject_counts"):
        # Comparable required arm columns only. Leave optional/comparison columns alone.
        for j, col in enumerate(columns[stubs:], stubs):
            if not limits.get(col) or any(label_text(v).strip() for v in data[col]):
                continue
            if any(len(r) > j and re.fullmatch(r"x+(?:\s*/\s*x+)?\s*\(x+(?:\.x+)?%?\)",
                                                label_text(r[j]).strip(), re.I) for r in rows):
                if any(limits.get(c) and any(label_text(v).strip() for v in data[c]) for c in values):
                    raise ValueError(f"{col} 表头 N={limits[col]} 且 Shell 要求人数及百分比，但整列为空。"
                                     "检查分组键、转置与列映射，零例请显式输出 0。")
    vectors = Counter()
    distinct = set()
    for row in zip(*(data[c] for c in columns)):
        vector = tuple(label_text(x).strip() for x in row[stubs:])
        if any((m := RATIO.fullmatch(v)) and int(m[1]) for v in vector):
            vectors[vector] += 1
            distinct.add(tuple(map(normalize_row_label, row[:stubs])))
    if len(vectors) == 1 and len(distinct) >= 5:
        warnings.append("多个不同分组的非零比率逐列完全相同，请复核行序号是否重置、连接键及分母。")
    qc = ((annotation or {}).get("analysis") or {}).get("qc_rules") or {}
    if (not qc.get("categories") and not re.search(r"\b(?:top|first)\s+\d+\b", context, re.I)
            and any(_AE_PLACEHOLDER_RE.fullmatch(normalize_row_label(c)) for r in rows for c in r[:stubs])):
        if len(data[columns[0]]) <= len(rows):
            warnings.append("动态分类行数未超过 Shell 示例。请确认未截取前几项或将其余类别并入末项，"
                            "可用 analysis.qc_rules.categories 按获批人群复算。")
    from ..specs import extract_programming_note_visits
    if re.search(r"\bshift\b", context, re.I):
        # A zero matrix can be legitimate for a visit without evaluable subjects.
        totals = []
        for i, label in enumerate(data[columns[stubs-1]]):
            if normalize_row_label(label) == "total":
                counts = [as_count(data[c][i]) for c in values]
                if None not in counts:
                    totals.append((i+1, sum(counts)))
        empty = [str(i) for i, total in totals if total == 0]
        if empty and any(total for _, total in totals):
            warnings.append("Shift 表部分分块 Total 全零（行 " + "、".join(empty[:5]) +
                            "），请复核有效访视、基线配对和分组键。")
    visits = extract_programming_note_visits(note)
    if len(visits) >= 2:
        planned = {normalize_row_label(v) for v in visits}
        actual = {normalize_row_label(v) for c in columns[:stubs] for v in data[c]}
        extras = {v for v in actual - planned if re.fullmatch(r"(?:week|month|cycle|visit)\s*\d+|end of treatment", v)}
        extras -= {normalize_row_label(c) for r in rows for c in r[:stubs]}
        if extras:
            warnings.append("展示含编程说明列表以外的访视，请复核是否获批：" + "、".join(sorted(extras)[:5]))
    return warnings


def parameter_digits(note, parameters):
    """Only resolve unambiguous explicit d assignments to catalogued parameter codes."""
    clauses = re.findall(r"\bd\s*=\s*([0-3]\s+for\s+[^.;]+)", note, re.I)
    if not clauses:
        return {}
    codes = {code for code, _ in parameters}
    digits = {}
    default = None
    for item in re.split(r"(?:,\s*(?:and\s+)?|\s+and\s+)(?=[0-3]\s+for\b)", ", ".join(clauses), flags=re.I):
        match = re.fullmatch(r"([0-3])\s+for\s+(.+)", item.strip(), re.I)
        if not match:
            return {}
        d, targets = int(match[1]), match[2]
        if re.fullmatch(r"(?:(?:all|the)\s+)?other\s+(?:listed\s+)?(?:tests|parameters)", targets, re.I):
            if default is not None:
                return {}
            default = d
            continue
        for code in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", targets, flags=re.I):
            if code not in codes or code in digits:
                return {}
            digits[code] = d
    if default is not None:
        for code in codes:
            digits.setdefault(code, default)
    return digits


def check_parameter_digits(data, columns, stubs, note, parameters, stat_labels):
    from .rounding_rules import decimal_places

    digits = parameter_digits(note, parameters)
    if not digits:
        return
    aliases = {}
    for code, name in parameters:
        for alias in (code, name, re.sub(r"\s*\([^()]+\)$", "", name)):
            key = normalize_row_label(alias)
            aliases.setdefault(key, set()).add(code)
    active = None
    for i, row in enumerate(zip(*(data[c] for c in columns)), 1):
        labels = [normalize_row_label(v) for v in row[:stubs]]
        hits = set().union(*(aliases.get(label, set()) for label in labels if label))
        if hits:
            active = next(iter(hits)) if len(hits) == 1 else None
        elif stubs > 1 and labels[0]:
            active = None
        stat = labels[-1]
        if active not in digits or stat not in stat_labels:
            continue
        d = digits[active]
        for col, val in zip(columns[stubs:], row[stubs:]):
            rendered = label_text(val)
            places = decimal_places(rendered)
            for j, actual in enumerate(places):
                raw = stat.startswith(("min", "max")) or (stat == "median (min, max)" and j > 0)
                expected = d if raw else d + 1
                if actual != expected:
                    hint = ""
                    if len(rendered.strip()) <= 2 and stat in {
                        "mean (sd)", "median (q1, q3)", "median (min, max)", "min, max", "q1, q3"
                    }:
                        hint = "疑似 SAS 未显式声明 LENGTH 导致 RETAIN/空串初始化被截断为 $1。"
                    raise ValueError(f"{active} 第 {i} 行 {col} {stat} 精度不符，编程说明 d={d}，"
                                     f"按 rounding_rule 应为 {expected} 位小数，实际 {actual} 位（实际值={rendered!r}）。"
                                     f"{hint}请逐参数设置精度并保留尾零。")


def check_child_counts(data, columns, stubs, display):
    """Indentation alone is a review signal. Enforce equality only for approved partitions."""
    from ..diagnostics import ValidationIssue

    raw = [label_text(v).expandtabs(4) for v in data[columns[stubs-1]]]
    depths = [len(v) - len(v.lstrip()) for v in raw]
    labels = [normalize_row_label(v) for v in raw]
    warnings = []
    required = display.get("required_row_blocks") or {}
    partitions = {normalize_row_label(p): [normalize_row_label(c) for c in required[p]]
                  for p in display.get("exhaustive_row_blocks", [])}
    found = set()
    for i, label in enumerate(labels):
        if not label:
            continue
        j = i + 1
        while j < len(raw) and (not labels[j] or depths[j] > depths[i]):
            j += 1
        descendants = [k for k in range(i+1, j) if labels[k]]
        level = min((depths[k] for k in descendants), default=None)
        children = [k for k in descendants if depths[k] == level]
        explicit = label in partitions
        if explicit:
            found.add(label)
            if [labels[k] for k in children] != partitions[label]:
                raise ValidationIssue("PARTITION_LABELS", f"第 {i+1} 行的直接子行与获批完整分类不一致。", row=i+1)
        elif len(children) < 2:
            continue
        for c in columns[stubs:]:
            parent = as_count(data[c][i])
            pieces = [as_count(data[c][k]) for k in children]
            if parent is None or None in pieces:
                if explicit and any(label_text(data[c][k]).strip() for k in [i, *children]):
                    warnings.append(f"{c} 第 {i+1} 行含非计数，未核验完整分区。")
                continue
            if explicit and parent != sum(pieces):
                raise ValidationIssue("PARTITION_TOTAL", f"{c} 第 {i+1} 行完整互斥分类合计 {sum(pieces)} 与父行 {parent} 不一致。"
                                      "核对分类编码、缺失组和按受试者去重。",
                                      column=c, row=i+1, actual=sum(pieces), expected=parent)
            if parent and not any(pieces) and not display.get("allow_all_zero"):
                warnings.append(f"{c} 第 {i+1} 行父项有计数但子项全零，核对分类取值、大小写及空白。")
    if partitions.keys() - found:
        raise ValidationIssue("PARTITION_MISSING", "无法定位获批完整分区，请核对父行标签。")
    return warnings


def visit_coverage_warning(data, columns, shell, schemas):
    """An AVISITN filter does not by itself require rows for all eligible visits."""
    if output_kind(shell) == "Listing":
        return []
    note = shell.get("programming_note") or ""
    requested = set()
    for values in re.findall(r"\bAVISITN\s*(?:in\s*)?\((\s*\d+(?:[\s,]+\d+)*\s*)\)", note, re.I):
        requested.update(map(int, re.findall(r"\d+", values)))
    ranges = [(int(a), int(b)) for a, b in re.findall(
        r"\bAVISITN\s+(?:between\s+)?(\d+)\s*(?:to|through|-|and)\s*(\d+)", note, re.I)]
    ranges.extend((int(a), int(b)) for a, b in re.findall(
        r"\b(\d+)\s*<=\s*AVISITN\s*<=\s*(\d+)\b", note, re.I))
    if not requested and not ranges:
        return []
    by_number = {}
    for schema in (schemas or {}).values():
        for row in schema.get("analysis_catalog", {}).get("visits", {}).get("values", []):
            number = row.get("AVISITN")
            try:
                number = float(number)
            except (ValueError, TypeError):
                continue
            label = normalize_row_label(row.get("AVISIT"))
            if label and (number in requested or any(a <= number <= b for a, b in ranges)):
                by_number.setdefault(number, set()).add(label)
    stubs = int(shell["table"].get("row_label_columns") or 1)
    actual = {normalize_row_label(v) for c in columns[:stubs] for v in data[c]}
    names = {next(iter(v)) for v in by_number.values() if len(v) == 1}
    # Composite stubs may place the visit before or after the parameter.
    # Use whole components so Day 1 cannot match Day 10.
    actual.update(part for v in tuple(actual) for part in re.split(r"\s+[-/|]\s+|,\s+", v))
    if names & actual and names - actual:
        missing = sorted(int(n) for n, labels in by_number.items()
                         if len(labels) == 1 and labels.isdisjoint(actual) and n.is_integer())
        return [f"AVISITN 范围内有 {len(names - actual)} 个访视未见同名行（编号示例 {missing[:8]}），"
                "请核对无数据访视、别名和展开范围。"]
    return []
