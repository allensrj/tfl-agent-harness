"""Conservative diagnostics for statically resolvable DATA steps (literals masked)."""
import re


def data_step_errors(masked: str) -> list[str]:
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
    return errors


def _step_errors(statements, dedup):
    step, *body = statements
    if any(re.match(r"%(?!tfl_fmt_)", s) for s in body):
        return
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
