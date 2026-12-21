"""Conservative diagnostics for statically resolvable DATA steps (literals masked)."""
import re


_EVENT_SOURCE_DS = frozenset({
    "adae", "adcm", "adlb", "advs", "adex", "adrs", "adtr", "adeg",
    "admh", "adpr", "adqs", "admb", "adpc", "adpp", "admh", "adsurv",
})
_SUBJ_KEYS = frozenset({"studyid", "usubjid"})
_SAS_KEYWORDS = frozenset({
    "retain", "length", "attrib", "array", "if", "then", "else", "do", "end",
    "output", "delete", "keep", "drop", "rename", "set", "merge", "by", "where",
    "call", "missing", "put", "input", "all", "_all_", "_numeric_", "_character_",
})


def _ds_name(token: str) -> str:
    """Normalize a SAS dataset reference (strip libref and dataset options)."""
    token = re.sub(r"\([^)]*\)", "", token).strip().lower()
    if "." in token:
        token = token.split(".")[-1]
    return token


def _expand_length_vars(stmt: str) -> set[str]:
    """Extract variable names declared in LENGTH/ATTRIB/ARRAY statements."""
    found: set[str] = set()
    m = re.match(r"^length\s+(.+)$", stmt)
    if m:
        tokens = re.findall(r"\$?\d+|[a-z_]\w*(?:-[a-z_]\w*)?", m[1])
        for tok in tokens:
            if tok.startswith("$") or tok.isdigit():
                continue
            if "-" in tok:
                left, right = tok.split("-", 1)
                ml = re.fullmatch(r"([a-z_]+)(\d+)", left)
                mr = re.fullmatch(r"([a-z_]+)(\d+)", right)
                if ml and mr and ml[1] == mr[1] and int(ml[2]) <= int(mr[2]):
                    prefix = ml[1]
                    for n in range(int(ml[2]), int(mr[2]) + 1):
                        found.add(f"{prefix}{n}")
                    continue
                found.add(left)
                found.add(right)
            else:
                found.add(tok)
        return found
    m = re.match(r"^attrib\s+([a-z_]\w*(?:\s+[a-z_]\w*)*)\s+.*\blength\s*=", stmt)
    if m:
        found.update(m[1].split())
    m = re.match(r"^array\s+\w+\s*\{[^}]*\}\s*\$\s*\d+\s+(.+)$", stmt)
    if m:
        for tok in re.findall(r"[a-z_]\w*(?:-[a-z_]\w*)?", m[1]):
            if "-" in tok:
                left, right = tok.split("-", 1)
                ml = re.fullmatch(r"([a-z_]+)(\d+)", left)
                mr = re.fullmatch(r"([a-z_]+)(\d+)", right)
                if ml and mr and ml[1] == mr[1] and int(ml[2]) <= int(mr[2]):
                    prefix = ml[1]
                    for n in range(int(ml[2]), int(mr[2]) + 1):
                        found.add(f"{prefix}{n}")
                    continue
            found.add(tok)
    return found


def _has_unconditional_multi_output(body: list[str]) -> bool:
    """Detect >=2 output statements in a DATA step that are not mutually exclusive if/else branches."""
    outputs = [s for s in body if re.search(r"\boutput\b(?:\s+[a-z_]\w*)?\s*$", s)]
    if len(outputs) < 2:
        return False
    # Mutually exclusive single-output chain: every output after the first starts with "else"
    # and there are no bare unconditional "output" statements.
    bare_outputs = [s for s in outputs if re.fullmatch(r"output(?:\s+[a-z_]\w*)?", s)]
    if len(bare_outputs) >= 2:
        return True
    non_else_outputs = [s for s in outputs if not re.match(r"^else\b", s)]
    if len(non_else_outputs) >= 2:
        return True
    return False


def _is_subj_only_by(by_clause: str) -> bool:
    fields = set(by_clause.split()) - {"descending", "notsorted", "groupformat"}
    return bool(fields) and "usubjid" in fields and fields <= _SUBJ_KEYS


def _split_top_level_statements(text: str) -> list[str]:
    """Split SAS text on semicolons outside string literals."""
    out: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                if i + 1 < n and text[i + 1] == quote:
                    buf.append(text[i + 1])
                    i += 2
                    continue
                quote = None
        else:
            if ch in ("'", '"'):
                quote = ch
                buf.append(ch)
            elif ch == ";":
                out.append("".join(buf))
                buf = []
            else:
                buf.append(ch)
        i += 1
    if buf:
        out.append("".join(buf))
    return out


def _retain_truncation_errors(raw_text: str) -> list[str]:
    """Catch RETAIN vars initialized to '' without explicit LENGTH (truncated to $1 in SAS)."""
    cleaned = re.sub(r"(?ims)(?<=;)\s*(?:datalines|cards)(4)?\s*;.*?^\s*;(?(1);;;)", ";", raw_text)
    errors: list[str] = []
    step_stmts: list[str] = []
    for raw_stmt in _split_top_level_statements(cleaned) + ["run"]:
        stmt = " ".join(raw_stmt.split())
        low = stmt.lower()
        if re.match(r"^(?:data|proc|run|quit|%mend)\b", low):
            if step_stmts:
                errors.extend(_check_step_retain_truncation(step_stmts))
            step_stmts = [stmt] if low.startswith("data ") else []
        elif step_stmts and stmt:
            step_stmts.append(stmt)
    return errors


def _check_step_retain_truncation(step_stmts: list[str]) -> list[str]:
    step, *body = step_stmts
    if any(re.match(r"%(?!tfl_fmt_)", s.lower()) for s in body):
        return []
    length_vars: set[str] = set()
    retain_vars: set[str] = set()
    empty_init_vars: set[str] = set()
    assigned_nonempty_vars: set[str] = set()
    for stmt in body:
        low = stmt.lower()
        if re.match(r"^(?:length|attrib|array)\b", low):
            length_vars.update(_expand_length_vars(low))
            continue
        m_ret = re.match(r"^retain\s+(.+)$", stmt, re.I)
        if m_ret:
            # Strip string literals before extracting bare variable names.
            ret_body = re.sub(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"", " '' ", m_ret[1])
            for m_pair in re.finditer(r"\b([a-z_]\w*)\s+''", ret_body, re.I):
                empty_init_vars.add(m_pair[1].lower())
            for tok in re.findall(r"(?<![a-z0-9_.])\b([a-z_]\w*)\b(?!\s*\()", ret_body, re.I):
                tl = tok.lower()
                if tl not in _SAS_KEYWORDS and not tl.startswith("_"):
                    retain_vars.add(tl)
            continue
        # Match direct assignment (or after `if ... then ` / `else ` / `do; `)
        assign_part = re.sub(r"^(?:else\s+)?(?:if\b.+?\bthen\s+)?", "", stmt, flags=re.I)
        assign_part = re.sub(r"^(?:do\s*;\s*)+", "", assign_part, flags=re.I)
        m_asg = re.match(r"^([a-z_]\w*)\s*=\s*(.+)$", assign_part, re.I)
        if not m_asg:
            continue
        var = m_asg[1].lower()
        if var in _SAS_KEYWORDS:
            continue
        rhs = m_asg[2].strip()
        if re.fullmatch(r"''|\"\"", rhs):
            empty_init_vars.add(var)
        elif not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d*|\.)", rhs):
            # Any non-empty, non-numeric RHS (including copying a char var like `G1=CELL`)
            # would be silently truncated to $1 if the retained variable was initialized to ''.
            assigned_nonempty_vars.add(var)
    flagged = sorted((retain_vars & empty_init_vars & assigned_nonempty_vars) - length_vars)
    if not flagged:
        return []
    names = ", ".join(v.upper() for v in flagged)
    return [
        f"{step.upper()} 中变量 {names} 在 RETAIN 后被赋空字符串 '' 且未显式声明 LENGTH，"
        f"SAS/OpenSAS 会将其截断为长度 $1（仅保留首字符）。请在 RETAIN/空串赋值前添加 LENGTH {names} $200;。"
    ]


def _many_to_many_merge_errors(masked: str) -> list[str]:
    """Detect SAS many-to-many MERGE by [STUDYID] USUBJID involving duplicated/event datasets."""
    errors: list[str] = []
    dedup_subj: set[str] = set()
    multi_out: set[str] = set()
    event_ds: set[str] = set(_EVENT_SOURCE_DS)
    statements: list[str] = []
    step_kind: str | None = None
    step_header = ""

    def flush():
        nonlocal statements, step_kind, step_header
        if not step_header:
            return
        if step_kind == "sort":
            low_h = step_header.lower()
            m_out = re.search(r"\bout\s*=\s*([^\s;(]+)", low_h)
            m_in = re.search(r"\bdata\s*=\s*([^\s;(]+)", low_h)
            in_name = _ds_name(m_in[1]) if m_in else ""
            out_name = _ds_name(m_out[1]) if m_out else in_name
            if "nodupkey" in low_h:
                by_stmt = next((s[3:] for s in statements if s.startswith("by ")), "")
                if out_name and _is_subj_only_by(by_stmt):
                    dedup_subj.add(out_name)
                    multi_out.discard(out_name)
                    event_ds.discard(out_name)
            elif in_name and out_name and out_name != in_name:
                if in_name in event_ds:
                    event_ds.add(out_name)
                    dedup_subj.discard(out_name)
                if in_name in multi_out:
                    multi_out.add(out_name)
                    dedup_subj.discard(out_name)
        elif step_kind == "transpose":
            low_h = step_header.lower()
            m_out = re.search(r"\bout\s*=\s*([^\s;(]+)", low_h)
            by_stmt = next((s[3:] for s in statements if s.startswith("by ")), "")
            if m_out and _is_subj_only_by(by_stmt):
                out_name = _ds_name(m_out[1])
                dedup_subj.add(out_name)
                multi_out.discard(out_name)
                event_ds.discard(out_name)
        elif step_kind == "data":
            m_targets = re.match(r"^data\s+(.+)$", step_header.lower())
            targets = [_ds_name(tok) for tok in (m_targets[1].split() if m_targets else []) if tok and not tok.startswith("(")]
            targets = [t for t in targets if t and t != "_null_"]
            by_stmts = [s[3:] for s in statements if s.startswith("by ")]
            subj_by = len(by_stmts) == 1 and _is_subj_only_by(by_stmts[0])
            set_ds: list[str] = []
            merge_ds: list[str] = []
            for s in statements:
                m_set = re.match(r"^set\s+(.+)$", s)
                if m_set:
                    cleaned = re.sub(r"\([^)]*\)", " ", m_set[1])
                    set_ds.extend(_ds_name(tok) for tok in cleaned.split() if tok and tok not in {"end", "nobs"})
                m_mrg = re.match(r"^merge\s+(.+)$", s)
                if m_mrg:
                    cleaned = re.sub(r"\([^)]*\)", " ", m_mrg[1])
                    merge_ds.extend(_ds_name(tok) for tok in cleaned.split() if tok and tok not in {"end", "nobs"})
            # Check many-to-many MERGE before updating target lineage.
            if merge_ds and subj_by:
                left_dup = [d for d in merge_ds if d in multi_out and d not in dedup_subj]
                non_dedup_event_or_dup = [
                    d for d in merge_ds if (d in event_ds or d in multi_out) and d not in dedup_subj
                ]
                if left_dup and len(set(non_dedup_event_or_dup)) >= 2:
                    joined = ", ".join(d.upper() for d in dict.fromkeys(merge_ds))
                    errors.append(
                        f"{step_header.upper()} 按 BY {by_stmts[0].upper()} 执行多对多 MERGE（{joined}），"
                        "其中包含经多次 OUTPUT 复制行的数据集与事件/多行数据集。SAS 多对多 MERGE 会静默错配或丢失记录；"
                        "请改为对各治疗组分别汇总、先按受试者去重，或使用 PROC SQL JOIN。"
                    )
            has_first_last_filter = subj_by and any(
                re.fullmatch(r"if\s+(?:first|last)\.usubjid", s) for s in statements
            )
            has_multi_out = _has_unconditional_multi_output(statements)
            all_inputs = set(set_ds) | set(merge_ds)
            for tgt in targets:
                if has_first_last_filter and not has_multi_out:
                    dedup_subj.add(tgt)
                    multi_out.discard(tgt)
                    event_ds.discard(tgt)
                else:
                    if has_multi_out or any(d in multi_out for d in all_inputs):
                        multi_out.add(tgt)
                        dedup_subj.discard(tgt)
                    if any(d in event_ds for d in all_inputs):
                        event_ds.add(tgt)
                        dedup_subj.discard(tgt)
        statements = []
        step_kind = None
        step_header = ""

    for text in masked.lower().split(";") + ["run"]:
        stmt = " ".join(text.split())
        if re.match(r"^(?:data|proc|run|quit|%mend)\b", stmt):
            flush()
            if stmt.startswith("data "):
                step_kind, step_header = "data", stmt
            elif re.match(r"^proc\s+sort\b", stmt):
                step_kind, step_header = "sort", stmt
            elif re.match(r"^proc\s+transpose\b", stmt):
                step_kind, step_header = "transpose", stmt
        elif step_kind and stmt:
            statements.append(stmt)
    return errors


def data_step_errors(masked: str, *, raw_text: str | None = None) -> list[str]:
    errors = []
    statements = []
    # Cards may contain arbitrary text including semicolons and SAS statements.
    masked = re.sub(r"(?ims)(?<=;)\s*(?:datalines|cards)(4)?\s*;.*?^\s*;(?(1);;;)", ";", masked)
    dedup = {key for keys in re.findall(r"\bproc\s+sort\b[^;]*\bnodupkey\b[^;]*;\s*by\s+([\w ]+);",
                                                  " ".join(masked.lower().split()))
             for key in keys.split()}
    for text in masked.lower().split(";") + ["run"]:
        stmt = " ".join(text.split())
        if re.match(r"^(?:data|proc|run|quit|%mend)\b", stmt):
            if statements:
                errors.extend(_step_errors(statements, dedup))
            statements = [stmt] if stmt.startswith("data ") else []
        elif statements and stmt:
            statements.append(stmt)
    if raw_text is not None:
        errors.extend(_retain_truncation_errors(raw_text))
    errors.extend(_many_to_many_merge_errors(masked))
    return errors


def _dead_post_output_assign_errors(step: str, body: list[str]) -> list[str]:
    """Catch unconditional constant assignments written after all explicit OUTPUT statements."""
    if any(re.match(r"%(?!tfl_fmt_)", s) for s in body):
        return []
    out_indices = [
        idx for idx, s in enumerate(body)
        if re.search(r"(?:^|\bthen\s+|\belse\s+)output(?:\s+[a-z_]\w*)?\s*$", s)
    ]
    if not out_indices:
        return []
    last_out_idx = max(out_indices)
    retain_vars: set[str] = set()
    pre_assigned_vars: set[str] = set()
    keep_vars: set[str] = set()
    drop_vars: set[str] = set()
    for idx, stmt in enumerate(body):
        m_keep = re.match(r"^keep\s+(.+)$", stmt)
        if m_keep:
            keep_vars.update(tok for tok in re.findall(r"\b[a-z_]\w*\b", m_keep[1]) if tok not in _SAS_KEYWORDS)
            continue
        m_drop = re.match(r"^drop\s+(.+)$", stmt)
        if m_drop:
            drop_vars.update(tok for tok in re.findall(r"\b[a-z_]\w*\b", m_drop[1]) if tok not in _SAS_KEYWORDS)
            continue
        m_ret = re.match(r"^retain\s+(.+)$", stmt)
        if m_ret:
            for tok in re.findall(r"(?<![a-z0-9_.])\b([a-z_]\w*)\b(?!\s*\()", m_ret[1]):
                if tok not in _SAS_KEYWORDS and not tok.startswith("_"):
                    retain_vars.add(tok)
            continue
        if idx < last_out_idx:
            assign_part = re.sub(r"^(?:else\s+)?(?:if\b.+?\bthen\s+)?", "", stmt)
            assign_part = re.sub(r"^(?:do\s*;\s*)+", "", assign_part)
            m_asg = re.match(r"^([a-z_]\w*)\s*=", assign_part)
            if m_asg and m_asg[1] not in _SAS_KEYWORDS:
                pre_assigned_vars.add(m_asg[1])
    has_uncond_output = any(re.fullmatch(r"output(?:\s+[a-z_]\w*)?", body[i]) for i in out_indices)
    decl_re = re.compile(r"^(?:keep|drop|label|format|length|attrib|rename)\b")
    errors: list[str] = []
    do_depth = 0
    for idx, stmt in enumerate(body):
        if re.match(r"^end\b", stmt):
            do_depth = max(0, do_depth - 1)
            continue
        opens_do = bool(
            re.search(r"\bdo$", stmt)
            or re.match(r"^(?:(?:if\b.+\bthen|else)\s+)?do\b", stmt)
        )
        if idx > last_out_idx and do_depth == 0:
            m_const = re.fullmatch(r"([a-z_]\w*)\s*=\s*(?:[+-]?(?:\d+(?:\.\d*)?|\.\d+)|' ')", stmt)
            if m_const:
                var = m_const[1]
                explicitly_kept = var in keep_vars
                if (
                    var not in _SAS_KEYWORDS
                    and not var.startswith("_")
                    and var not in retain_vars
                    and var not in pre_assigned_vars
                    and var not in drop_vars
                    and (explicitly_kept or (not keep_vars and has_uncond_output))
                ):
                    used_later = any(
                        not decl_re.match(later) and re.search(rf"\b{re.escape(var)}\b", later)
                        for later in body[idx + 1:]
                    )
                    if not used_later:
                        errors.append(
                            f"{step.upper()} 将常量赋值 {var.upper()}=... 写在了所有 OUTPUT 语句之后，"
                            f"导致每条写出记录的 {var.upper()} 恒为缺失（并可能使下游 PROC SUMMARY N({var.upper()}) 全为 0）；"
                            "请将该赋值移到 OUTPUT 之前。"
                        )
        if opens_do:
            do_depth += 1
    return errors


def _step_errors(statements, dedup):
    step, *body = statements
    if any(re.match(r"%(?!tfl_fmt_)", s) for s in body):
        return
    yield from _dead_post_output_assign_errors(step, body)
    keys = [s[3:] for s in body if s.startswith("by ")]
    if len(keys) == 1 and re.fullmatch(r"[\w ]+", keys[0]):
        fields = set(keys[0].split()) - {"descending", "notsorted", "groupformat"}
        if fields:
            for stmt in body:
                if re.match(r"(?:set|merge|update|modify|by)\b", stmt):
                    continue
                if re.search(r"\bthen\s+(?:set|merge|update|modify)\b", stmt):
                    continue
                for ref, key in re.findall(r"(?<![.&\w])(first|last)\.(\w+)\b(?![.&])", stmt):
                    if key not in fields:
                        yield (f"{step.upper()} 引用了 {ref.upper()}.{key.upper()}，但本步 BY 仅包含 "
                               f"{', '.join(sorted(fields)).upper()}。请统一排序键、BY 与 FIRST./LAST. 分组变量，否则可能整组漏计。")

    # Only the simple, unconditional reset/read/increment/key pattern. A group
    # reset, loop, conditional assignment or a retained counter is not proof.
    body = [s for s in body if not s.startswith("by ")]
    for i in range(len(body) - 3):
        init, read, inc, assign = body[i:i+4]
        match = re.fullmatch(r"(\w+)\s*=\s*0", init)
        if not match or not re.match(r"(?:set|merge) ", read):
            continue
        var = match[1]
        row = re.fullmatch(r"((?:row|line|seq)_?(?:id|no|num|n)?)\s*=\s*" + var, assign)
        if (row and row[1] in dedup and re.fullmatch(var + r"\s*\+\s*1", inc)
                and not any(re.search(r"\b(?:do|if|retain)\b", s) for s in body[:i])
                and not any(re.search(rf"\b{row[1]}\s*=", s) for s in body[i+4:])):
            yield (f"{step.upper()} 在每次读记录前重置 {var}=0，导致 {row[1]} 恒为 1。"
                   "若用于合并或 NODUPKEY，请改用 _N_ 或只初始化一次的累计序号。")


def formatting_warnings(code, note):
    """Identify possible loss of source flags or zero-denominator tokens."""
    warnings = []
    stored = re.findall(r"\b(?:display|show|report)\s+([^.;]+?)\s+as\s+stored\b", note or "", re.I)
    for names in stored:
        for var in re.findall(r"\b[A-Z][A-Z0-9_]*\b", names):
            # Only report a concrete if/else that writes the same output field.
            if re.search(rf"\bif\s+{var}\s*=\s*['\"]Y['\"]\s+then\s+do\s*;"
                         rf"(?:(?!\bend\s*;).)*?\b(\w+)\s*=[^;]*\b{var}\b[^;]*;"
                         r"\s*end\s*;\s*else\s+\1\s*=\s*(['\"])\s*\2\s*;", code, re.I | re.S):
                warnings.append(f"编程说明要求原样展示 {var}，但非 Y 分支写入空白。请保留原始标志，仅条件追加说明。")
    for call in re.finditer(r"%tfl_fmt_npct\s*\(([^;]+)\)\s*;", code, re.I):
        args = dict(re.findall(r"\b(n|dn|out)\s*=\s*(\w+)\b", call[1].lower()))
        if not {"n", "dn", "out"} <= args.keys():
            continue
        override = rf"\s*if\s+{args['n']}\s*=\s*0\s+then\s+{args['out']}\s*=\s*['\"]0['\"]\s*;"
        if re.match(override, code[call.end():call.end()+256], re.I):
            warnings.append(f"宏已处理零例，额外覆盖 {args['out']} 可能抹掉分母 {args['dn']} 为零时的 (NE)。")
    return list(dict.fromkeys(warnings))


def unused_note_inputs(program: str) -> set[str]:
    """Prove a narrow dead assignment case. Unknown syntax keeps the NOTE blocking.

    Require explicit KEEP, no implicit variable lists, and no reads of the target.
    A variable seen elsewhere (including other steps) cannot be attributed safely.
    """
    from collections import Counter
    from .sas_reports import _strip_sas_comments

    text = _strip_sas_comments(program).lower()
    if re.search(r"[%&]|\b(?:datalines4?|cards4?|array|_all_|_character_|_numeric_)\b", text):
        return set()
    text = re.sub(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"", "0", text)
    tokens = Counter(re.findall(r"\b[a-z_]\w*\b", text))
    unused = set()
    name = r"[a-z_]\w*"
    for block in re.finditer(rf"(?:^|(?<=;))\s*data\s+(?:{name}\.)?{name}\s*;(.*?)\brun\s*;", text, re.S):
        body = block[1]
        keep = re.findall(r"(?:^|;)\s*keep\s+([^;]+)", body)
        if len(keep) != 1 or not re.fullmatch(r"[\w\s]+", keep[0]):
            continue
        # Keep the proof local to simple straight-line steps.
        simple = re.compile(rf"(?:set\s+(?:{name}\.)?{name}|keep\s+[\w\s]+|"
                            rf"if\s+missing\s*\(\s*{name}\s*\)\s+then\s+do|end|"
                            rf"{name}\s*=\s*(?:{name}|[+.-]?\d+(?:\.\d*)?|\.))")
        if not all(simple.fullmatch(s.strip()) for s in body.split(";") if s.strip()):
            continue
        for source, target in re.findall(
                rf"(?:^|;)\s*if\s+missing\s*\(\s*({name})\s*\)\s+then\s+do\s*;\s*"
                rf"({name})\s*=\s*[^;]+;\s*end\s*;", body):
            if not target.startswith("_") and tokens[source] == tokens[target] == 1:
                unused.add(source)
    return unused
