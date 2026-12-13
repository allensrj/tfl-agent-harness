"""Verify relationships visible in one output without guessing a study's analysis rules."""

import re
from decimal import Decimal
from itertools import groupby
from numbers import Real

from .row_labels import label_text, normalize_row_label
from .shell_parser import column_header_parts

NUM = r"[-+]?\d+(?:\.\d+)?"
CI_PATTERNS = (
    re.compile(rf"(?:{NUM}\s*)?\(\s*({NUM})\s*(?:,|to)\s*({NUM})\s*\)", re.I),
    re.compile(rf"(?:{NUM}\s*)?\[\s*({NUM})\s*(?:,|to)\s*({NUM})\s*\]", re.I),
)
RATIO = re.compile(rf"(\d+)\s*/\s*(\d+)\s*\(\s*({NUM})\s*%?\s*\)")
COUNT = re.compile(r"(\d+)(?:\s*\(\s*[-+]?\d+(?:\.\d+)?\s*%?\s*\))?(?:\s*\[\s*\d+\s*\])?")
SUBJECT_PERCENT = re.compile(rf"([-+]?\d+)\s*\(\s*({NUM})\s*%?\s*\)(?:\s*\[\s*([-+]?\d+)\s*\])?")
_NON_SUBJECT_SUMMARY = re.compile(
    r"(?:^|[:/]|\s[-–—])\s*(?:(?:arithmetic |geometric |ls |least squares )?mean|"
    r"median|sd|se|min(?:imum)?|max(?:imum)?|q1|q3|(?:\d+th )?percentile|"
    r"(?:\d+(?:\.\d+)?% )?(?:ci|confidence interval))(?=\W|$)|\bmean\s*\(\s*s[de]\s*\)", re.I,
)
_EVENT_ONLY_LABEL = re.compile(
    r"(?:(?:(?:total )?number of |total )?(?:(?:treatment[- ]emergent|adverse|serious|related) )*"
    r"(?:events|episodes|occurrences|aes|teaes)|event count|(?:exposure.adjusted )?event rate)(?:\s*\([ne]\))?",
    re.I,
)


def subject_percent_cell(value, labels):
    label = next((str(label).strip() for label in reversed(labels) if str(label or "").strip()), "")
    if _NON_SUBJECT_SUMMARY.search(label):
        return None
    match = SUBJECT_PERCENT.fullmatch(value)
    if match and match[3] is None and _EVENT_ONLY_LABEL.fullmatch(label):
        return None
    return match

# Continuous or model-based summary rows are never additive across treatment arms.
NON_ADDITIVE_LABEL = re.compile(
    r"\b(?:mean|sd|std|se|median|min|max|q1|q3|iqr|p25|p75|percentile|"
    r"geometric|cv|ci|confidence\s+interval|p[\s-]*value|ls\s*mean|"
    r"difference|diff|ratio|hazard|odds|rate|slope|intercept)\b",
    re.I,
)
OVERALL_HEADER = re.compile(
    r"^\s*(?:overall|total|all\s+subjects|all\s+treated|all\s+patients|combined|合计)\b",
    re.I,
)
COMPARISON_HEADER = re.compile(
    r"^\s*(?:p[\s-]*value|comparison|difference|diff\b|ratio\b|vs\.?\b|between)",
    re.I,
)
HEADER_N = re.compile(r"\(?\s*\bN\s*=\s*(?:[x#n]+|\d+|\{N\})\s*\)?", re.I)
COUNT_HEADER = re.compile(r"\s*\bn\s*\(\s*%\s*\)(?:\s*\[[^\]]+\])?\s*$", re.I)
SHIFT_CATEGORY = r"low|normal|high|(?:ab\.?|abnormal)\s*,?\s*(?:ncs|cs)|abnormal|ne|total"
SHIFT_LEAF = re.compile(rf"(?:\s|[/|:])(?P<leaf>{SHIFT_CATEGORY})$", re.I)
SUBTOTAL_HEADER = re.compile(r"\b(?:total|subtotal|overall|combined)\b", re.I)


def as_count(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, Real):
        return int(value) if value >= 0 and float(value).is_integer() else None
    match = COUNT.fullmatch(str(value).strip())
    return int(match[1]) if match else None


def _match_ci(value: str):
    for pattern in CI_PATTERNS:
        match = pattern.fullmatch(value)
        if match:
            return match
    return None


def _overall_group_indices(headers: list[str], stubs: int, total_cols: int) -> list[int] | None:
    """Return column indices [arm1, arm2, ..., overall] when an Overall/Total column partitions the arms."""
    if not headers or len(headers) != total_cols:
        return None
    data_indices = list(range(stubs, total_cols))
    # Exclude trailing comparison/p-value columns when looking for the Overall column.
    while data_indices and COMPARISON_HEADER.match(headers[data_indices[-1]]):
        data_indices.pop()
    if len(data_indices) >= 2 and OVERALL_HEADER.match(headers[data_indices[-1]]):
        return data_indices
    return None


def _arm_header(text):
    text = COUNT_HEADER.sub("", HEADER_N.sub(" ", text))
    return " ".join(re.sub(r"^baseline\b", "", text, flags=re.I).split()).strip(" /|:")


def _arm_blocks(table, headers, stubs, width):
    """Find consecutive arm blocks with the same ordered category leaves."""
    matrix = table.get("matrix") or [row["cells"] for row in table.get("rows", ()) if row.get("is_header")]
    depth = int(table.get("header_rows") or 0)
    parts = column_header_parts(matrix, depth) if depth >= 2 else []
    identities = []
    for index in range(stubs, width):
        header = _arm_header(headers[index]) if len(headers) == width else ""
        if COMPARISON_HEADER.match(header):
            if any(not COMPARISON_HEADER.match(other) for other in headers[index + 1:]):
                return []
            break
        bands = [clean for part in (parts[index] if index < len(parts) else ()) if (clean := _arm_header(part))]
        if len(bands) >= 2:
            arm, leaf = " ".join(bands[:-1]), bands[-1]
        elif match := SHIFT_LEAF.search(header):
            arm, leaf = header[:match.start()].strip(" /|:"), match["leaf"]
        else:
            return []
        if not arm or not leaf:
            return []
        leaf = re.sub(r"\s*,\s*", ", ", leaf.casefold())
        identities.append((arm, leaf, index))
    blocks = []
    for arm, entries in groupby(identities, key=lambda item: item[0]):
        _, leaves, indices = zip(*entries)
        blocks.append((arm, leaves, indices))
    if len(blocks) < 2:
        return []
    leaves = blocks[0][1]
    if len(leaves) < 2 or len(set(leaves)) != len(leaves) or any(block[1] != leaves for block in blocks):
        return []
    return blocks


def _blocks_partition(blocks, columns, group_limits):
    if len(blocks) < 2 or not OVERALL_HEADER.match(blocks[-1][0]):
        return False
    if group_limits:
        limits = [{group_limits[columns[i]] for i in indices if columns[i] in group_limits}
                  for _, _, indices in blocks]
        if any(len(values) > 1 for values in limits):
            return False
        if all(limits):
            ordered = [next(iter(values)) for values in limits]
            return sum(ordered[:-1]) == ordered[-1]
    names = [arm.casefold() for arm, _, _ in blocks[:-1]]
    return len(set(names)) == len(names) and not any(SUBTOTAL_HEADER.search(arm) for arm in names)


def _check_zero_overall(data, columns, arms, overall, stubs):
    for index in overall:
        if not all(value is None or not str(value).strip() or as_count(value) == 0
                   or re.fullmatch(r"0+\.0+", str(value).strip()) for value in data[columns[index]]):
            return
    for row in zip(*(data[name] for name in columns)):
        labels = " ".join(str(value or "").strip() for value in row[:stubs])
        if not NON_ADDITIVE_LABEL.search(labels) and any((as_count(row[i]) or 0) > 0 for i in arms):
            names = "、".join(columns[index] for index in overall)
            raise ValueError(f"Overall/Total 汇总列（{names}）全部为零或空白，但治疗组存在非零计数（all_zero_overall_column）。")


def check_statistical_relationships(data, columns, shell, display, *, group_limits=None):
    table = shell.get("table", {})
    stubs = int(table.get("row_label_columns") or 1)
    headers = [item.get("header", "") for item in table.get("columns", ())]
    blocks = _arm_blocks(table, headers, stubs, len(columns))
    group_indices = _overall_group_indices(headers, stubs, len(columns)) if not blocks else None
    shift_partition = _blocks_partition(blocks, columns, group_limits)
    has_category_total = bool(blocks and blocks[0][1][-1] == "total" and all(
        re.fullmatch(SHIFT_CATEGORY, leaf) for leaf in blocks[0][1][:-1]
    ))
    if has_category_total:
        check_shift_totals(data, columns, stubs, table)
    if not display.get("allow_all_zero"):
        if blocks and OVERALL_HEADER.match(blocks[-1][0]):
            arm_indices = [index for _, _, indices in blocks[:-1] for index in indices]
            _check_zero_overall(data, columns, arm_indices, blocks[-1][2], stubs)
        elif group_indices:
            _check_zero_overall(data, columns, group_indices[:-1], group_indices[-1:], stubs)
    if group_limits is not None and group_indices is not None:
        ordered = [group_limits.get(columns[idx]) for idx in group_indices]
        partition = len(ordered) >= 3 and all(n is not None for n in ordered) and sum(ordered[:-1]) == ordered[-1]
    else:
        partition = group_indices is not None and len(group_indices) >= 3
    checked = 0
    for line, row in enumerate(zip(*(data[name] for name in columns)), 1):
        labels = " ".join(str(value or "").strip() for value in row[:stubs])
        values = [str(value if value is not None else "").strip() for value in row[stubs:]]
        check_ci = bool(re.search(r"\bCI\b|confidence interval", labels, re.I))
        for column, value in zip(columns[stubs:], values):
            limit = (group_limits or {}).get(column)
            header_bound = display.get("percentage_denominator") == "header_n"
            count = subject_percent_cell(value, row[:stubs])
            if header_bound and count:
                if limit is None:
                    raise ValueError(f"{column} 第 {line} 行缺少获批百分比分母 N。")
                check_percentage(int(count[1]), limit, count[2], f"{column} 第 {line} 行")
            if display.get("check_subject_counts") and count and (limit is not None or count[3] is not None):
                n = int(count[1])
                if n < 0 or (limit is not None and n > limit):
                    raise ValueError(f"{column} 第 {line} 行受试者人数 n={n} 必须在 0–N={limit} 内。")
                if not 0 <= Decimal(count[2]) <= 100:
                    raise ValueError(f"{column} 第 {line} 行百分比超出 0–100：{value}")
                if count[3] is not None and int(count[3]) < n:
                    raise ValueError(f"{column} 第 {line} 行事件数不能小于命中受试者人数：{value}")
                checked += 1
            elif display.get("check_subject_counts") and limit is not None and re.fullmatch(r"[+-]?\d+(?:\.0+)?", value):
                label = next((str(x).strip() for x in reversed(row[:stubs]) if str(x or "").strip()), "")
                if re.fullmatch(r"n|(?:total )?(?:number of )?(?:subjects|patients)(?:\s+.*)?|受试者人数", label, re.I):
                    if Decimal(value) < 0:
                        raise ValueError(f"{column} 第 {line} 行受试者人数不能为负数。")
                    if Decimal(value) > limit:
                        raise ValueError(f"{column} 第 {line} 行受试者人数 n={value} 超过该列组人数 N={limit}。")
                    checked += 1
            if check_ci and (match := _match_ci(value)):
                checked += 1
                if Decimal(match[1]) > Decimal(match[2]):
                    raise ValueError(f"第 {line} 行置信区间下限大于上限：{value}")
            if match := RATIO.fullmatch(value):
                checked += 1
                numerator, denominator = map(int, match.groups()[:2])
                printed = Decimal(match[3])
                if numerator > denominator or not denominator:
                    raise ValueError(f"第 {line} 行 n/N 无效，请区分零事件与无可评价分母：{value}")
                tolerance = Decimal(5).scaleb(printed.as_tuple().exponent - 1)
                if abs(printed - Decimal(100) * numerator / denominator) > tolerance:
                    raise ValueError(f"第 {line} 行百分比不能从所示 n/N 推得：{value}")
        is_n = any(str(label or "").strip().casefold() == "n" for label in row[:stubs])
        is_non_additive = not is_n and bool(NON_ADDITIVE_LABEL.search(labels))
        if blocks and not is_non_additive and (has_category_total or shift_partition):
            counts_by_arm = [[as_count(row[i]) for i in indices] for _, _, indices in blocks]
            if has_category_total:
                for (arm, _, _), counts in zip(blocks, counts_by_arm):
                    if None in counts:
                        continue
                    expected = sum(counts[:-1])
                    if counts[-1] != expected:
                        raise ValueError(f"第 {line} 行 {labels}／{arm} 的 Total 为 {counts[-1]}，分类计数之和应为 {expected}。")
                    checked += 1
            if shift_partition:
                for leaf, counts in zip(blocks[-1][1], zip(*counts_by_arm)):
                    if None in counts:
                        continue
                    expected = sum(counts[:-1])
                    if counts[-1] != expected:
                        raise ValueError(f"第 {line} 行 {labels}／{blocks[-1][0]} {leaf} 为 {counts[-1]}，互斥治疗组之和应为 {expected}。")
                    checked += 1
        check_additivity = (
            (display.get("check_group_totals") and not is_non_additive)
            or (is_n and display.get("check_subject_counts"))
        )
        if partition and group_indices is not None and check_additivity:
            counts = [as_count(row[idx]) for idx in group_indices]
            if any(count is None for count in counts):
                continue
            checked += 1
            if counts[-1] != sum(counts[:-1]):
                raise ValueError(f"第 {line} 行 Overall 人数 {counts[-1]} 与互斥治疗组之和 {sum(counts[:-1])} 不同。")
    return checked


def is_baseline_heading(label):
    return bool(re.fullmatch(r"baseline(?:\s*(?:\[[^][]+\]|\([^()]+\)))?", label.strip(), re.I))


_SUMMARY_STAT = re.compile(
    r"(?:mean(?:\s*\(s\.?d\.?\))?|median(?:\s*\(q1,\s*q3\))?|s\.?d\.?|"
    r"min(?:imum)?(?:\s*[,/-]\s*max(?:imum)?)?|max(?:imum)?|q1\s*[,/]\s*q3|p25(?:,\s*p75)?|p75)"
)


def summary_headings(data, columns, stubs, i):
    """Read the parameter and visit before processing n, including on the same row."""
    for col, name in enumerate(columns[:stubs]):
        raw = label_text(data[name][i])
        label = normalize_row_label(raw)
        if not label or label == "n" or _SUMMARY_STAT.fullmatch(label):
            continue
        if col == stubs-1 and any(label_text(data[c][i]).strip() for c in columns[stubs:]):
            continue
        yield raw, label


def check_paired_counts(data, columns, stubs, *, source=None, coverage=None):
    """Compare only explicit, unambiguous n blocks within a parameter and arm."""
    values = columns[stubs:]
    if coverage is None:
        coverage = {}
    coverage.update(checked=0, unverified=0, examples=[])
    base, predose, observed = {}, {}, {}
    visit = kind = parameter = ""
    day = ""
    for i, raw in enumerate(data[columns[stubs-1]]):
        for _, label in summary_headings(data, columns, stubs, i):
            if re.match(r"change from (baseline|pre[- ]?dose)\b", label):
                kind = "baseline_change" if "baseline" in label else "predose_change"
            elif is_baseline_heading(label):
                kind, visit, day = "baseline", label, ""
                base, predose, observed = {}, {}, {}
            elif re.match(r"(day|week|visit|month|cycle|hour)\s*\d", label):
                kind, visit, observed = "observed", label, {}
                day = re.match(r"\w+\s*\d+", label)[0]
            elif label == "observed":
                kind = "observed"
            elif label != parameter:
                parameter, kind, visit, day = label, "", "", ""
                base, predose, observed = {}, {}, {}
        if normalize_row_label(raw) != "n":
            continue
        for c in values:
            n = as_count(data[c][i])
            if n is None:
                continue
            if kind == "baseline":
                base[c] = n
            elif kind == "observed":
                observed[c] = n
                if re.search(r"pre[- ]?dose", visit):
                    predose[day, c] = n
            elif kind.endswith("_change"):
                ref = base.get(c) if kind == "baseline_change" else predose.get((day, c))
                ref_name = "Baseline" if kind == "baseline_change" else "Predose"
                if source == "external" or ref is None:
                    reason = "外部配对来源" if source == "external" else f"无法定位 {ref_name} n"
                    message = f"{c} 第{i+1}行 Change n 的基线配对未核验，{reason}。"
                    if source == "displayed":
                        raise ValueError(message)
                    coverage["unverified"] += 1
                    if len(coverage["examples"]) < 10:
                        coverage["examples"].append(message)
                    ref = None
                else:
                    coverage["checked"] += 1
                for name, limit in ((ref_name, ref), ("Observed", observed.get(c))):
                    if limit is not None and n > limit:
                        raise ValueError(f"{parameter} / {visit} / {c} 第{i+1}行 Change n={n} 超过 {name} n={limit}，请核对基线、访视及配对人群。")


def check_shift_totals(data, columns, stubs, table):
    """Validate vertical totals separately from the existing horizontal partition checks."""
    stub = columns[stubs-1]
    templates = [r["cells"][stubs:] for r in table.get("rows", ())
                 if not r.get("is_header") and len(r.get("cells", [])) >= len(columns)
                 and str(r["cells"][stubs-1]).strip().casefold() == "total"]
    start = 0
    for i, label in enumerate(data[stub]):
        label = str(label).strip().casefold()
        if label != "total":
            if not re.fullmatch(SHIFT_CATEGORY, re.sub(r"\s+", " ", label)):
                start = i+1
            continue
        if i-start >= 2:
            for j, col in enumerate(columns[stubs:]):
                counts = [as_count(x) for x in data[col][start:i]]
                total = as_count(data[col][i])
                if total is None and templates and all("x" in str(t[j]).lower() for t in templates):
                    raise ValueError(f"第{i+1}行 {col} Total 缺失，Shell 存在数值占位，请明确各访视 Total 的展示规则。")
                if None in counts:
                    continue
                if total is not None and total != sum(counts):
                    raise ValueError(f"第{i+1}行 {col} Total={total}，分类合计应为 {sum(counts)}。")
                # Other shift tables use a row or population denominator.
                total_pct = SUBJECT_PERCENT.fullmatch(str(data[col][i]).strip())
                if total and total_pct and Decimal(total_pct[2]) == 100:
                    for k in range(start, i+1):
                        pct = SUBJECT_PERCENT.fullmatch(str(data[col][k]).strip())
                        if pct:
                            check_percentage(int(pct[1]), total, pct[2], f"{col} 第{k+1}行")
        start = i+1


def check_percentage(n, denominator, printed, location):
    pct = Decimal(printed)
    tolerance = Decimal(5).scaleb(pct.as_tuple().exponent - 1)
    if n > denominator or (not denominator and (n or pct)) or (
            denominator and abs(pct - Decimal(100)*n/denominator) > tolerance):
        raise ValueError(f"{location} 百分比 {printed} 与 {n}/{denominator} 不符。")
