"""Participant-level checks. Never put record values or participant keys into diagnostics."""
from collections import Counter
from datetime import date, timedelta
import re

from ..diagnostics import ValidationIssue
from .row_labels import label_text, normalize_row_label


def identity_column(headers):
    for i, header in enumerate(headers):
        text = re.sub(r"\s+", " ", header or "").strip()
        if re.fullmatch(r"(?:(?:participant|subject|patient)\s*(?:id|identifier|number|no\.?)|"
                        r"(?:u)?subjid|受试者(?:编号|标识|ID))(?:\s*(?:\[\d+\]|\*+))?", text, re.I):
            return i
    return None


def listing_diagnostics(data, columns, headers):
    warnings = []
    identity = identity_column(headers)
    if identity is None or identity >= len(columns):
        return warnings
    key = columns[identity]
    blank = {"", ".", "-", "--", "na", "n/a", "ne"}
    usable = [normalize_row_label(v) for v in data[key] if normalize_row_label(v) not in blank]
    if not usable:
        raise ValidationIssue("LISTING_ID_EMPTY", f"Listing 标识列 {key} 全空，明细无法关联受试者。"
                              "检查 SAS LENGTH、RETAIN、字符转换及组首输出。", column=key,
                              causes=("分组标题丢失", "字符标识被转成数值缺失"))
    if all(re.fullmatch(r"(?:x{2,}|#{2,})(?:[-/](?:x+|#+))*", x) for x in usable):
        warnings.append(f"标识列 {key} 仅含疑似占位符，请核对脱敏要求及键覆盖。")
    for col in columns:
        if col != key and all(normalize_row_label(v) in blank for v in data[col]):
            warnings.append(f"Listing {col} 全列缺失。请核对筛选、关联键及该字段是否允许全空。")
    # A blank key may be a continuation row. Do not assume every row needs its own ID.
    sequence = [i for i, h in enumerate(headers) if re.fullmatch(r"(?:AESEQ|event\s*(?:sequence|number))", h.strip(), re.I)]
    days = [i for i, h in enumerate(headers) if re.search(r"\bstudy\s*day\b", h, re.I)]
    seen = Counter()
    anchors = {}
    current = ""
    for row in zip(*(data[c] for c in columns)):
        raw = label_text(row[identity]).strip()
        if raw.casefold() not in blank:
            current = raw
        if not current:
            continue
        for i in sequence:
            value = label_text(row[i]).strip()
            if value.casefold() not in blank:
                seen[current, i, value] += 1
        for i in days:
            for stamp, day in re.findall(r"(\d{4}-\d\d-\d\d)\s*\(([+-]?\d+)\)", label_text(row[i])):
                try:
                    n = int(day)
                    anchor = date.fromisoformat(stamp) - timedelta(days=n - int(n > 0))
                except (ValueError, OverflowError):
                    warnings.append(f"Listing {columns[i]} 出现无效日期或研究日，请核对日期转换。")
                    continue
                if n == 0 or anchors.setdefault(current, anchor) != anchor:
                    warnings.append("同一标识出现 Study Day 0 或反推参考日不一致，请核对日期原点及分期参考日。")
    if any(n > 1 for n in seen.values()):
        warnings.append("同一受试者的事件序号重复，请确认是否为多行展示或重复连接。")
    return list(dict.fromkeys(warnings))
