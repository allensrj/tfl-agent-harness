"""One comparison plan for structured results, publication gates and PDF rendering."""
from collections import Counter
from decimal import Decimal
from difflib import SequenceMatcher
from itertools import zip_longest
import re
from typing import Any

from .report_pdf import _header_band_spans, header_rows, title_lines
from .row_labels import label_text, normalize_row_label
from .shell_parser import output_kind


def _difference(left, right):
    # A rounding candidate is still a difference and requires disposition.
    pattern = r"[-+]?\d+(?:\.\d+)?"
    a, b = re.findall(pattern, left), re.findall(pattern, right)
    if not a or len(a) != len(b) or re.sub(pattern, "#", left) != re.sub(pattern, "#", right):
        return "value"
    if re.fullmatch(pattern, left) and Decimal(left) == Decimal(right):
        return "format"
    for x, y in zip(a, b):
        if x == y:
            continue
        if "." not in x or "." not in y or len(x.split(".")[1]) != len(y.split(".")[1]):
            return "value"
        if abs(Decimal(x)-Decimal(y)) > Decimal(1).scaleb(Decimal(x).as_tuple().exponent):
            return "value"
    return "last_digit"


def _clean_text(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return " ".join(str(value if value is not None else "").translate(
        str.maketrans("‘’–—−", "''---")).split())


def _preserve_indent(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).expandtabs(4)


def align_section_rows(
    r_rows: list[tuple[Any, ...]],
    sas_rows: list[tuple[Any, ...]],
    stub_count: int,
    *, normalize=normalize_row_label,
) -> list[tuple[str, tuple[Any, ...] | None, tuple[Any, ...] | None]]:
    """Align R and SAS display rows by normalized stub labels without cascading drift."""
    r_keys = [tuple(normalize(c) for c in row[:stub_count]) for row in r_rows]
    s_keys = [tuple(normalize(c) for c in row[:stub_count]) for row in sas_rows]
    if len(r_rows) == len(sas_rows) and r_keys == s_keys:
        return [("pair", r, s) for r, s in zip(r_rows, sas_rows)]

    aligned: list[tuple[str, tuple[Any, ...] | None, tuple[Any, ...] | None]] = []
    matcher = SequenceMatcher(None, r_keys, s_keys, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for r, s in zip(r_rows[i1:i2], sas_rows[j1:j2]):
                aligned.append(("pair", r, s))
        elif tag == "replace":
            common = min(i2 - i1, j2 - j1)
            for k in range(common):
                aligned.append(("pair", r_rows[i1 + k], sas_rows[j1 + k]))
            for k in range(i1 + common, i2):
                aligned.append(("r_only", r_rows[k], None))
            for k in range(j1 + common, j2):
                aligned.append(("sas_only", None, sas_rows[k]))
        elif tag == "delete":
            for r in r_rows[i1:i2]:
                aligned.append(("r_only", r, None))
        elif tag == "insert":
            for s in sas_rows[j1:j2]:
                aligned.append(("sas_only", None, s))
    return aligned


def _identity(spec, key, shell):
    if key == "title":
        return _clean_text(" ".join(title_lines(spec, shell)))
    return (getattr(spec, key) or "").upper()


def section_plan(section, left, right, shell, stubs, *, order=None, limit=12, diff_classifier=None):
    counts, examples, notices = Counter(), [], []

    def note(kind, r, sas, col=None, r_row=None, sas_row=None, **where):
        counts[kind] += 1
        if len(examples) < limit:
            examples.append(dict(kind=kind, section=section, row=r_row or sas_row, column=col,
                                 r_row=r_row, sas_row=sas_row, r=str(r)[:120], sas=str(sas)[:120], **where))

    if order:
        note("sections", *order)
        notices.append(f"Section order R: {', '.join(order[0])[:130]} / SAS: {', '.join(order[1])[:130]}")
    if not left or not right:
        note("missing_section", section if left else "", section if right else "")
        notices.append("Section missing from " + ("R" if not left else "SAS"))
    ref = left or right
    r_spec, s_spec = (left or ref).get("spec"), (right or ref).get("spec")
    if r_spec and s_spec:
        for key in ("analysis_method", "parameter", "title"):
            a, b = _identity(r_spec, key, shell), _identity(s_spec, key, shell)
            if a != b:
                note(key, a, b)
                notices.append(f"{key} R: {a[:100] or 'missing'} / SAS: {b[:100] or 'missing'}")

        if (left and right and left.get("footnotes_source") != "annotation"
                and right.get("footnotes_source") != "annotation"):
            a = [_clean_text(n) for n in r_spec.footnotes if _clean_text(n)]
            b = [_clean_text(n) for n in s_spec.footnotes if _clean_text(n)]
            if a != b:
                note("footnotes", a, b)
                notices.append("Footnotes differ")

    r_headers, s_headers = (left or ref)["headers"], (right or ref)["headers"]
    width = max(len(r_headers), len(s_headers))
    if len(r_headers) != len(s_headers):
        note("shape", len(r_headers), len(s_headers))
    r_bands = header_rows(r_headers, r_spec, shell, stubs)
    s_bands = header_rows(s_headers, s_spec, shell, stubs)
    bands, diffs = [], {}
    for level, (r_band, s_band) in enumerate(zip_longest(r_bands, s_bands, fillvalue=[])):
        band = []
        for col in range(width):
            a = r_band[col] if col < len(r_band) else ""
            b = s_band[col] if col < len(s_band) else ""
            if _clean_text(a) == _clean_text(b):
                band.append(a)
            else:
                diffs[level, col] = (a, b)
                band.append(f"R: {a}\nSAS: {b}")
        bands.append(band)
    spans = _header_band_spans(bands, stubs)
    for (level, col), end in spans.items():
        for child in range(col + 1, end):
            diffs.pop((level, child), None)
    for (level, col), (a, b) in diffs.items():
        ns = [re.findall(r"\bN\s*=\s*(\d+)", text, re.I) for text in (a, b)]
        note("denominator" if ns[0] != ns[1] else "header", a, b, col+1,
             header_level=level+1, end_column=spans.get((level, col), col+1))

    normalize = label_text if output_kind(shell) == "Listing" else normalize_row_label
    matrix = []
    ri = si = 0
    for tag, r, s in align_section_rows((left or {}).get("rows", []), (right or {}).get("rows", []),
                                        stubs, normalize=normalize):
        ri += r is not None
        si += s is not None
        if tag != "pair":
            note(tag+"_row", r or "", s or "", r_row=ri if r else None, sas_row=si if s else None)
        elif len(r) != width or len(s) != width:
            note("shape", len(r), len(s), r_row=ri, sas_row=si)
        cells = []
        for j in range(width):
            x = r[j] if r and j < len(r) else ""
            y = s[j] if s and j < len(s) else ""
            a, b = _clean_text(x), _clean_text(y)
            kind = tag
            if tag == "pair":
                if j < stubs:
                    kind = "same" if normalize(x) == normalize(y) else "row_label"
                else:
                    kind = "same" if a == b else (diff_classifier or _difference)(a, b)
                if kind != "same":
                    note(kind, a, b, j+1, ri, si)
            if j < stubs:
                a, b = _preserve_indent(x), _preserve_indent(y)
            cells.append((kind, a, b))
        matrix.append(cells)
    return dict(counts=counts, examples=examples, notices=notices, cells=matrix,
                bands=bands, spans=spans, header_diffs=diffs)


def table_plan(left, right, shell, stubs, limit=12):
    """Compare section order once, then align corresponding sections by ID."""
    r = {s["section"]: s for s in left}
    sas = {s["section"]: s for s in right}
    order = (list(r), list(sas)) if list(r) != list(sas) else None
    sections, counts, examples = [], Counter(), []
    for key in dict.fromkeys([*r, *sas]):
        a, b = r.get(key), sas.get(key)
        plan = section_plan(key, a, b, shell, stubs, order=order if not sections else None,
                            limit=limit-len(examples))
        counts.update(plan["counts"])
        examples.extend(plan["examples"])
        ref = a or b
        sections.append(dict(section=key, spec=ref.get("spec"), plan=plan,
                             r_headers=(a or ref)["headers"], sas_headers=(b or ref)["headers"],
                             r_rows=a["rows"] if a else [], sas_rows=b["rows"] if b else []))
    result = dict(status="different" if counts else "matched", counts=dict(counts), examples=examples,
                  section_order={"r": list(r), "sas": list(sas)})
    if output_kind(shell) == "Listing":
        result["alignment"] = {key: listing_alignment(r[key], sas[key]) for key in r if key in sas}
        unmatched = sum(v.get("r_only", 0) + v.get("sas_only", 0) for v in result["alignment"].values())
        if unmatched:
            counts["listing_keys"] += unmatched
            result.update(status="different", counts=dict(counts))
        for example in examples:
            if example.get("row") is not None:
                example.pop("r", None)
                example.pop("sas", None)
    if set(counts) == {"last_digit"}:
        result["last_digit_only"] = True
    return result, sections


def listing_alignment(left, right):
    """Supplement strict display diff. Never match ambiguous keys by occurrence number."""
    from .listing_checks import event_columns, event_serial, identity_column

    def index(section):
        headers = section["headers"]
        identity = identity_column(headers)
        if identity is None:
            return None
        sequences = event_columns(headers)
        if len(sequences) > 1:
            return None
        seq = sequences[0] if sequences else None
        entries = {}
        duplicates = set()
        subject = ""
        orphan = 0
        for row in section["rows"]:
            if len(row) != len(headers):
                return None
            raw = label_text(row[identity]).strip()
            if raw.casefold() in {"", ".", "-", "--", "n/a", "na", "ne"}:
                raw = ""
            if raw:
                subject = raw
            serial = _clean_text(row[seq]) if seq is not None else ""
            if (not subject or (seq is not None and serial.casefold() in {"", ".", "-", "--", "n/a", "na", "ne"})
                    or (seq is None and not raw)):
                orphan += 1
                continue
            key = (subject, event_serial(serial))
            if key in entries:
                duplicates.add(key)
            entries[key] = tuple(_clean_text(v) for j, v in enumerate(row) if j not in (identity, seq))
        return (identity, seq, len(headers)), entries, duplicates, orphan

    a, b = index(left), index(right)
    if not a or not b or a[0] != b[0]:
        return {"status": "unalignable"}
    common = (a[1].keys() & b[1].keys()) - a[2] - b[2]
    changes = sum(x != y for key in common for x, y in zip(a[1][key], b[1][key]))
    return {"status": "unalignable" if not common else "partial" if a[2] or b[2] or a[3] or b[3]
            or a[1].keys() != b[1].keys() else "aligned",
            "common": len(common), "different_cells": changes,
            "r_only": len(a[1].keys() - b[1].keys()), "sas_only": len(b[1].keys() - a[1].keys()),
            "ambiguous_keys": len(a[2] | b[2]), "unkeyed_rows": {"r": a[3], "sas": b[3]},
            "order_changed": [k for k in a[1] if k in common] != [k for k in b[1] if k in common]}
