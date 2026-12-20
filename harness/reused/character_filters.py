"""Check literal category comparisons in comment-stripped R and SAS, never source records."""
import re

from ..input_quality import literal_conflict


ANNOTATION_RULE = (
    "Shell 行名只用于展示。按变量目录、Define 和编程说明确认筛选编码，不能把译文当编码。"
    "原因、状态等分类忽略大小写时，在标注中写明去首尾空格并统一大小写，"
    "独立核验队列用 case_insensitive_filters 指定相应 filters 字段。"
    "区分大小写的编码、标识符和连接键保持原样。"
)
FILTER_EXAMPLES = {
    "r": 'toupper(trimws(as.character(DCSREAS))) %in% "COMPLETED"',
    "sas": "upcase(strip(DCSREAS)) = 'COMPLETED'",
}


def filter_contract(language):
    return (ANNOTATION_RULE + f" 只在比较时规范化，两侧一致，例如 {FILTER_EXAMPLES[language]}。"
            "显示仍用 Completed。按获批规则处理缺失。若整行全零，复核编码及分母，双语一致不能排除同错。")


_CATALOG_VARIABLES = frozenset({
    "PARAMCD", "LBCAT", "ANRIND", "BNRIND", "ACLSIG", "BCLSIG", "BASETYPE", "AESICAT",
    "SEVERITY", "PREFL", "ONTRTFL", "TRTEMFL", "SAFFL", "ITTFL", "ABLFL",
    "ANL01FL", "ANL02FL", "ANL03FL", "ANL30FL",
})
_COMPANION_CATALOG_PAIRS = (
    ("BCLSIG", "ACLSIG"),
    ("BNRIND", "ANRIND"),
)
_FLAG_CATALOG_VARIABLES = frozenset({
    "PREFL", "ONTRTFL", "TRTEMFL", "SAFFL", "ITTFL", "ABLFL",
    "ANL01FL", "ANL02FL", "ANL03FL", "ANL30FL",
})
_R_LITERAL = r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""
_R_TOKENS = re.compile(
    rf"""(?P<raw>[rR]["'](?P<dashes>-*)\(.*?\)(?P=dashes)["'])|(?P<string>{_R_LITERAL})|"""
    r"(?P<name>[\w.]+|`[^`]*`)|==|!=|%in%|[^\s]",
    re.S,
)
_NOTE_VAR_EQ_RE = re.compile(
    r"""(?:\b[A-Za-z][A-Za-z0-9_]*\.)?\b(?P<var>[A-Za-z][A-Za-z0-9_]*)\s*={1,2}\s*"""
    r"""(?:'(?P<s1>[^'\n]+)'|"(?P<s2>[^"\n]+)"|‘(?P<s3>[^’\n]+)’|“(?P<s4>[^”\n]+)” )""".replace(" )", ")"),
)


def _catalogs(task_payload, sas):
    """Union same-named columns conservatively. Only the original R catalog is closed-world."""
    values = {}
    incomplete = set()
    disposition = set()
    for schema in (task_payload or {}).get("schemas", {}).values():
        for field in schema.get("variables", ()):
            name = field["name"].upper() if sas else field["name"]
            if str(field.get("type", "")).lower() in {"double", "numeric", "float", "integer", "int"}:
                continue
            if name.upper().endswith("REAS") or name.upper() in {"EOSSTT", "EOTSTT"}:
                disposition.add(name)
            profile = field.get("profile") or field
            levels = profile.get("levels", profile.get("observed_values"))
            count = profile.get("distinct_count", profile.get("unique_count", 0))
            if (not isinstance(levels, list) or profile.get("values_omitted") or profile.get("truncated")
                    or (count is not None and count > len(levels))):
                incomplete.add(name)
                continue
            values.setdefault(name, set()).update(str(level) for level in levels
                                                   if level is not None and level not in ("", "<MISSING>"))
    observed = {name: levels for name, levels in values.items() if levels and name not in incomplete}
    unknown = disposition - observed.keys()
    if sas:
        return observed, unknown, {}

    # Build exact-case allowed sets: observed values + companion pair domain + Define codelists +
    # explicit programming_note `VAR = 'literal'` values (never excusing case mismatches vs observed).
    allowed = {name: set(levels) for name, levels in observed.items() if name.upper() in _CATALOG_VARIABLES}
    for left, right in _COMPANION_CATALOG_PAIRS:
        if left in allowed and right in allowed:
            union = observed[left] | observed[right]
            allowed[left].update(union)
            allowed[right].update(union)
    for name in allowed:
        if name.upper() in _FLAG_CATALOG_VARIABLES:
            allowed[name].update({"Y", "N"})
    for ds in ((task_payload or {}).get("define") or {}).get("datasets") or ():
        if not isinstance(ds, dict):
            continue
        for var in ds.get("variables") or ():
            if not isinstance(var, dict):
                continue
            vname = var.get("name")
            if vname in allowed:
                for item in var.get("codelist_values") or ():
                    val = item.get("coded_value") if isinstance(item, dict) else item
                    if isinstance(val, str) and val.strip():
                        allowed[vname].add(val.strip())
    prog_note = str(((task_payload or {}).get("shell") or {}).get("programming_note") or "")
    for match in _NOTE_VAR_EQ_RE.finditer(prog_note):
        vname = match.group("var")
        lit = next((g for g in (match.group("s1"), match.group("s2"), match.group("s3"), match.group("s4")) if g), "")
        if vname in allowed and lit:
            allowed[vname].add(lit)
    return observed, unknown, allowed


_SAS_TOKENS = re.compile(
    r"""(?P<string>'(?:''|[^'])*'|"(?:""|[^"])*")|(?P<name>\w+)|\^=|~=|<>|!=|<=|>=|[^\s]"""
)
_WRAPPERS = {
    "sas": {"strip": str.strip, "upcase": str.upper, "lowcase": str.lower},
    "r": {"trimws": str.strip, "toupper": str.upper, "tolower": str.lower, "as.character": str},
}


_R_NORMALIZE_SELF = re.compile(
    r"(?P<ref>(?:[\w.]+\s*\$\s*)?[\w.]+)\s*<-\s*(?:"
    r"(?P<fold1>toupper|tolower)\s*\(\s*trimws\s*\(\s*(?P<cast1>as\.character\s*\(\s*)?(?P=ref)\s*(?(cast1)\))\s*\)\s*\)"
    r"|trimws\s*\(\s*(?P<fold2>toupper|tolower)\s*\(\s*(?P<cast2>as\.character\s*\(\s*)?(?P=ref)\s*(?(cast2)\))\s*\)\s*\)"
    r")"
)


def _prior_r_normalization(code, start, ref):
    """Only trust an adjacent standalone self-assignment to the very same reference."""
    prefix = code[max(0, start - 512):start]
    parts = re.split(r"[;\n]", prefix)
    if len(parts) < 2 or not re.fullmatch(r"\s*(?:[\w.$]+\s*<-\s*)?", parts[-1]):
        return []
    previous = next((s.strip() for s in reversed(parts[:-1]) if s.strip()), "")
    match = _R_NORMALIZE_SELF.fullmatch(previous)
    if match and ref == match["ref"]:
        fold = match["fold1"] or match["fold2"]
        return [str.strip, _WRAPPERS["r"][fold]]
    return []


def _comparisons(code, language, names):
    """Keep string contents opaque. Recognize simple column references and unary wrappers."""
    sas = language == "sas"
    tokens = list((_SAS_TOKENS if sas else _R_TOKENS).finditer(code))
    words = [t[0].lower() if sas and t.lastgroup == "name" else t[0] for t in tokens]
    ops = {"=", "eq", "ne", "^=", "~=", "<>", "!="} if sas else {"==", "!="}
    wrappers = _WRAPPERS[language]
    for i, token in enumerate(tokens):
        start, end = i, i + 1
        if token.lastgroup == "name":
            name = token[0].upper() if sas else token[0].strip("`")
        elif (not sas and token.lastgroup == "string" and i >= 3
              and words[i-2:i] == ["[", "["] and words[end:end+2] == ["]", "]"]):
            name = token[0][1:-1]
            start, end = i - 3, end + 2
        else:
            continue
        if name not in names:
            continue
        if start >= 2 and words[start-1] == ("." if sas else "$"):
            start -= 2
        transforms = []
        while (start >= 2 and words[start-1] == "(" and words[start-2] in wrappers
               and words[end:end+1] == [")"]):
            transforms.append(wrappers[words[start-2]])
            start, end = start - 2, end + 1
        if not sas and not transforms and end < len(words) and words[end] in {"==", "!=", "%in%"}:
            first = tokens[start].start()
            transforms = _prior_r_normalization(code, first, code[first:token.end()])
        prev = words[start-1] if start > 0 else ""
        op = words[end] if end < len(words) else ""
        if start >= 2 and prev in ops and tokens[start-2].lastgroup == "string":
            yield name, transforms, tokens[start-2]
        if op in ops:
            # SAS uses '=' for assignments, LABEL, and macro arguments too.
            if sas and op == "=" and prev == "(" and start >= 3 and words[start-3] == "%":
                continue
            if sas and op == "=" and prev not in {
                "if", "where", "when", "and", "or", "not", "on", "having", "(", "=", "&", "|", "^", "~",
            }:
                continue
            if end + 1 < len(tokens) and tokens[end+1].lastgroup == "string":
                yield name, transforms, tokens[end+1]
        elif not sas and op == "," and start >= 2 and words[start-2:start] == ["eqv", "("]:
            if words[end+2:end+3] == [")"] and tokens[end+1].lastgroup == "string":
                yield name, transforms, tokens[end+1]
        else:
            if sas and op == "not":
                end += 1
            if sas and words[end:end+2] == ["in", "("]:
                pos = end + 2
            elif not sas and op == "%in%":
                pos = end + 1
                if pos < len(tokens) and tokens[pos].lastgroup == "string":
                    yield name, transforms, tokens[pos]
                    continue
                if words[pos:pos+2] != ["c", "("]:
                    continue
                pos += 2
            else:
                continue
            while pos < len(tokens) and tokens[pos].lastgroup == "string":
                yield name, transforms, tokens[pos]
                pos += 1
                if words[pos:pos+1] == [","]:
                    pos += 1


def character_filter_issues(code, task_payload, language):
    sas = language == "sas"
    observed, unknown, strict = _catalogs(task_payload, sas)
    fields = {}
    for schema in (task_payload or {}).get("schemas", {}).values():
        for field in schema.get("variables", ()):
            key = field["name"].upper() if sas else field["name"]
            fields.setdefault(key, []).append(field)
    controlled = {k: fs[0] for k, fs in fields.items() if len(fs) == 1 and fs[0].get("controlled_codes")}
    names = unknown | observed.keys() | controlled.keys()
    if not names:
        return []
    issues = []
    for name, transforms, token in _comparisons(code, language, names):
        value = token[0][1:-1]
        if sas:
            if token[0][0] == '"' and re.search(r"[&%]\w", value):
                continue
            value = value.replace(token[0][0] * 2, token[0][0]).rstrip(" ")
        else:
            value = re.sub(r"""\\(['"\\])""", r"\1", value)
            if "\\" in value:
                continue
        if not value.strip():
            continue
        levels = observed.get(name, set())
        for transform in transforms:
            levels = {transform(v) for v in levels}
        key = value.strip().casefold()
        variants = any(v != value and v.strip().casefold() == key for v in levels)
        fold = next((t for t in reversed(transforms) if t in (str.upper, str.lower)), None)
        category = "character_filter"
        severity = "error"
        conflict = literal_conflict(controlled.get(name, {}), value, transforms)
        if conflict:
            message = f"{name} {conflict}。"
        elif controlled.get(name, {}).get("code_variants") and not (fold and str.strip in transforms):
            message = f"{name} 实际取值与 Define 大小写或空格不一致，须明确核对并统一筛选口径。"
        elif value in levels:
            if not variants:
                continue
            severity = "warning"
            message = f"{name} 有多个仅大小写或首尾空格不同的取值。请确认是否应合并计数，避免只命中部分记录。"
        elif name in strict and not transforms and (variants or value not in strict[name]):
            category = "observed_catalog"
            actual = ", ".join(repr(v) for v in sorted(levels)[:30])
            message = f"{name} 比较值 {value!r} 未出现在冻结数据的完整取值目录中。实际取值：{actual}。"
        elif fold and fold(value) != value:
            message = f"{name} 已转换大小写，但比较常量未同步转换，无法命中。"
        elif variants:
            message = f"{name} 比较值 {value!r} 与筛选表达式的取值仅大小写或首尾空格不同，可能漏计。"
        elif name in unknown and value.lower() != value.upper():
            # Reason fields may contain private text. Do not require or expose a profile.
            if fold and str.strip in transforms and value == value.strip():
                continue
            message = f"{name} 缺少完整取值目录，原因或状态筛选未统一两侧大小写及首尾空格，可能漏计。"
        else:
            continue
        expr = f"upcase(strip({name}))" if sas else f"toupper(trimws(as.character({name})))"
        suggestion = (f"核对实际编码。忽略大小写的分类请用 {expr} 与去首尾空格的大写编码比较。"
                      "Shell 标签仅用于展示，区分大小写的编码须按获批值精确匹配。")
        issues.append({"severity": severity, "check" if sas else "category": category,
                       "line": code.count("\n", 0, token.start()) + 1, "message": message,
                       "suggestion": suggestion})
    return issues
