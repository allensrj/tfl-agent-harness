"""Clinical display precision shared by task contracts, XPT QC and PDF QC."""
import re
from decimal import Decimal

ROUNDING_RULE_SPEC = {
    "precedence": "Ironclad rounding overrides Shell decimal placeholders. Preserve the Shell cell structure.",
    "continuous": {"d": "Maximum original analysis-value precision per parameter across arms and visits, "
                         "ignoring floating-point noise, before CHG or statistical derivation. Cap d at 3.",
                   "mean_sd_median_q1_q3_p25_p75": "d+1", "min_max": "d", "n": "integer",
                   "empty": "n=0, other statistics NE or approved missing marker", "singleton": "Mean (NE)"},
    "ci": "Use the point statistic's precision, including 2 decimals for OR/HR and 1 for percentages.",
    "rounding": "Round half away from zero at display time, retain trailing zeros and suppress negative zero.",
    "percentage": {"N=0": "(NE)", "n=0": "omit percentage; retain [0] for events",
                   "0<pct<0.1": "(<0.1)", "pct=100": "(100)", "99.9<pct<100": "(>99.9)",
                   "otherwise": "1 decimal place. Compare exact counts before rounding."},
    "p_value": "Below 0.0001 print <0.0001; otherwise use 4 decimals.",
    "odds_ratio_hazard_ratio": "2 decimals including confidence limits.",
}

NUMBER = r"-?\d+(?:\.\d+)?"
PERCENT = rf"(?:{NUMBER}|<0\.1|>99\.9|NE)"
EVENT_PATTERN = re.compile(r"x+\s*\(\s*x+(?:\.x+)?\s*%?\s*\)\s*\[\s*x+\s*\]", re.I)
CATEGORY_PATTERN = re.compile(r"x+\s*\(\s*x+(?:\.x+)?\s*%?\s*\)", re.I)
_CATEGORY = re.compile(rf"(\d+)(?:\s*\(\s*({PERCENT})\s*\))?(?:\s*\[\s*(\d+)\s*\])?")
_MISSING = {"", ".", "--", "-", "NE", "NA", "N/A"}
_NEGATIVE_ZERO = re.compile(r"(?<![A-Za-z0-9_])-0+(?:\.0+)?(?![\d.])")
_PVALUE = re.compile(r"\bp[\s-]*val(?:ue)?\b", re.I)
_RATIO_FULL = re.compile(r"\b(?:odds|hazard)\s+ratio\b", re.I)
_RATIO_SHORT = re.compile(r"^(?:OR|HR)(?:\s*(?:\([^)]*\)|\[[^\]]*\]))*$")
_RATIO_WITH_CI = re.compile(r"\b(?:OR|HR)\s*\(\s*\d+(?:\.\d+)?%?\s*CI\s*\)", re.I)
_CI = re.compile(r"\b(?:CI|confidence interval)\b", re.I)
_EXTREME = re.compile(r"\b(?:min(?:imum)?|max(?:imum)?)\b", re.I)
_STAT = re.compile(r"\b(?:mean|sd|standard deviation|median|q[13]|p(?:25|75)|percentiles?)\b", re.I)
_CV_OR_SE = re.compile(r"\b(?:cv%?|geometric\s+mean|ls\s*mean\s*\(\s*se\s*\)|mean\s*\(\s*se\s*\))\b", re.I)
_BOUND = rf"(?:{NUMBER}|NE)"
_PAIR = rf"{_BOUND}\s*(?:,|to)\s*{_BOUND}"
_INTERVAL = rf"(?:\(\s*{_PAIR}\s*\)|\[\s*{_PAIR}\s*\])"


def _is_ratio_context(stat: str, col_header: str, context: str) -> bool:
    if _RATIO_FULL.search(context) or _RATIO_WITH_CI.search(context):
        return True
    for part in (stat, col_header):
        cleaned = re.sub(r"\s*\[[^\]]+\]\s*$", "", str(part or "").strip())
        if _RATIO_SHORT.fullmatch(cleaned):
            return True
    return False


def validate_ironclad_percentage(n, denominator, printed, location):
    """Check digits and threshold tokens using integer arithmetic, including exact ties."""
    token = "" if printed is None else str(printed).strip()
    if int(n) != n or int(denominator) != denominator:
        raise ValueError(f"{location} subject counts must be integers.")
    n, denominator = int(n), int(denominator)
    if n < 0 or denominator < 0 or n > denominator:
        raise ValueError(f"{location} invalid subject count {n}/{denominator}.")
    if denominator == 0:
        expected = "NE"
    elif n == 0:
        expected = ""
    elif n == denominator:
        expected = "100"
    elif 1000 * n < denominator:
        expected = "<0.1"
    elif 1000 * n > 999 * denominator:
        expected = ">99.9"
    else:
        tenths = (2000 * n + denominator) // (2 * denominator)
        expected = f"{tenths // 10}.{tenths % 10}"
    if token != expected:
        raise ValueError(f"{location} 百分比不能从所示 {n}/{denominator} 推得：{token!r}，应显示 {expected!r}。")


def decimal_places(value):
    return [len(token.partition(".")[2]) for token in re.findall(NUMBER, value)]


def _uniform_precision(value, low, high):
    places = set(decimal_places(value))
    return len(places) <= 1 and all(low <= digits <= high for digits in places)


def _valid_category(value, events):
    match = _CATEGORY.fullmatch(value)
    if not match or events != (match[3] is not None):
        return False
    n, pct, event = int(match[1]), match[2], match[3]
    if event is not None and (int(event) < n or (n == 0 and int(event) != 0)):
        return False
    if not n:
        return pct in {None, "NE"}
    return pct in {"<0.1", ">99.9", "100", "NE"} or bool(
        pct and re.fullmatch(r"(?:0|[1-9]\d?)\.\d", pct) and Decimal(pct) > 0)


def normalize_count(value):
    """Remove separators only for an entire, correctly grouped unsigned count."""
    if re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})+", value):
        return value.replace(",", "")
    return value


def _matches_structure(value, pattern):
    if re.fullmatch(r"x{1,3}(?:,xxx)+", pattern, re.I):
        return bool(re.fullmatch(r"\d+", normalize_count(value)))
    if EVENT_PATTERN.fullmatch(pattern) or CATEGORY_PATTERN.fullmatch(pattern):
        return _valid_category(value, bool(EVENT_PATTERN.fullmatch(pattern)))
    if re.fullmatch("x+", pattern, re.I):
        return bool(re.fullmatch(r"\d+", value))
    if "/" in pattern and "(" in pattern:
        ratio = re.fullmatch(rf"(\d+)\s*/\s*(\d+)(?:\s*\(({PERCENT})\))?", value)
        if not ratio:
            return False
        try:
            validate_ironclad_percentage(int(ratio[1]), int(ratio[2]), ratio[3], "n/N")
        except ValueError:
            return False
        return True
    if value == "<0.0001" and (re.search(r"x+\.x+|0\.x+", pattern, re.I) or "<" in pattern):
        return True
    parts = re.split(r"(x+(?:\.x+)?)", pattern, flags=re.I)
    expr = "".join(NUMBER if i % 2 else re.escape(part).replace(r"\ ", r"\s*")
                   for i, part in enumerate(parts))
    return bool(re.fullmatch(expr, value))


def validate_cell_by_rounding_rule(value, row_labels, col_header, patterns, *, is_count_row=False, has_events=False):
    """Return a display issue, or None. Shell patterns describe structure, never precision."""
    value = "" if value is None else str(value).strip()
    labels = [row_labels] if isinstance(row_labels, str) else row_labels
    stat = next((str(s).strip() for s in reversed(labels) if s), "")
    context = " ".join(str(s) for s in (*labels, col_header) if s)
    count_only = stat.casefold() in {"n", "number of subjects"}
    category = bool(patterns) and all(CATEGORY_PATTERN.fullmatch(p) or EVENT_PATTERN.fullmatch(p) for p in patterns)
    has_events = has_events or (category and all(EVENT_PATTERN.fullmatch(p) for p in patterns))
    if patterns and not any(patterns):
        return "应为空白" if value else None
    if _NEGATIVE_ZERO.search(value):
        return "Negative zero is invalid."
    if _PVALUE.search(context):
        if value in {"", ".", "NE", "NA", "N/A", "--", "-", "<0.0001"}:
            return None
        if not re.fullmatch(r"(?:0\.\d{4}|1\.0000)", value) or Decimal(value) < Decimal("0.0001"):
            return "Expected <0.0001 or a four-decimal p-value in [0.0001, 1.0000]."
        return None
    if value in _MISSING:
        if value in patterns:
            return None
        if count_only or is_count_row or has_events or (patterns and all(re.fullmatch(r"x{1,3}(?:,xxx)+", p, re.I) for p in patterns)) or category or (patterns and all(re.fullmatch("x+", p, re.I) for p in patterns)):
            return "计数缺失；无分析记录时 n 必须显示0"
        if value == "NE" and _CI.search(context) and any("," in p for p in patterns):
            return "缺少区间组成，分别显示各项 NE"
        return None
    if has_events:
        return None if _valid_category(value, True) else "Expected n (%) [E] or 0 [0]."
    ratio = _is_ratio_context(stat, col_header, context)
    if ratio or _CI.search(context):
        shape = rf"(?:{_BOUND}\s*)?{_INTERVAL}|{_PAIR}"
        if ratio and not _CI.search(context):
            shape += "|" + NUMBER
        low, high = (2, 2) if ratio else (0, 4)
        if not ratio and _STAT.search(context):
            low = 1
        if not ratio and re.search(r"\b(?:percentage|proportion)\b", context, re.I):
            low = high = 1
        if not re.fullmatch(shape, value) or not _uniform_precision(value, low, high):
            return "Check estimate and confidence interval structure and decimal places."
        return None
    # The last stub identifies the statistic in multi-stub tables.
    if (_EXTREME.search(stat) or _STAT.search(stat)) and not _CV_OR_SE.search(stat):
        if re.search(r"median\s*\(\s*min", stat, re.I):
            match = re.fullmatch(rf"({_BOUND})\s*\(\s*({_BOUND})\s*(?:,|to|-)\s*({_BOUND})\s*\)", value, re.I)
            if not match:
                return f"Expected Median (Min, Max) format for {stat}."
            med_dp = decimal_places(match[1])
            mm_dp = decimal_places(match[2]) + decimal_places(match[3])
            if (med_dp and not (1 <= med_dp[0] <= 4)) or len(set(mm_dp)) > 1 or (mm_dp and not (0 <= mm_dp[0] <= 3)):
                return f"Expected d (0..3) for Min/Max and d+1 (1..4) for Median in {stat}."
            if med_dp and mm_dp and med_dp[0] != mm_dp[0] + 1:
                return f"Expected Median precision (d+1) to be 1 more than Min/Max (d) in {stat}."
            return None
        if re.search(r"mean\s*\(\s*s\.?d\.?\s*\)", stat, re.I):
            shape = rf"(?:{NUMBER}\s*\(\s*(?:{NUMBER}|NE|\.)\s*\)|NE\s*\(\s*(?:NE|\.)\s*\))"
        elif re.search(r"median\s*\(", stat, re.I):
            shape = rf"{_BOUND}\s*{_INTERVAL}"
        elif re.search(r"(?:min(?:imum)?|q1|p25|25th)\s*(?:,|/|-|to)", stat, re.I):
            shape = rf"{_BOUND}\s*(?:,|/|-|\bto\b)\s*{_BOUND}"
        else:
            shape = NUMBER
        low = 0 if _EXTREME.search(stat) else 1
        if not re.fullmatch(shape, value, re.I) or not _uniform_precision(value, low, low+3):
            if re.search(r"\b(?:NaN|NA|Inf)\b", value, re.I):
                return (f"{stat} 含非有限值或 NA。先检查有效 n 和缺失筛选。n=0 用 NE 或获批缺失标志，"
                        "n=1 时样本 SD 用 NE，勿将缺失替换为零。")
            return (f"{stat} 格式或精度不符，实际各数值小数位 {decimal_places(value)[:6]}，"
                    f"应统一为 {'d+1' if low else 'd'} 位（{low}–{low+3}）。按参数跨组、访视确定 d，"
                    "用 R tfl_fmt_num 或 SAS %tfl_fmt_num 保留尾零。")
        return None
    if count_only or (is_count_row and not category):
        value = normalize_count(value)
        return None if re.fullmatch(r"\d+", value) else "Expected a non-negative integer count."
    active = [p for p in patterns if "x" in p.lower()]
    if active and not any(_matches_structure(value, pattern) for pattern in active):
        return f"Expected cell structure {active} with ironclad rounding."
    return None
