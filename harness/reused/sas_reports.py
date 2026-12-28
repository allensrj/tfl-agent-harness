"""OpenSAS report contract and validators adapted from TFL CodeGen 2026-10-29."""

from __future__ import annotations

from collections import Counter, defaultdict
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Literal

import pyreadstat
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from ..common import read_xport
from ..specs import PDF_ORIENTATION
from .sas_data_steps import data_step_errors
from .program_header import validate_program_header
from .rounding_rules import EVENT_PATTERN, decimal_places, normalize_count, validate_cell_by_rounding_rule
from .row_labels import label_text, normalize_row_label as _normalize_row_label
from .shell_parser import output_kind
from .tracker_reader import programming_note
from .statistical_checks import check_paired_counts, check_statistical_relationships, is_baseline_heading, summary_headings
from .statistical_acceptance import ExpectedReport, StatisticalAcceptance, verify_expected_values


class HeaderNRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    column: str = Field(min_length=1, max_length=8, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    where_column: str | None = Field(default=None, min_length=1, max_length=8, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    where_value: str | None = Field(default=None, min_length=1, max_length=500)

    @model_validator(mode="after")
    def complete_filter(self):
        if (self.where_column is None) != (self.where_value is None):
            raise ValueError("header_n 的 where_column 与 where_value 必须一起提供")
        return self


class ReportColumn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=8, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    label: str = Field(max_length=200)
    header_n: HeaderNRef | None = None


METHOD_PATTERN = r"^[A-Za-z][A-Za-z0-9_-]{0,31}$"
_PROGRAMMING_FOOTNOTE_RE = re.compile(
    r"\s*(?:Notes?\s+to\s+(?:programming|programmers?)|Programming\s+notes?\b|编程说明|编程注)",
    re.I,
)
_FOOTNOTE_PUNCT_TRANS = str.maketrans("–—−‘’“”", "---''\"\"")


def title_methods(title):
    mentions = re.findall(r"\b(?:OC|Observed\s+Cases?|LOCF|Last\s+Observation\s+Carried\s+Forward)\b", title, re.I)
    return {"OC" if m.lower().startswith(("oc", "observed")) else "LOCF" for m in mentions}


def approved_identity(display):
    methods = title_methods(display.get("title") or "")
    method = (display.get("analysis_method") or "").upper()
    if method and methods and method not in methods:
        raise ValueError("获批标题与 display.analysis_method 冲突。")
    return (method or (next(iter(methods)) if len(methods) == 1 else None),
            (display.get("parameter") or "").upper() or None)


class ReportSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(default_factory=str, min_length=1, max_length=500)
    columns: list[ReportColumn] = Field(min_length=1, max_length=20)
    orientation: Literal["landscape"] = PDF_ORIENTATION
    footnotes: list[str] = Field(default_factory=list, max_length=20)
    analysis_method: str | None = Field(default=None, pattern=METHOD_PATTERN)
    parameter: str | None = Field(default=None, min_length=1, max_length=8, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    allow_all_zero: bool = False

    @model_validator(mode="after")
    def unique_columns(self):
        mentions = title_methods(self.title)
        if self.analysis_method and mentions and mentions != {self.analysis_method.upper()}:
            raise ValueError(f"报告标题与 analysis_method={self.analysis_method} 冲突")
        names = [column.name.casefold() for column in self.columns]
        if len(names) != len(set(names)):
            raise ValueError("报告列名必须唯一（SAS 列名不区分大小写）")
        return self


class AdditionalReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,47}$")
    xpt: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,47}\.xpt$")
    report_spec: ReportSpec | None = None
    title: str | None = Field(default=None, min_length=1, max_length=500)
    analysis_method: str | None = Field(default=None, pattern=METHOD_PATTERN)
    parameter: str | None = Field(default=None, min_length=1, max_length=8, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    allow_all_zero: bool = False

    @model_validator(mode="after")
    def complete_spec(self):
        if self.report_spec is None and self.title is None:
            raise ValueError("附加报告必须提供完整 report_spec，或提供 title 以继承主报告列/脚注")
        if self.report_spec is not None and any(value is not None for value in (self.title, self.analysis_method, self.parameter)):
            raise ValueError("完整 report_spec 和顶层继承覆盖字段不能混用")
        return self


ADDITIONAL_REPORTS = TypeAdapter(Annotated[list[AdditionalReport], Field(max_length=63)])


_QUOTED_SECTION = r"""(?:'[^'\n]+'|"[^"\n]+"|‘[^’\n]+’|“[^”\n]+”)"""
_CONTINUATION = re.compile(
    rf"\bstart\s+(?:a\s+)?new\s+page\s+and\s+continue\s+with\s*:?\s*"
    rf"({_QUOTED_SECTION}(?:\s*(?:,\s*(?:and\s+)?|and\s+){_QUOTED_SECTION})*)",
    re.I,
)


def extract_required_continuation_sections(programming_note: str | None) -> list[str]:
    sections = {}
    for directive in _CONTINUATION.finditer(" ".join((programming_note or "").split())):
        for quoted in re.finditer(_QUOTED_SECTION, directive[1]):
            title = quoted[0][1:-1].strip()
            if title:
                sections.setdefault(title.casefold(), title)
    return list(sections.values())


def requires_oc_locf(note):
    return bool(re.search(r"separate\s+Observed\s+Case", note, re.I) and "LOCF" in note.upper())


def report_set(
    primary: dict, additional: list[dict] | None, tracker: dict | None = None,
    expectations: StatisticalAcceptance | None = None, *, shell: dict | None = None,
    display: dict | None = None,
) -> list[tuple[str, str, ReportSpec]]:
    display = display or {}
    shell = shell or {}
    main = _approved_report_display(ReportSpec.model_validate(primary), display, shell)
    note = programming_note(tracker)
    dual = len(title_methods(display.get("title") or "")) > 1 or requires_oc_locf(note)
    reports = [("primary", "final.xpt", main)]
    for extra in ADDITIONAL_REPORTS.validate_python([] if additional is None else additional, strict=True):
        if extra.report_spec is None:
            overrides = extra.model_dump(include={"title", "analysis_method", "parameter"}, exclude_none=True)
            spec = ReportSpec.model_validate({**main.model_dump(), **overrides, "allow_all_zero": extra.allow_all_zero})
        else:
            spec = extra.report_spec
            if "allow_all_zero" in extra.model_fields_set:
                spec = spec.model_copy(update={"allow_all_zero": extra.allow_all_zero})
        expected = expectations.reports.get(extra.id) if expectations else None
        spec = _approved_report_display(spec, display, shell, allow_variant=dual or bool(
            expected and expected.analysis_method))
        reports.append((extra.id, extra.xpt, spec))
    for index in [0, 1]:
        keys = [r[index].casefold() for r in reports]
        if len(keys) != len(set(keys)) or (index == 1 and "output.xpt" in keys):
            raise ValueError("报告 id 和 XPT 文件名必须分别唯一，primary、final.xpt 和 output.xpt 保留给主报告")
    required_sections = extract_required_continuation_sections((shell or {}).get("programming_note"))
    covered_sections = set()
    longest_first = sorted(required_sections, key=len, reverse=True)
    for _, _, spec in reports:
        title = " ".join(spec.title.split()).casefold()
        section = next((name for name in longest_first if name.casefold() in title), None)
        if section:
            covered_sections.add(section)
    missing_sections = [name for name in required_sections if name not in covered_sections]
    if missing_sections:
        raise ValueError("Shell 要求另起页展示分节：" + "、".join(missing_sections)
                         + "。请在 additional_reports 中声明各分节标题，并导出对应的 XPT 文件。")
    if expectations is not None:
        actual = {name: spec for name, _, spec in reports}
        if actual.keys() != expectations.reports.keys():
            raise ValueError(f"报告变体与验收清单不符：缺少 {sorted(expectations.reports.keys() - actual.keys())}，多余 {sorted(actual.keys() - expectations.reports.keys())}")
        for name, expected in expectations.reports.items():
            spec = actual[name]
            if any((getattr(spec, field) or "").upper() != (getattr(expected, field) or "").upper()
                   for field in expected.model_fields_set & {"analysis_method", "parameter"}):
                raise ValueError(f"报告 {name} 的分析方法或参数与验收清单不符")
    if dual:
        methods = {spec.analysis_method.upper() if spec.analysis_method else None for _, _, spec in reports}
        if not {"OC", "LOCF"} <= methods:
            raise ValueError("Tracker 或获批标题要求 OC 和 LOCF 两节：用 additional_reports 声明分节并填写 analysis_method，Harness 将验收后发布一份 PDF/XPT")
        parameters = set()
        for item_range in re.finditer(r"\bPARAMCD\s*=\s*([A-Z]\w*?)(\d+)\s*[-–]\s*\1(\d+)\b", note, re.I):
            prefix, start, end = item_range.groups()
            first, last = int(start), int(end)
            if len(start) == len(end) and 0 <= last - first < 64:
                parameters.update(f"{prefix.upper()}{i:0{len(start)}d}" for i in range(first, last + 1))
        if parameters:
            main = re.search(r"\bPARAMCD\s*=\s*(\w+)\s*;", note, re.I)
            if main:
                parameters.add(main[1].upper())
            actual = {
                (spec.parameter.upper() if spec.parameter else None,
                 spec.analysis_method.upper() if spec.analysis_method else None)
                for _, _, spec in reports
            }
            missing = {(p, m) for p in parameters for m in ("OC", "LOCF")} - actual
            if missing:
                raise ValueError("Tracker 所列参数缺少 OC 或 LOCF 表内分节，核对 report_spec.parameter/analysis_method：" + str(sorted(missing)))
    return reports


def _approved_report_display(spec: ReportSpec, display: dict, shell: dict, *, allow_variant=False) -> ReportSpec:
    from .report_pdf import report_title_text

    approved_title = display.get("title") or ""
    approved_notes = [
        note for note in (display.get("footnotes") or [])
        if note.strip() and not _PROGRAMMING_FOOTNOTE_RE.match(note)
    ]
    title = spec.title or approved_title
    if not title:
        raise ValueError("报告须提供 title，或在获批 display.title 中定义标题。")

    method, parameter = approved_identity(display)
    if method and not allow_variant and (spec.analysis_method or "").upper() != method:
        raise ValueError(f"获批分析方法为 {method}，请核对报告标题和 analysis_method。")
    if parameter and (spec.parameter or "").upper() != parameter:
        raise ValueError(f"获批参数为 {parameter}，请核对 report_spec.parameter。")
    if title_methods(title) and not spec.analysis_method:
        raise ValueError("标题指定了分析方法，请显式提供 analysis_method。")

    def base_title(text):
        text = re.split(r"\bCategory\s*:", report_title_text(text, shell), maxsplit=1, flags=re.I)[0]
        method = r"(?:OC|Observed\s+Cases?|LOCF|Last\s+Observation\s+Carried\s+Forward)"
        text = re.sub(rf"\s+[-–—|:]\s*{method}(?:\s*(?:and|/|&|,)\s*{method})?\s*$", "", text, flags=re.I)
        return re.findall(r"[^\W_]+", text.casefold())

    if approved_title:
        base = base_title(approved_title)
        if base_title(title)[:len(base)] != base:
            raise ValueError(f"报告 title 必须保留获批标题：{approved_title}")
    notes = spec.footnotes if "footnotes" in spec.model_fields_set else approved_notes

    def norm_note(text: str) -> str:
        return " ".join(str(text).translate(_FOOTNOTE_PUNCT_TRANS).split())

    remaining = iter(norm_note(note) for note in notes)
    for note in approved_notes:
        pieces = re.split(r"(?i)(?<!\w)(x{1,2}\.x{1,2})(?!\w)", norm_note(note))
        pattern = "".join(
            (rf"(?:(?i:{re.escape(piece)})|\d+\.\d+(?:\.\d+)*)" if index % 2 else re.escape(piece))
            for index, piece in enumerate(pieces)
        )
        if not any(re.fullmatch(pattern, candidate) for candidate in remaining):
            raise ValueError(f"报告 footnotes 缺少获批脚注或顺序有误：{note}")
    if title != spec.title or notes != spec.footnotes:
        spec = ReportSpec.model_validate({**spec.model_dump(), "title": title, "footnotes": notes})
    return spec


def _strip_sas_comments(code: str) -> str:
    """Strip both /* ... */ block comments and statement-level * ... ; comments while preserving strings."""
    out: list[str] = []
    i = 0
    n = len(code)
    at_stmt_start = True
    while i < n:
        ch = code[i]
        # Block comment /* ... */
        if ch == "/" and i + 1 < n and code[i + 1] == "*":
            end = code.find("*/", i + 2)
            if end == -1:
                out.append(" " * (n - i))
                break
            out.append("\n" * code[i : end + 2].count("\n"))
            i = end + 2
            continue
        # Statement comment: * ... ; (also handles %* ... ;)
        if at_stmt_start and (ch == "*" or (ch == "%" and i + 1 < n and code[i + 1] == "*")):
            end = code.find(";", i + 1)
            if end == -1:
                out.append(" " * (n - i))
                break
            out.append("\n" * code[i : end + 1].count("\n"))
            i = end + 1
            at_stmt_start = True
            continue
        # Quoted strings: preserve intact so comments inside quotes aren't stripped
        if ch in {"'", '"'}:
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                c = code[i]
                out.append(c)
                i += 1
                if c == quote:
                    if i < n and code[i] == quote:
                        out.append(code[i])
                        i += 1
                        continue
                    break
            at_stmt_start = False
            continue
        out.append(ch)
        if ch == ";":
            at_stmt_start = True
        elif not ch.isspace():
            at_stmt_start = False
        i += 1
    return "".join(out)


def static_sas(code: str, *, require_header: bool = False, task_id: str | None = None, expected_model=None) -> list[str]:
    errors = [issue["message"] for issue in validate_program_header(code, "sas", task_id=task_id, expected_model=expected_model)] if require_header else []
    if not code.strip():
        return errors + ["SAS 程序为空"]
    if len(code) > 1_000_000:
        return ["SAS 程序超过大小上限"]
    text = _strip_sas_comments(code)
    macros = {name.casefold() for name in re.findall(r"%let\s+(\w+)", text, re.I)}
    for parameters in re.findall(r"%macro\s+\w+\s*\(([^)]*)\)", text, re.I):
        macros.update(name.casefold() for name in re.findall(r"(?:^|,)\s*(\w+)", parameters))
    quoted_refs = {name.casefold() for literal in re.findall(r"'(?:''|[^'])*'", text) for name in re.findall(r"&([A-Za-z_]\w*)", literal)}
    unresolved = sorted(macros & quoted_refs)
    if unresolved:
        errors.append("SAS 单引号不会展开宏变量：" + ", ".join(unresolved) + "；LIBNAME XPORT 路径和筛选条件中需要展开宏变量的字符串必须使用双引号，否则会写出字面 &xpt 文件或错误地筛空数据")
    for macro, body in re.findall(r"%macro\s+(\w+)\b[^;]*;(.*?)%mend\b", text, re.I | re.S):
        if len(re.findall(r"%" + re.escape(macro) + r"\s*\(", text, re.I)) > 1 and re.search(r"\blibname\s+\w+\s+xport\s+['\"][^'\"]*&", body, re.I):
            errors.append("OpenSAS XPORT 库引用重绑定会指向最后一个文件：多次调用的宏请为每个输出使用唯一 LIBREF，如 LIBNAME &mem XPORT \"/work/output/data/&xpt\"; DATA &mem..final;，不要重复绑定同一个 dout/outx")
    # Mask string literals when scanning for statement-level dangerous commands so strings/PUT args don't false-positive.
    masked_strings = re.sub(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"", "' '", text)
    errors.extend(data_step_errors(masked_strings, raw_text=text))
    if re.search(r"(?:^|;)\s*(?:x|systask)\s+['\"]|%sysexec\b|(?:^|;)\s*filename\b[^;]*\b(?:pipe|url|socket)\b|%include\b", masked_strings, re.I):
        errors.append("程序包含不允许的系统命令、网络或 include")
    if re.search(r"\bif\s+missing\s*\(\s*(\w+)\s*\)\s+then\s+\1\s*=\s*(['\"])\s*\2", text, re.I):
        errors.append("OpenSAS 字符长度风险：IF MISSING(x) THEN x='' 在 TRANSPOSE 输出再 MERGE 时可能把继承字符列截成单字符；字符缺失本来就是空白，请直接复制并显式声明展示列 LENGTH")
    if re.search(r"\bselect\b[^;]*\binto\s*:", masked_strings, re.I):
        errors.append("当前执行环境不使用 PROC SQL SELECT INTO；人数可用 PROC FREQ OUT= 的 COUNT，或 DATA 步累计，并通过数据集传递分母")
    if re.search(r"\barray\s+\w+\s*\[", masked_strings, re.I):
        errors.append("OpenSAS 的 ARRAY 声明必须使用花括号，例如 ARRAY values{4}，不要用方括号声明")
    if re.search(r"\barray\b[^;]*\b\w+\s*--\s*\w+", masked_strings, re.I):
        errors.append("OpenSAS ARRAY 不使用双横线变量范围（如 S01--S20）；请根据真实变量顺序显式列出全部数组成员")
    for block in re.findall(r"\bproc\s+(?:means|summary)\b(.*?)\brun\s*;", masked_strings, re.I | re.S):
        classes = re.search(r"\bclass\s+([^;]+);", block, re.I)
        analysis = re.search(r"\bvar\s+([^;]+);", block, re.I)
        if classes and analysis and set(classes.group(1).upper().split()) & set(analysis.group(1).upper().split()):
            errors.append("OpenSAS MEANS 的 CLASS 变量不能同时作为分析 VAR，否则 OUTPUT 列重名；组人数用 FREQ，连续 VAR 使用实际分析数值")
    for header in re.findall(r"\bproc\s+transpose\b([^;]*);", masked_strings, re.I):
        stripped = re.sub(r"\([^)]*\)", " ", header)
        stripped = re.sub(r"\b[A-Za-z_]\w*\s*=\s*[^\s;]+", " ", stripped)
        if re.search(r"\bid\b", stripped, re.I):
            errors.append("PROC TRANSPOSE 中 ID 是独立语句而非 PROC 选项：请写为 PROC TRANSPOSE DATA=... OUT=...; ID <变量>; VAR <变量>; RUN;")
            break
    if re.search(r"(?:^|;)\s*input\b[^;]*\s&(?:\s|\$|;)", masked_strings, re.I):
        errors.append("OpenSAS 不支持 INPUT 语句的 & 列表输入修饰符；构造元数据行框架请改用 DATA 步显式赋值加 OUTPUT（避免 DATALINES + INPUT &）。")
    if re.search(r"(?:^|;)\s*retain\b[^;]*\$\d+", masked_strings, re.I):
        errors.append("SAS RETAIN 语句不能写字符长度说明（如 $200）；请先用 LENGTH 变量 $200; 声明字符长度，再使用 RETAIN。")
    if re.search(r"\bnotmissing\s*\(", masked_strings, re.I):
        errors.append("OpenSAS 不支持 notmissing() 函数；请改用 not missing(...)。")
    if re.search(r"(?:^|;)\s*set\b[^;]*\bpoint\s*=", masked_strings, re.I):
        errors.append(
            "OpenSAS 对 SET ... POINT= 支持受限（不支持嵌套/多 SET 或 BY），且对稀疏汇总表按物理行号取数极易错位；"
            "请改用显式键 MERGE（先 PROC SORT BY 键）或 PROC SQL LEFT JOIN，不要使用 POINT=。"
        )
    for block in re.findall(r"\bproc\s+transpose\b[^;]*;(.*?)\brun\s*;", masked_strings, re.I | re.S):
        if re.search(r"(?:^|;)\s*prefix\s+[A-Za-z_]\w*\s*;", block, re.I):
            errors.append("PROC TRANSPOSE 中 PREFIX 是 PROC 语句选项而非独立语句：请写为 PROC TRANSPOSE DATA=... OUT=... PREFIX=V; ... RUN;。")
            break
    if re.search(r"(?<![A-Za-z0-9_)])\b([A-Za-z_]\w*)\s*\|\|\s*['\"]\s*(?:\(|,)\s*['\"]\s*\|\|\s*([A-Za-z_]\w*)(?!\s*\()", text):
        errors.append("SAS 中直接用 var1 || ' (' || var2 拼接字符变量会保留定长尾部空格导致单元格超宽或截断；请改用 strip(var1) || ' (' || strip(var2) || ')'，或直接调用预加载宏 %tfl_fmt_meansd / %tfl_fmt_minmax / %tfl_fmt_npct。")
    if re.search(r"\bcats\s*\([^;]*,\s*(['\"])\s+\1\s*,", text, re.I):
        errors.append("SAS 的 CATS() 会剥离所有参数的首尾空格，传入 ' ' 分隔符会被完全吞掉（导致如 2/86 + (2.3) 粘连错位）；请改用 CATX(' ', ...)、strip(a) || ' ' || strip(b)，或直接调用预加载宏 %tfl_fmt_npct / %tfl_fmt_ratio_npct。")
    for block in re.findall(r"\bdata\b[^;]*;(.*?)\brun\s*;", masked_strings, re.I | re.S):
        if re.search(r"\bif\s+_n_\s*=\s*1\s+then\s+set\b", block, re.I):
            rest = re.sub(r"\bif\s+_n_\s*=\s*1\s+then\s+set\b[^;]*;", "", block, flags=re.I)
            has_other_in = bool(re.search(r"(?:^|;)\s*(?:set|merge)\b", rest, re.I))
            has_stop = bool(re.search(r"(?:^|;)\s*stop\s*;", rest, re.I))
            if not has_other_in and not has_stop:
                errors.append(
                    "OpenSAS 中 DATA 步仅用 'if _N_=1 then set ...;' 读入单行数据集且末尾缺少 'stop;' 语句时，"
                    "DATA 步会隐式多循环一轮导致所有行静默翻倍（如 21 行变 42 行）；请在 run; 前补写 stop;，或改为无条件 set <单行数据集>;"
                )
                break
    if re.search(r"\bput\s*\([^;]*-\s*3653\b[^;]*,\s*yymmdd", text, re.I):
        errors.append(
            "OpenSAS 的 yymmdd10. 格式已正确使用 SAS 1960-01-01 日期纪元，严禁减 3653 天（会导致全部日期错误回退 10 年，如 2014→2004）；"
            "请直接写 put(TRTSDT, yymmdd10.)。若 R 与 SAS 相差 10 年，请修复 R 端误写 as.Date(as.numeric(x), origin='1960-01-01') 的问题（改为 tfl_fmt_date(x)）。"
        )
    return errors


def align_spec_columns(data: dict, spec: ReportSpec) -> ReportSpec:
    """Resolve SAS case-insensitive XPT column names (exact match first, unique casefold fallback)."""
    by_cf: dict[str, list[str]] = defaultdict(list)
    for key in data:
        by_cf[key.casefold()].append(key)

    def _resolve(name: str) -> str:
        if name in data:
            return name
        matches = by_cf.get(name.casefold(), ())
        return matches[0] if len(matches) == 1 else name

    updated = spec.model_copy(deep=True)
    for column in updated.columns:
        column.name = _resolve(column.name)
        if column.header_n:
            column.header_n.column = _resolve(column.header_n.column)
            if column.header_n.where_column:
                column.header_n.where_column = _resolve(column.header_n.where_column)
    return updated


def _report_headers(data: dict, spec: ReportSpec) -> list[str]:
    headers = []
    for column in spec.columns:
        label = column.label
        if column.header_n:
            reference = column.header_n
            if "{N}" not in label:
                raise ValueError(f"{column.name} 提供 header_n 时，label 必须含 {{N}}")
            if reference.column not in data:
                raise ValueError(f"header_n 引用的 XPT 列不存在：{reference.column}")
            values = data[reference.column]
            if reference.where_column:
                if reference.where_column not in data:
                    raise ValueError(f"header_n 筛选列不存在：{reference.where_column}")
                matches = [i for i, value in enumerate(data[reference.where_column]) if str(value).strip() == reference.where_value.strip()]
                if len(matches) != 1:
                    raise ValueError(f"{column.name} 的 header_n 条件须唯一匹配一行，实际 {len(matches)} 行")
                values = [values[matches[0]]]
            numbers = set()
            for value in values:
                if value is None or str(value).strip() == "":
                    continue
                try:
                    number = Decimal(str(value).strip())
                except InvalidOperation as exc:
                    raise ValueError(f"{column.name} 的 header_n 必须引用 XPT 中已计算的非负整数计数") from exc
                if not number.is_finite() or number < 0 or number != number.to_integral_value():
                    raise ValueError(f"{column.name} 的 header_n 必须是非负整数")
                numbers.add(int(number))
            if len(numbers) != 1:
                raise ValueError(f"{column.name} 的 header_n 取值不唯一或为空；请提供准确筛选条件或恒定分母列")
            label = label.replace("{N}", str(next(iter(numbers))))
        if re.search(r"\bN\s*=\s*(?:x{2,}|\.{2,}|\{N\})|\{N\}", label, re.I):
            raise ValueError(f"报告表头存在未替换的 N 占位符：{column.name}；请用 header_n 引用最终 XPT 中已计算的分母")
        if column.header_n is None and re.search(r"\bN\s*=\s*\d", label, re.I):
            raise ValueError(f"{column.name} 的 N 表头必须使用 header_n 引用 XPT 实算分母，不能在 label 中硬编码人数")
        headers.append(label)
    return headers


def validate_header_n_consistency(headers: list[str], shell: dict) -> None:
    """Require columns sharing a Shell spanning (N = xx) header to resolve to the same N."""
    table = (shell or {}).get("table") or {}
    stub_count = max(1, int(table.get("row_label_columns") or 1))
    col_count = len(headers)
    if col_count <= stub_count:
        return

    n_spans: list[tuple[int, int, str]] = []
    explicit_spans = table.get("header_spans")
    if isinstance(explicit_spans, list) and explicit_spans:
        # Map (row, col) -> text for parent label context
        by_rc = {(int(s.get("row", 0)), int(s.get("col", 0))): str(s.get("text") or "").strip() for s in explicit_spans}
        for s in explicit_spans:
            col = int(s.get("col", 0))
            colspan = int(s.get("colspan", 1))
            row = int(s.get("row", 0))
            text = str(s.get("text") or "")
            if col >= stub_count and colspan > 1 and re.search(r"\bN\s*=", text, re.I):
                parent = next(
                    (by_rc[(r, col)] for r in range(row - 1, -1, -1) if by_rc.get((r, col)) and by_rc[(r, col)].casefold() != "baseline"),
                    "",
                )
                label = " ".join((parent + " " + text).split()) if parent else " ".join(text.split())
                n_spans.append((col, min(col + colspan, col_count), label))
    else:
        hdr_rows = [list(r.get("cells") or []) for r in (table.get("rows") or []) if r.get("is_header")]
        for r_idx, row in enumerate(hdr_rows):
            if len(row) < col_count:
                continue
            c = stub_count
            while c < col_count:
                raw = " ".join(str(row[c]).split())
                end = c + 1
                if raw and re.search(r"\bN\s*=", raw, re.I):
                    while (
                        end < col_count
                        and " ".join(str(row[end]).split()) == raw
                        and all(" ".join(str(hdr_rows[p][c]).split()) == " ".join(str(hdr_rows[p][end]).split()) for p in range(r_idx))
                    ):
                        end += 1
                    if end - c > 1:
                        parent = next(
                            (" ".join(str(hdr_rows[p][c]).split()) for p in range(r_idx - 1, -1, -1)
                             if " ".join(str(hdr_rows[p][c]).split()) and " ".join(str(hdr_rows[p][c]).split()).casefold() != "baseline"),
                            "",
                        )
                        label = f"{parent} {raw}".strip()
                        n_spans.append((c, end, label))
                c = end

    for start_col, end_col, span_label in n_spans:
        resolved_ns: list[int] = []
        for idx in range(start_col, end_col):
            m = re.search(r"\bN\s*=\s*(\d+)\b", str(headers[idx]), re.I)
            if m:
                resolved_ns.append(int(m[1]))
        if len(resolved_ns) >= 2 and len(set(resolved_ns)) > 1:
            shown = "、".join(str(n) for n in resolved_ns)
            raise ValueError(
                f"表头跨列分母 (N=...) 在同一治疗组跨列范围内不一致（{span_label}：{shown}）；"
                "Shell 跨列 (N=xx) 必须使用该治疗组统一的受试者人数 N，不能按基线子分类或单个参数分别取值。"
            )


def _schema_observed_levels(schemas: dict | None, dataset: str, variable: str) -> set[str]:
    if not isinstance(schemas, dict) or not variable:
        return set()
    ds_upper = dataset.upper()
    targets = [
        schema for name, schema in schemas.items()
        if not ds_upper or str(name).upper() == ds_upper
    ]
    if not targets:
        targets = list(schemas.values())
    observed: set[str] = set()
    for schema in targets:
        if not isinstance(schema, dict):
            continue
        for field in schema.get("variables") or ():
            if str(field.get("name") or "").upper() != variable.upper():
                continue
            profile = field.get("profile") or field
            levels = profile.get("levels", profile.get("observed_values"))
            if isinstance(levels, list):
                observed.update(
                    str(v).strip() for v in levels
                    if v is not None and str(v).strip() not in {"", "<MISSING>"}
                )
    return observed


def validate_header_n_nonzero_arms(
    headers_or_limits: dict[str, int] | list[str],
    col_names: list[str],
    shell: dict,
    *,
    annotation: dict | None = None,
    schemas: dict | None = None,
    allow_all_zero: bool = False,
) -> None:
    """Reject N=0 on a treatment arm column when that arm provably exists in the frozen dataset."""
    if allow_all_zero or not isinstance(annotation, dict) or not isinstance(schemas, dict):
        return
    table = (shell or {}).get("table") or {}
    stub_count = max(1, int(table.get("row_label_columns") or 1))
    shell_cols = table.get("columns") or []
    if len(col_names) <= stub_count:
        return

    col_ns: dict[int, int] = {}
    if isinstance(headers_or_limits, dict):
        for idx, name in enumerate(col_names):
            if idx >= stub_count and name in headers_or_limits and headers_or_limits[name] is not None:
                col_ns[idx] = int(headers_or_limits[name])
    else:
        for idx in range(stub_count, min(len(col_names), len(headers_or_limits))):
            m = re.search(r"\bN\s*=\s*(\d+)\b", str(headers_or_limits[idx]), re.I)
            if m:
                col_ns[idx] = int(m[1])

    if not col_ns or not any(n > 0 for n in col_ns.values()) or not any(n == 0 for n in col_ns.values()):
        return

    treatment = (annotation.get("analysis") or {}).get("treatment") or {}
    trt_ds = str(treatment.get("dataset") or "")
    trt_var = str(treatment.get("variable") or "")
    observed = _schema_observed_levels(schemas, trt_ds, trt_var)
    if not observed:
        return
    obs_by_fold = {val.casefold(): val for val in observed}

    raw_display_map = (
        (treatment.get("selection") or {}).get("display_labels")
        or treatment.get("display_labels")
        or {}
    )
    disp_to_raw: dict[str, list[str]] = {}
    if isinstance(raw_display_map, dict):
        for raw_val, disp_val in raw_display_map.items():
            raw_s = str(raw_val).strip()
            disp_s = str(disp_val).strip()
            if raw_s and disp_s and raw_s.casefold() in obs_by_fold:
                disp_to_raw.setdefault(disp_s.casefold(), []).append(obs_by_fold[raw_s.casefold()])

    for idx, n_val in sorted(col_ns.items()):
        if n_val != 0:
            continue
        col_meta = shell_cols[idx] if idx < len(shell_cols) else {}
        val_label = str(col_meta.get("validation_label") or "").strip()
        raw_hdr = str(col_meta.get("header") or "").strip()
        clean_hdr = re.sub(r"\(?\s*\bN\s*=\s*(?:x+|\{N\}|\d+)\s*\)?", " ", raw_hdr, flags=re.I)
        clean_hdr = re.sub(r"\bn\s*\(\s*%\s*\)(?:\s*\[[^\]]+\])?", " ", clean_hdr, flags=re.I)
        clean_hdr = " ".join(clean_hdr.split()).strip(" -|:/")

        matched_raw = None
        for candidate in (val_label, clean_hdr):
            if not candidate:
                continue
            cf = candidate.casefold()
            if cf in obs_by_fold:
                matched_raw = obs_by_fold[cf]
                break
            if cf in disp_to_raw:
                matched_raw = disp_to_raw[cf][0]
                break
        if matched_raw:
            shown_col = val_label or clean_hdr or col_names[idx]
            raise ValueError(
                f"治疗组列 {col_names[idx]}（{shown_col}）的表头分母 N=0，但冻结数据 {trt_ds or 'ADaM'}.{trt_var} "
                f"中实际存在 {matched_raw!r} 记录；疑似按 USUBJID 误去重（如多阶段滴定表丢弃后续剂量组）或治疗分组筛选错误。"
            )


def required_header_ns(table):
    """Zero-based display positions, including merged Shell headers."""
    rows = [r.get("cells", []) for r in table.get("rows", []) if r.get("is_header")]
    rows += (table.get("matrix") or [])[:int(table.get("header_rows") or 0)]
    rows.append([c.get("header") for c in table.get("columns") or []])
    result = {i for row in rows for i, text in enumerate(row) if re.search(r"\bN\s*=", str(text), re.I)}
    for span in table.get("header_spans") or []:
        if re.search(r"\bN\s*=", str(span.get("text")), re.I):
            start = int(span["col"])
            result.update(range(start, start+int(span.get("colspan", 1))))
    return {i for i in result if i >= int(table.get("row_label_columns") or 1)}


def validate_report_shell(spec: ReportSpec, shell: dict) -> None:
    table = shell.get("table") or {}
    expected = table.get("column_count")
    if expected and len(spec.columns) != expected:
        raise ValueError(f"报告展示列数 {len(spec.columns)} 与 Shell 要求 {expected} 不符；辅助分母列不要加入展示 columns")
    invalid = [c.name for c in spec.columns if (c.header_n is not None) != ("{N}" in c.label)]
    if invalid:
        raise ValueError("header_n 和 label 中的 {N} 必须成对提供：" + ", ".join(invalid))
    for index in sorted(required_header_ns(table)):
        if index < len(spec.columns):
            actual = spec.columns[index]
            if actual.header_n is None or not re.search(r"\bN\s*=\s*\{N\}", actual.label, re.I):
                raise ValueError(f"Shell 第 {index+1} 列要求动态 N，必须保留 N 表头并提供 header_n。")
    for index, column in enumerate(table.get("columns") or []):
        label = str(column.get("header") or "")
        if index < len(spec.columns) and re.search(r"\bN\s*=", label, re.I):
            actual = spec.columns[index]
            expected_group = column.get("validation_label", re.split(r"\(?\s*N\s*=", label, flags=re.I)[0])
            def tokens(value):
                without_n = re.sub(r"\(?\s*\bN\s*=\s*\{N\}\s*\)?", " ", value, flags=re.I)
                return re.findall(r"\w+|[^\w\s]", without_n.casefold())
            required, given = tokens(expected_group), tokens(actual.label)
            if required and not any(given[i:i + len(required)] == required for i in range(len(given))):
                raise ValueError(f"报告第 {index+1} 列的治疗组名称/顺序必须与 Shell 一致：{expected_group.strip()}")
    for footnote in spec.footnotes:
        if _PROGRAMMING_FOOTNOTE_RE.match(footnote):
            raise ValueError("Programming Note 是实现说明，不能作为正式 PDF 脚注；请只保留正式脚注及来源")


def validate_display_data(data: dict, spec: ReportSpec, shell: dict) -> int:
    return validate_cell_patterns(data, [column.name for column in spec.columns], shell)


class DisplayMismatch(ValueError):
    def __init__(self, failures, cells):
        self.cells = cells
        super().__init__("XPT 展示单元格与 Shell 格式不符：" + "；".join(failures[:8]))


def validate_cell_patterns(data, names, shell, *, direct_reporter=False):
    from .pdf_checks import _shell_value_patterns, _VALUE_LIKE
    table = shell.get("table") or {}
    rows = [dict(row, row_id=f"row_{row.get('index', index)}")
            for index, row in enumerate(table.get("rows", []))
            if not row.get("is_header") and any(str(c).strip() for c in row.get("cells", []))]
    if not names:
        return 0
    stub_count = int(table.get("row_label_columns") or 1)
    size = len(data[names[0]])
    normalize = _normalize_row_label
    source_labels = [tuple(normalize(c) for c in row.get("cells", [])[:stub_count]) for row in rows]
    output_labels = [tuple(normalize(data[name][i]) for name in names[:stub_count]) for i in range(size)]
    groups = defaultdict(list)
    for label, row in zip(source_labels, rows):
        groups[label].append(row)
    occurrences = Counter()
    totals = Counter(output_labels)
    cells = []
    global_patterns = _shell_value_patterns(shell)
    headers = [c.get("header") or c.get("validation_label", "") for c in table.get("columns", [])]
    has_event_counts = any(EVENT_PATTERN.fullmatch(pattern) for pattern in global_patterns)
    failures = []
    checked = 0
    if _is_listing_shell(shell):
        # Listing Shell rows illustrate subject/event examples rather than fixed row labels.
        # Validate only genuinely numeric measurement columns (e.g. xxx.x, xx.xx, xx) at column level,
        # while allowing free-text (xxxx), dates (YYYY-MM-DD), demographic composites (xx / x / x), and codes (Yes/No).
        listing_col_patterns: dict[int, list[str]] = {}
        for col in range(stub_count, len(names)):
            col_pats = [
                re.sub(r"\s+", " ", str(r["cells"][col])).strip()
                for r in rows
                if col < len(r.get("cells", [])) and str(r["cells"][col]).strip()
            ]
            if col_pats and all(re.fullmatch(r"-?(?:x{2,3}|x{1,3}\.x+)", p, re.I) for p in col_pats):
                listing_col_patterns[col] = col_pats
        for i in range(size):
            for col in range(stub_count, len(names)):
                raw_val = data[names[col]][i]
                value = str(raw_val if raw_val is not None else "").strip()
                if not value:
                    continue
                if isinstance(raw_val, float) and raw_val.is_integer() and col in listing_col_patterns and all("." not in p for p in listing_col_patterns[col]):
                    value = str(int(raw_val))
                if re.search(r"(?<!\d)-0+(?:\.0+)?(?![\d.])", value):
                    msg = f"第 {i+1} 行 {names[col]}={value!r}: Negative zero is invalid."
                    failures.append(msg)
                    if len(cells) < 20:
                        cells.append({"row_id": None, "output_row": i + 1, "column": names[col],
                                      "expected": sorted(set(listing_col_patterns.get(col, []))), "actual": value[:150]})
                    continue
                if col not in listing_col_patterns:
                    continue
                if value in {"NE", "NA", "N/A", "--", "-", "."}:
                    continue
                col_pats = listing_col_patterns[col]
                is_int_only = all("." not in p for p in col_pats)
                ok = bool(re.fullmatch(r"-?\d+", value)) if is_int_only else bool(re.fullmatch(r"-?\d+(?:\.\d+)?", value))
                if not ok:
                    msg = f"第 {i+1} 行 {names[col]}={value!r}: Expected numeric value matching {sorted(set(col_pats))}."
                    failures.append(msg)
                    if len(cells) < 20:
                        cells.append({"row_id": None, "output_row": i + 1, "column": names[col],
                                      "expected": sorted(set(col_pats)), "actual": value[:150]})
                else:
                    checked += 1
        if failures:
            raise DisplayMismatch(failures, cells)
        return checked
    for i in range(size):
        label = output_labels[i]
        raw_labels = [label_text(data[name][i]) for name in names[:stub_count]]
        matches = groups[label]
        # Ignore purely visual spacers. Occurrences, not a global set of formats,
        # distinguish labels such as Other appearing in multiple sections.
        fixed = matches[occurrences[label]] if len(matches) == totals[label] else None
        occurrences[label] += 1
        for column in range(stub_count, len(names)):
            value = str(data[names[column]][i] if data[names[column]][i] is not None else "").strip()
            def fail(message):
                failures.append(message)
                if len(cells) < 20:
                    cells.append({"row_id": fixed["row_id"] if fixed else None, "output_row": i+1,
                                  "column": names[column], "expected": sorted(patterns), "actual": value[:150]})
            if fixed and column < len(fixed["cells"]):
                patterns = [" ".join(str(fixed["cells"][column]).split())]
                if patterns == [""]:
                    if value:
                        fail(f"第 {i+1} 行 {names[column]} 应为空白，实际 {value!r}")
                    continue
            else:
                matching = matches
                if not matching and stub_count > 1 and output_labels[i][-1]:
                    matching = [r for r, label in zip(rows, source_labels) if label[-1] == output_labels[i][-1]]
                patterns = list({re.sub(r"\s+", " ", str(r["cells"][column])).strip() for r in matching if column < len(r.get("cells", []))})
                if not patterns:
                    looks_like_event_count = has_event_counts and re.match(r"[-+]?\d+\s*\(", value)
                    if not _VALUE_LIKE.fullmatch(value) and not looks_like_event_count:
                        continue
                    patterns = global_patterns
                if set(patterns) == {""} and value and matching:
                    fail(f"第 {i+1} 行 {names[column]} 应为空白，实际 {value!r}")
                    continue
            raw_value = data[names[column]][i]
            if isinstance(raw_value, float):
                if raw_value.is_integer() and any(re.fullmatch(r"x+", p, re.I) for p in patterns):
                    value = str(int(raw_value))
                elif direct_reporter and any(re.fullmatch(r"x+\.x+", p, re.I) for p in patterns):
                    # Numeric XPT cells lose the decimal places used by reporter.
                    continue
            issue = validate_cell_by_rounding_rule(
                value, raw_labels, headers[column] if column < len(headers) else "", patterns,
            )
            if issue:
                fail(f"第 {i+1} 行 {label} / {names[column]}={value!r}: {issue}")
            elif value and any("x" in pattern for pattern in patterns):
                checked += 1
    if failures:
        raise DisplayMismatch(failures, cells)
    return checked


_SHELL_PLACEHOLDER_PATTERNS = (
    re.compile(
        r"^(?:soc|pt|hlt|hlgt|llt|atc(?:\s+level)?|lab\s*test|test|parameter|param|"
        r"visit|timepoint|period|cycle|category|subcategory|group|subgroup|treatment|"
        r"arm|cohort|dose|term|event|medication|drug|reason|finding|region|country|site)"
        r"\s*\d+(?:\s*\([^)]*\)|\s*[-]\s*.+)?$",
        re.I,
    ),
    re.compile(r"^(?:sub)?category\s+for\s+.+$", re.I),
    re.compile(r"^(?:lab\s*test|parameter|test)\s*\(\s*units?\s*\)$", re.I),
    re.compile(r"^(?:system\s+organ\s+class\s*\(soc\)|preferred\s+term\s*\(pt\)|atc\s+level\s*\d+)$", re.I),
)
_DYNAMIC_GROUPING_VARS = frozenset({
    "PARAM", "PARAMCD", "AVISIT", "ATPT", "DVCAT", "DVSCAT", "ACAT1",
    "AEBODSYS", "AEDECOD", "AESOC", "AEPT", "AEHLT", "AEHLGT", "AELLT",
    "MHBODSYS", "MHDECOD", "CMDECOD", "ATC1", "ATC2", "ATC3", "ATC4",
    "LBCAT", "LBSCAT", "EGCAT", "VSCAT",
})


def _is_shell_placeholder_label(label: str) -> bool:
    if ("…" in label or re.search(r"\.{3,}", label)
            or re.search(r"\bx{2,}\b", label, re.I)
            or re.fullmatch(r"<[^>]+>|\[[^\]]+\]", label)):
        return True
    return any(pattern.fullmatch(label) for pattern in _SHELL_PLACEHOLDER_PATTERNS)


def _dynamic_annotation_labels(annotation: dict | None, required_set: set[str]) -> set[str]:
    """Shell example rows annotated as dynamic category expansion (e.g. PARAM, DVCAT, AVISIT)."""
    if not isinstance(annotation, dict):
        return set()
    dynamic = set()
    for row in annotation.get("row_definitions") or []:
        if not isinstance(row, dict):
            continue
        label = _normalize_row_label(row.get("row_label"))
        if not label or label in required_set:
            continue
        variables = {str(v).upper() for v in (row.get("variables") or [])}
        if row.get("row_kind") == "category" and (variables & _DYNAMIC_GROUPING_VARS):
            dynamic.add(label)
    return dynamic


def _conditional_shell_labels(shell: dict, annotation: dict | None, shell_labels: list[str], required_set: set[str]) -> set[str]:
    """Rows explicitly declared conditional in Shell programming_note or approved annotation."""
    texts = [str(shell.get("programming_note") or "")]
    if isinstance(annotation, dict):
        analysis = annotation.get("analysis") or {}
        texts.append(str(analysis.get("missing_rule") or ""))
        texts.append(str(analysis.get("methods") or ""))
    combined = _normalize_row_label(" \n ".join(t for t in texts if t.strip()))
    if not combined:
        return set()
    conditional = set()
    for label in set(shell_labels):
        if not label or label in required_set or len(label) < 3:
            continue
        escaped = re.escape(label)
        patterns = (
            rf"(?:if|when)\b[^.\n]{{0,140}}\b(?:add|show|display|include|present|remove|omit|suppress)\b[^.\n]{{0,60}}['\"‘’“”]?{escaped}['\"‘’“”]?",
            rf"['\"‘’“”]?{escaped}['\"‘’“”]?\s*(?:row|line)?[^.\n]{{0,80}}\b(?:only\s+(?:when|if|shown)|if\s+applicable|when\s+applicable|conditional)\b",
            rf"(?:remove|omit|suppress|hide|exclude)\b[^.\n]{{0,60}}['\"‘’“”]?{escaped}['\"‘’“”]?\b[^.\n]{{0,80}}\b(?:if|when)\b",
            rf"(?:仅在|若|当)[^。\n]{{0,60}}{escaped}[^。\n]{{0,40}}(?:显示|输出|展示|添加)",
            rf"{escaped}[^。\n]{{0,40}}(?:仅在|仅当)[^。\n]{{0,60}}(?:显示|输出|展示)",
        )
        if any(re.search(pat, combined, re.I) for pat in patterns):
            conditional.add(label)
    return conditional


def validate_shell_rows(data: dict, spec: ReportSpec, shell: dict, *, required_labels=(), annotation: dict | None = None) -> int:
    """Preserve literal row structure; dynamic SOC/PT/parameter/visit examples and conditional rows may expand or omit."""
    return validate_display_row_labels(
        data, [column.name for column in spec.columns], shell,
        required_labels=required_labels, annotation=annotation,
    )


def shell_expected_row_labels(
    shell: dict, *, required_labels=(), annotation: dict | None = None,
) -> tuple[list[str], bool, int, set[str], set[str]]:
    """Compute Shell fixed expected row labels and whether the first non-empty row is dynamic."""
    table = shell.get("table") or {}
    stub = int(table.get("row_label_columns") or 1) - 1
    required_norm = [_normalize_row_label(label) for label in required_labels]
    required_set = set(required_norm)
    raw_shell_labels = [
        _normalize_row_label(row.get("cells", [])[stub])
        for row in table.get("rows", [])
        if not row.get("is_header") and len(row.get("cells", [])) > stub
    ]
    dynamic_labels = _dynamic_annotation_labels(annotation, required_set)
    conditional_labels = _conditional_shell_labels(shell, annotation, raw_shell_labels, required_set)
    expected = []
    first_nonempty_dynamic = False
    seen_nonempty = False
    for label in raw_shell_labels:
        if not label:
            continue
        is_dynamic = _is_shell_placeholder_label(label) or label in dynamic_labels
        is_conditional = label in conditional_labels
        if not seen_nonempty:
            seen_nonempty = True
            first_nonempty_dynamic = is_dynamic or is_conditional
        if is_dynamic or is_conditional:
            continue
        expected.append(label)
    if not first_nonempty_dynamic and isinstance(annotation, dict):
        row_defs = annotation.get("row_definitions") or []
        if row_defs and isinstance(row_defs[0], dict):
            first_def_label = _normalize_row_label(row_defs[0].get("row_label"))
            if first_def_label and (_is_shell_placeholder_label(first_def_label) or first_def_label in dynamic_labels):
                first_nonempty_dynamic = True
    return expected, first_nonempty_dynamic, stub, dynamic_labels, conditional_labels


def shell_stub_rows(table):
    """Read physical columns without flattening group boundaries or indentation."""
    width = max(1, int(table.get("row_label_columns") or 1))
    return [tuple(label_text(c) for c in row["cells"][:width]) + ("",)*max(0, width-len(row["cells"]))
            for row in table.get("rows", ()) if not row.get("is_header")
            and any(label_text(c).strip() for c in row.get("cells", ()))]


def _stub_paths(rows):
    """Carry a group only until an ancestor changes. A blank row has no new occurrences."""
    active = []
    for row in rows:
        cells = tuple(_normalize_row_label(v) for v in row)
        if not active:
            active = [""]*len(cells)
        for col, value in enumerate(cells):
            if value:
                active[col:] = [value] + [""]*(len(cells)-col-1)
        yield cells, tuple(active)


def _multi_stub_entries(rows):
    """Return physical occurrences and composite aliases ending on a populated cell."""
    entries, composites = [], []
    stack: list[tuple[tuple[int, int], str]] = []
    for i, (raw, (cells, path)) in enumerate(zip(rows, _stub_paths(rows))):
        aliases = {}
        for col, label in enumerate(cells):
            if not label:
                continue
            expanded = raw[col].expandtabs(4)
            depth = (col, len(expanded) - len(expanded.lstrip()))
            entries.append((label, depth, i, col))
            while stack and stack[-1][0] >= depth:
                stack.pop()
            stack.append((depth, label))
            # Support both cross-column composites ("Parameter / Visit") and
            # within-column indentation composites ("Baseline / n", "Parameter / Baseline / n").
            if len(stack) > 1:
                stack_parts = [lbl for _, lbl in stack]
                for start in range(len(stack_parts) - 1):
                    aliases[" / ".join(stack_parts[start:])] = (col, depth)
            # Keep direct cross-column lineage ("Parameter / n") even when an
            # intermediate unindented heading sits in the same column.
            if col:
                parts = [v for v in path[:col + 1] if v]
                for start in range(len(parts) - 1):
                    aliases.setdefault(" / ".join(parts[start:]), (col, depth))
        composites.append(aliases)
    return entries, composites


def _validate_stub_layout(rows, shell, annotation, required_norm, has_values):
    """Match fixed cells on the same row and under the same parent, allowing dynamic rows."""
    from collections import Counter

    table = shell["table"]
    width = int(table["row_label_columns"])
    template = list(_stub_paths(shell_stub_rows(table)))
    literals = [{cells[c] for cells, _ in template if cells[c]} for c in range(width)]
    required = set(required_norm)
    dynamic = _dynamic_annotation_labels(annotation, required)
    conditional = _conditional_shell_labels(shell, annotation, set().union(*literals), required)

    def fixed(value):
        return value and value not in dynamic and value not in conditional and not _is_shell_placeholder_label(value)

    fixed_literals = [{v for v in literals[col] if fixed(v)} for col in range(width)]
    # Shift tables share categories across baseline/post-baseline columns (e.g. Low/Normal/High or Grade 0..5).
    shared_domain = {
        (c, r) for c in range(width) for r in range(c + 1, width)
        if literals[c] & literals[r]
    }
    # Left-side repetitions are scoped to the enclosing groups. A shift table may
    # legitimately show "Normal" in two different columns on the same data row.
    allowances = Counter(path[:c+1] for cells, path in template
                         for c in range(width-1) if cells[c])
    grouped = [any(not cells[c] for cells, _ in template) for c in range(width-1)]
    duplicate_pairs = {(c, k, cells[c]) for cells, _ in template for c in range(1, width)
                       for k in range(c) if cells[c] and cells[c] == cells[k]}
    previous = [""]*width
    repeats = [0]*width
    seen_in_group = [Counter() for _ in range(width - 1)]
    seen_right_headers = [set() for _ in range(width)]
    output = list(_stub_paths(rows))
    for i, (cells, path) in enumerate(output):
        for c, label in enumerate(cells):
            if not label:
                continue
            if c and label not in literals[c]:
                parts = label.split(" / ")
                if len(parts) > 1 and (parts[0] in path[:c] or label in required
                                       or any(parts[0] in literals[k] for k in range(c))):
                    raise ValueError(f"第 {i+1} 行将多列标签拼接填入单列（{label}），请按 Shell 分列。")
            for k in range(c):
                if (not has_values[i] and label == cells[k] and (c, k, label) not in duplicate_pairs
                        and label not in literals[c]):
                    raise ValueError(f"第 {i+1} 行将左列标题重复写入右侧行标签列（{label}）。")
            if c < width - 1:
                for r in range(c + 1, width):
                    if (c, r) in shared_domain or label in literals[c]:
                        continue
                    if label in seen_right_headers[r]:
                        raise ValueError(
                            f"第 {i+1} 行将第 {r+1} 列标题重复写入第 {c+1} 列（{label}），请按 Shell 分列不要跨列复制。"
                        )
                    if label in fixed_literals[r]:
                        raise ValueError(
                            f"第 {i+1} 行将属于第 {r+1} 列的行标签写入了第 {c+1} 列（{label}），请按 Shell 分列。"
                        )
                changed = label != previous[c]
                if grouped[c]:
                    repeats[c] = repeats[c] + 1 if not changed else 1
                    limit = max(1, allowances[path[:c+1]])
                    if repeats[c] > limit:
                        raise ValueError(f"前导分组列 {c+1} 在第 {i+1} 行重复出现（{label}），同组续行请留空。")
                    is_section_only = not has_values[i] and all(not cells[k] for k in range(c + 1, width))
                    if is_section_only:
                        if changed:
                            seen_in_group[c].clear()
                    else:
                        seen_in_group[c][label] += 1
                        if seen_in_group[c][label] > limit:
                            raise ValueError(f"前导分组列 {c+1} 在第 {i+1} 行重复出现（{label}），同组续行请留空。")
                if changed:
                    for sub in range(c + 1, width - 1):
                        seen_in_group[sub].clear()
            previous[c:] = [label] + [""]*(width-c-1)
        if not has_values[i]:
            for r in range(1, width):
                if cells[r]:
                    seen_right_headers[r].add(cells[r])

    # A dynamic example may be replaced, but an entire grouping column
    # common to all Shell rows cannot disappear from the display.
    for col in range(width):
        if (template and all(path[col] and path[col] not in conditional for _, path in template)
                and not any(cells[col] for cells, _ in output)):
            raise ValueError(f"XPT 缺少 Shell 要求的第 {col+1} 列行标签。")

    cursor = 0
    checked = 0
    for cells, path in template:
        anchors = [c for c, v in enumerate(cells) if fixed(v)]
        if not anchors:
            continue
        parents = [c for c in range(anchors[-1]) if not cells[c] and fixed(path[c])]
        groups = [c for c in range(anchors[-1]) if path[c] and path[c] not in conditional]
        start = cursor
        while cursor < len(output):
            actual, lineage = output[cursor]
            cursor += 1
            if (all(actual[c] == cells[c] for c in anchors)
                    and all(lineage[c] == path[c] for c in parents)
                    and all(lineage[c] for c in groups)):
                checked += 1
                break
        else:
            name = " / ".join(filter(None, path))
            hits = [i for i, (actual, _) in enumerate(output) if all(actual[c] == cells[c] for c in anchors)]
            reason = "未找到对应标签"
            if hits:
                later = next((i for i in hits if i >= start), None)
                reason = (f"仅在前面第 {hits[-1]+1} 行匹配，检查顺序或重复分组" if later is None
                          else f"第 {later+1} 行标签匹配但上级分组不符，检查前导列及续行留空")
            expected = "，".join(f"第 {c+1} 列={cells[c]}" for c in anchors)
            raise ValueError(f"XPT 缺少 Shell 要求的行标签、行序或分组归属错误：{name}。"
                             f"从第 {start+1} 行起要求 {expected}；{reason}。")
    return checked


def required_row_label_order_errors(
    shell: dict, required_labels: list[str], *, annotation: dict | None = None,
) -> list[str]:
    """Detect ordering deadlocks between display.required_row_labels and Shell fixed row order."""
    if not required_labels or not isinstance(shell, dict):
        return []
    table = shell.get("table") or {}
    stub_count = max(1, int(table.get("row_label_columns") or 1))
    if stub_count > 1:
        entries, row_composites = _multi_stub_entries(shell_stub_rows(table))
        req_norm = [_normalize_row_label(label) for label in required_labels]
        # Only check fixed labels present in the Shell body rows (avoid false deadlocks on dynamic labels)
        present_labels = {norm for norm, _, _, _ in entries} | {comp for comps in row_composites for comp in comps}
        fixed_pairs = [(orig, norm) for orig, norm in zip(required_labels, req_norm) if norm in present_labels]
        if len(fixed_pairs) < 2:
            return []
        try:
            _validate_required_row_labels(
                [], [], [o for o, _ in fixed_pairs], [n for _, n in fixed_pairs],
                multi_stub=(entries, row_composites),
            )
        except ValueError as exc:
            return [f"display.required_row_labels 顺序与 Shell 固定行序冲突：{exc}"]
        return []
    expected, first_nonempty_dynamic, stub, _, _ = shell_expected_row_labels(
        shell, required_labels=required_labels, annotation=annotation,
    )
    if not expected:
        return []
    req_norm = [_normalize_row_label(label) for label in required_labels]
    errors: list[str] = []
    if stub == 0 and not first_nonempty_dynamic:
        first_fixed = expected[0]
        if expected.count(first_fixed) == 1 and first_fixed in req_norm:
            first_pos = req_norm.index(first_fixed)
            if first_pos > 0:
                before = "、".join(repr(lbl) for lbl in required_labels[:min(first_pos, 3)])
                errors.append(
                    f"display.required_row_labels 顺序与 Shell 首行规则冲突：Shell 要求首个非空行为 {required_labels[first_pos]!r}，"
                    f"但 required_row_labels 将 {before} 排在它之前，会导致编程验收死锁；请按 Shell 实际展示顺序调整 required_row_labels。"
                )
                return errors
    if set(req_norm) <= set(expected):
        raw = [str(row["cells"][stub]) for row in shell["table"]["rows"]
               if not row.get("is_header") and len(row.get("cells", [])) > stub
               and _normalize_row_label(row["cells"][stub]) in expected]
        if any(text != text.lstrip() for text in raw):
            try:
                _validate_required_row_labels(raw, [_normalize_row_label(x) for x in raw],
                                              required_labels, req_norm)
            except ValueError as exc:
                return [f"display.required_row_labels 顺序与 Shell 固定行序冲突：{exc}"]
            return []
    unique_positions = {lbl: idx for idx, lbl in enumerate(expected) if expected.count(lbl) == 1}
    prev_pos = -1
    prev_orig = ""
    for orig, norm in zip(required_labels, req_norm):
        pos = unique_positions.get(norm)
        if pos is None:
            continue
        if pos < prev_pos:
            errors.append(
                f"display.required_row_labels 顺序与 Shell 固定行序冲突：{prev_orig!r} 在 Shell 中位于 {orig!r} 之后，"
                "但在 required_row_labels 中排在了它前面，会导致编程验收死锁；请按 Shell 实际行序排列。"
            )
            break
        prev_pos = pos
        prev_orig = orig
    return errors


def _validate_required_row_labels(
    raw_actual: list[str],
    actual: list[str],
    required_labels,
    required_norm: list[str],
    *,
    multi_stub=None,
) -> None:
    """Validate approved required_row_labels in sequence, with hierarchical level-grouped support.

    A matching global subsequence must not mask inversions in an earlier block. When an annotator
    declares a deduplicated hierarchical list grouped by strictly increasing indentation depth
    (e.g. [Param1..ParamN, Visit1..VisitM, n, Mean (SD), ..., Change from Baseline, Change from Predose]),
    verify every label exists, top-level order holds globally, and every deeper level repeats
    across parent blocks without any within-block order inversion.
    """
    from collections import Counter

    if not required_labels:
        return

    if multi_stub is not None:
        entries, row_composites = multi_stub
        # Use the same hierarchy and ordering checks as for single-column rows.
        # Keep the physical positions so a leaf and its alias cannot be counted twice.
        aliases = set(required_norm)
        stream = [(r, c, n, d) for n, d, r, c in entries]
        stream.extend((r, c, n, d) for r, comps in enumerate(row_composites)
                      for n, (c, d) in comps.items() if n in aliases)
        stream.sort(key=lambda item: item[:2])
        actual = [item[2] for item in stream]
        row_depths = [item[3] for item in stream]
    else:
        row_depths = [len(t.expandtabs(4)) - len(t.expandtabs(4).lstrip()) for t in raw_actual]

    actual_counts = Counter(actual)
    req_counts = Counter(required_norm)
    for orig_label, norm_label in zip(required_labels, required_norm):
        if actual_counts[norm_label] < req_counts[norm_label]:
            raise ValueError(f"展示 XPT 缺少获批行标签：{orig_label}")

    position = 0
    seq_failed_label = None
    seq_prev_label = None
    for idx_req, (orig_label, norm_label) in enumerate(zip(required_labels, required_norm)):
        try:
            position = actual.index(norm_label, position) + 1
            if multi_stub is not None:
                while position < len(stream) and stream[position][:2] == stream[position-1][:2]:
                    position += 1
        except ValueError:
            seq_failed_label = orig_label
            seq_prev_label = required_labels[idx_req - 1] if idx_req > 0 else None
            break
    label_depth = {}
    for norm, depth in zip(actual, row_depths):
        if norm and (norm not in label_depth or depth < label_depth[norm]):
            label_depth[norm] = depth

    groups = []
    for orig_label, norm_label in zip(required_labels, required_norm):
        depth = label_depth.get(norm_label)
        if depth is None:
            raise ValueError(f"展示 XPT 缺少获批行标签：{orig_label}")
        if groups and groups[-1][0] == depth:
            groups[-1][1].append((orig_label, norm_label))
        else:
            groups.append((depth, [(orig_label, norm_label)]))

    if len(groups) < 2 or not all(a < b for (a, _), (b, _) in zip(groups, groups[1:])):
        if seq_failed_label is None:
            return
        if seq_prev_label:
            raise ValueError(
                f"展示 XPT 缺少获批行标签，或行序有误：{seq_failed_label}"
                f"（数据中 '{seq_failed_label}' 出现在 '{seq_prev_label}' 之前，但获批 required_row_labels 将 '{seq_prev_label}' 排在前面；"
                "请检查数据分组顺序/子层级缩进，若系标注 required_row_labels 顺序误排请修订标注并重新送审）"
            )
        raise ValueError(f"展示 XPT 缺少获批行标签，或行序有误：{seq_failed_label}")

    # Group 0 (top-most listed level): strict ordered subsequence at its depth.
    top_depth, top_items = groups[0]
    top_seq = [a for a, rd in zip(actual, row_depths) if a and rd == top_depth]
    pos = 0
    for idx_top, (orig_label, norm_label) in enumerate(top_items):
        try:
            pos = top_seq.index(norm_label, pos) + 1
        except ValueError as exc:
            prev_orig = top_items[idx_top - 1][0] if idx_top > 0 else None
            if prev_orig and norm_label in top_seq:
                raise ValueError(
                    f"展示 XPT 缺少获批行标签，或行序有误：{orig_label}"
                    f"（同层级深度 {top_depth} 中 '{orig_label}' 实际出现在 '{prev_orig}' 之前，但获批 required_row_labels 将 '{prev_orig}' 排在了前面；"
                    "请检查子层级缩进或修订标注中 required_row_labels 的分组顺序）"
                ) from exc
            raise ValueError(f"展示 XPT 缺少获批行标签，或行序有误：{orig_label}") from exc

    # Deeper groups: must repeat across >= 2 parent blocks and preserve order inside every block.
    for depth, items in groups[1:]:
        blocks: list[list[str]] = []
        current: list[str] = []
        for a, rd in zip(actual, row_depths):
            if not a:
                continue
            if rd < depth:
                if current:
                    blocks.append(current)
                    current = []
            elif rd == depth:
                current.append(a)
        if current:
            blocks.append(current)

        group_norms = [norm for _, norm in items]
        group_set = set(group_norms)
        matching_blocks = [blk for blk in blocks if any(lbl in group_set for lbl in blk)]
        if len(matching_blocks) < 2 and seq_failed_label is not None:
            raise ValueError(f"展示 XPT 缺少获批行标签，或行序有误：{seq_failed_label}")
        seen_at_depth = {lbl for blk in matching_blocks for lbl in blk}
        for orig_label, norm_label in items:
            if norm_label not in seen_at_depth:
                raise ValueError(f"展示 XPT 缺少获批行标签，或行序有误：{orig_label}")
        if len(group_set) == len(group_norms):
            for blk in matching_blocks:
                first_pos: dict[str, int] = {}
                for idx, lbl in enumerate(blk):
                    if lbl in group_set:
                        first_pos.setdefault(lbl, idx)
                present_in_group = [norm for norm in group_norms if norm in first_pos]
                for left, right in zip(present_in_group, present_in_group[1:]):
                    if first_pos[left] > first_pos[right]:
                        bad_orig = next(o for o, n in items if n == right)
                        raise ValueError(f"展示 XPT 缺少获批行标签，或行序有误：{bad_orig}")
        else:
            # Duplicate labels in required group: require ordered subsequence in at least one block.
            def _is_subseq(blk: list[str]) -> bool:
                p = 0
                for norm in group_norms:
                    try:
                        p = blk.index(norm, p) + 1
                    except ValueError:
                        return False
                return True
            if not any(_is_subseq(blk) for blk in matching_blocks):
                raise ValueError(f"展示 XPT 缺少获批行标签，或行序有误：{seq_failed_label or items[0][0]}")


def validate_row_blocks(raw, blocks, *, multi_stub=None):
    """Check mandatory immediate children separately for each named parent."""
    if not blocks:
        return
    if multi_stub is not None:
        entries, composites = multi_stub
        labels = [{label} | {alias for alias, (end, _) in composites[row].items() if end == col}
                  for label, _, row, col in entries]
        depths = [depth for _, depth, _, _ in entries]
    else:
        labels = [{_normalize_row_label(v)} if v.strip() else set() for v in raw]
        depths = [len(v.expandtabs(4)) - len(v.expandtabs(4).lstrip()) for v in raw]
    for parent, children in blocks.items():
        indices = [i for i, aliases in enumerate(labels) if _normalize_row_label(parent) in aliases]
        if not indices:
            raise ValueError(f"缺少获批父行 {parent}。")
        for i in indices:
            child_rows = []
            for j in range(i+1, len(labels)):
                if not labels[j]:
                    continue
                if depths[j] <= depths[i]:
                    break
                child_rows.append(j)
            level = min((depths[j] for j in child_rows), default=None)
            remaining = iter(labels[j] for j in child_rows if depths[j] == level)
            for child in children:
                required = _normalize_row_label(child)
                if not any(required in aliases for aliases in remaining):
                    raise ValueError(f"{parent} 下缺少获批子行或行序有误：{child}")


def validate_display_row_labels(data, names, shell, *, required_labels=(), annotation: dict | None = None):
    from .pdf_checks import is_no_data_display

    if is_no_data_display(data, names):
        if ((annotation or {}).get("display") or {}).get("allow_all_zero"):
            return 0
        raise ValueError("No Data 展示须经获批 display.allow_all_zero 允许。")
    table = shell.get("table") or {}
    stub_count = max(1, int(table.get("row_label_columns") or 1))
    stub = stub_count - 1
    if stub >= len(names):
        raise ValueError("Shell 行标题列数超过报告列数")
    if _is_listing_shell(shell):
        # Example participants and treatment combinations are not mandatory summary strata.
        # Keep explicitly approved rows and blocks, even on a multi-stub listing.
        raw = [label_text(v) for v in data[names[stub]]]
        normalized = list(map(_normalize_row_label, raw))
        paths = None
        if stub_count > 1:
            rows = [tuple(map(label_text, row)) for row in zip(*(data[c] for c in names[:stub_count]))]
            paths = _multi_stub_entries(rows)
        _validate_required_row_labels(raw, normalized, required_labels,
                                      list(map(_normalize_row_label, required_labels)), multi_stub=paths)
        validate_row_blocks(raw, ((annotation or {}).get("display") or {}).get("required_row_blocks"),
                            multi_stub=paths)
        return len(required_labels)
    leaked = {}
    for name in names[:stub + 1]:
        for value in data[name]:
            label = _normalize_row_label(value)
            if _is_shell_placeholder_label(label):
                leaked.setdefault(label, str(value).strip())
    if leaked:
        raise ValueError("展示 XPT 含 Shell 占位或示例行标签：" + "、".join(list(leaked.values())[:5])
                         + "。请使用实际数据分类或 programming_note 指定的访视。")
    shell_stub_literals = {
        _normalize_row_label(cell)
        for row in (table.get("rows") or [])
        if not row.get("is_header")
        for cell in (row.get("cells") or [])[:stub_count]
    }
    if "." not in shell_stub_literals:
        for col_idx, name in enumerate(names[:stub_count]):
            dot_rows = [i + 1 for i, value in enumerate(data[name]) if label_text(value).strip() == "."]
            if dot_rows:
                sample_rows = ", ".join(str(r) for r in dot_rows[:5])
                raise ValueError(
                    f"展示 XPT 第 {col_idx + 1} 列行标签（{name}）在第 {sample_rows} 行包含 SAS 缺失符 '.'；"
                    "空行或同组续行的字符行标签请赋值空字符串 ''，不要写入数值缺失值 '.'（常见于未声明字符 LENGTH 或误将字符列置为 .）。"
                )
    required_norm = [_normalize_row_label(label) for label in required_labels]
    expected, first_nonempty_dynamic, _, dynamic_labels, conditional_labels = shell_expected_row_labels(
        shell, required_labels=required_labels, annotation=annotation,
    )
    raw_actual = [str(value if value is not None else "") for value in data[names[stub]]]
    actual = [_normalize_row_label(value) for value in raw_actual]
    for i in range(1, len(actual)):
        if actual[i] in {"n", "mean (sd)", "median", "min, max"} and actual[i] == actual[i-1] and all(not label_text(data[c][i]).strip() for c in names[stub+1:]):
            raise ValueError(f"报告存在重复的空统计行：{actual[i]}；空白分隔行必须清空统计标签")

    if stub_count > 1:
        rows = [tuple(map(label_text, row)) for row in zip(*(data[name] for name in names[:stub_count]))]
        has_values = [any(label_text(data[n][i]).strip() for n in names[stub_count:]) for i in range(len(rows))]
        checked_rows = _validate_stub_layout(rows, shell, annotation, required_norm, has_values)
        multi_stub = _multi_stub_entries(rows)
        _validate_required_row_labels(
            raw_actual, actual, required_labels, required_norm,
            multi_stub=multi_stub,
        )
        validate_row_blocks(
            raw_actual, ((annotation or {}).get("display") or {}).get("required_row_blocks"),
            multi_stub=multi_stub,
        )
    else:
        position = 0
        for index, label in enumerate(expected):
            start = position
            while position < len(actual) and actual[position] != label:
                position += 1
            if position == len(actual):
                from ..diagnostics import ValidationIssue
                hits = [i+1 for i, v in enumerate(actual) if v == label]
                reason = ("仅在前面第 " + str(hits[-1]) + " 行出现，检查前一分组是否漏了同名子行，导致匹配跨组。"
                          if hits else "整列未找到此标签，请检查分组标题、筛选和标签拼写。")
                previous = f"上一个要求的标签 {expected[index-1]} 匹配到第 {start} 行。" if index else ""
                nearby = [actual[k] for k in range(start, min(len(actual), start + 6)) if actual[k]]
                nearby_msg = f"该位置附近实际标签：{nearby}。" if nearby else ""
                raise ValidationIssue("ROW_ORDER" if hits else "ROW_MISSING",
                                      f"XPT 缺少 Shell 要求的行或行序错误：{label}。{previous}"
                                      f"从第 {start+1} 行起查找，{reason}{nearby_msg}",
                                      column=names[stub], search_from=start+1, earlier_rows=hits[-5:],
                                      nearby_labels=nearby)
            position += 1
        if stub == 0 and expected and not first_nonempty_dynamic and next((label for label in actual if label), None) != expected[0]:
            raise ValueError(f"报告首个非空行必须为 Shell 要求的 {expected[0]}，不能把明细排在汇总行前")
        _validate_required_row_labels(raw_actual, actual, required_labels, required_norm)
        validate_row_blocks(raw_actual, ((annotation or {}).get("display") or {}).get("required_row_blocks"))

        checked_rows = len(expected)

    for col in range(stub_count):
        _validate_stub_indent(table, col, stub, data[names[col]], dynamic_labels, conditional_labels)
    return checked_rows + len(required_labels)


def _validate_stub_indent(table, col, last, output, dynamic_labels, conditional_labels):
    """The parser's indent_level describes the final stub only."""
    top_level_labels: set[str] = set()
    indented_labels: list[str] = []
    for row in table.get("rows", []):
        if row.get("is_header"):
            continue
        cells = row.get("cells") or []
        raw_stub = label_text(cells[col]) if col < len(cells) else ""
        norm_stub = _normalize_row_label(raw_stub)
        if not norm_stub or _is_shell_placeholder_label(norm_stub) or norm_stub in dynamic_labels or norm_stub in conditional_labels:
            continue
        explicit_ind = row.get("indent_level") if col == last else None
        is_indented = (
            (isinstance(explicit_ind, int) and explicit_ind > 0)
            or (explicit_ind is None and raw_stub.startswith((" ", "\t")))
        )
        if is_indented:
            if norm_stub not in indented_labels:
                indented_labels.append(norm_stub)
        else:
            top_level_labels.add(norm_stub)
    purely_indented = [lbl for lbl in indented_labels if lbl not in top_level_labels]
    if top_level_labels and len(purely_indented) >= 2:
        purely_set = set(purely_indented)
        actual = [_normalize_row_label(x) for x in output]
        matched_raw = [
            str(raw_val)
            for raw_val, norm_val in zip(output, actual)
            if norm_val in purely_set
        ]
        if len(matched_raw) >= 2 and not any(v.startswith((" ", "\t")) for v in matched_raw):
            samples = [v.strip() for v in matched_raw[:5]]
            raise ValueError(
                f"展示 XPT 左侧行标签丢失了 Shell 要求的缩进层级（如 {samples} 等子行均未缩进）；"
                "请在展示数据框的行标签列保留对应前导空格（如一级缩进 '  ' 或 '    '）。"
            )


def validate_summary_blocks(data: dict, spec: ReportSpec, shell: dict, *, group_limits=None, allow_all_zero=False,
                            paired_source=None, paired_coverage=None) -> int:
    return validate_summary_blocks_by_columns(
        data, [column.name for column in spec.columns], shell, group_limits=group_limits,
        allow_all_zero=allow_all_zero, paired_source=paired_source, paired_coverage=paired_coverage,
    )


_STAT_BLOCK_FOLLOWERS = {
    "mean (sd)", "mean(sd)", "mean", "sd", "median", "median (q1, q3)", "median (min, max)", "median (iqr)",
    "minimum", "maximum", "minimum, maximum", "minimum - maximum", "standard deviation", "q1", "q3",
    "q1, q3", "q1 - q3", "p25, p75", "p25 - p75", "p25", "p75", "25th, 75th percentile",
    "min, max", "min - max", "min", "max",
}
_VISIT_OR_VARIANT_HEADING = re.compile(
    r"^(?:baseline|screening|predose|post[- ]?dose|(?:day|week|month|visit|cycle|timepoint|hour)\s*\d|"
    r"early\s+term|follow[- ]?up|end\s+of\s+(?:study|treatment)|"
    r"worst[- ]case|change\s+from|observed(?:\s+case)?\b|locf\b)",
    re.I,
)


_ALL_MISSING_STAT = re.compile(
    r"^(?:NE|NA|N/A|\.|--|-)(?:\s*(?:,|/|-|\bto\b)\s*(?:NE|NA|N/A|\.|--|-))*"
    r"(?:\s*[\(\[]\s*(?:NE|NA|N/A|\.|--|-)(?:\s*(?:,|/|-|\bto\b)\s*(?:NE|NA|N/A|\.|--|-))*\s*[\)\]])?$",
    re.I,
)


def _is_missing_stat_value(value: str) -> bool:
    return not value or bool(_ALL_MISSING_STAT.fullmatch(value))


def validate_summary_blocks_by_columns(
    data: dict, col_names: list[str], shell: dict, *, group_limits=None, allow_all_zero=False,
    paired_source=None, paired_coverage=None,
) -> int:
    """Validate n vs continuous summary statistics across flexible clinical stat blocks (R & SAS)."""
    stub_count = int((shell.get("table") or {}).get("row_label_columns") or 1)
    if stub_count <= 0 or stub_count >= len(col_names):
        return 0
    stub_names, value_names = col_names[:stub_count], col_names[stub_count:]
    labels = [_normalize_row_label(value) for value in data[stub_names[-1]]]
    missing = {"", ".", "NE", "NA", "N/A", "--", "-"}
    parameter = None
    sub_heading = ""
    parameter_counts: dict[str, list[int]] = {}
    baseline_counts: list[int] = []
    all_counts: list[int] = []
    checked = 0
    for i, label in enumerate(labels):
        if not allow_all_zero:
            for heading, sub_heading in summary_headings(data, col_names, stub_count, i):
                if not heading[0].isspace() and not _VISIT_OR_VARIANT_HEADING.match(heading):
                    parameter = heading
        if label != "n":
            continue
        followers: list[tuple[int, str]] = []
        j = i + 1
        while j < len(labels) and labels[j] in _STAT_BLOCK_FOLLOWERS:
            if any(_normalize_row_label(data[c][j]) for c in stub_names[:-1]):
                break
            followers.append((j, labels[j]))
            j += 1
        if not followers:
            continue
        is_baseline_block = is_baseline_heading(sub_heading)
        for col_name in value_names:
            raw_count = data[col_name][i]
            if isinstance(raw_count, float) and raw_count.is_integer():
                count_str = str(int(raw_count))
            else:
                count_str = str(raw_count if raw_count is not None else "").strip()
            count_str = normalize_count(count_str)
            if count_str.upper() in missing:
                continue
            if not re.fullmatch(r"\d+", count_str):
                raise ValueError(f"{col_name} 第{i+1}行 n 必须为非负整数。")
            count = int(count_str)
            all_counts.append(count)
            if is_baseline_block:
                baseline_counts.append(count)
            if parameter is not None:
                parameter_counts.setdefault(parameter, []).append(count)
            limit = (group_limits or {}).get(col_name)
            if limit is not None and count > limit:
                raise ValueError(f"{col_name} 第{i+1}行受试者 n={count} 超过该列组人数 N={limit}；核对统计块的筛选和去重。")
            checked += 1
            precision = set()
            for row_idx, stat_label in followers:
                raw_value = data[col_name][row_idx]
                val = str(raw_value if raw_value is not None else "").strip()
                val_is_missing = _is_missing_stat_value(val)
                if count == 0 and not val_is_missing:
                    raise ValueError(f"{col_name} 第{i+1}行 n=0，却报告了可计算统计值（{stat_label}={val}）；无记录的统计应为NE或空白")
                if count == 1 and stat_label in {"sd", "standard deviation"}:
                    if not val_is_missing:
                        raise ValueError(f"{col_name} 第{i+1}行 n=1，样本SD应为NE。")
                    continue
                if count > 0 and val_is_missing:
                    raise ValueError(f"{col_name} 第{i+1}行 n={count}，但 {stat_label} 缺失；不能省略已可计算的统计")
                if stat_label in {"mean (sd)", "mean(sd)"} and "(" in val:
                    sd_missing = bool(re.search(r"\((?:NE|NA|\.|--|-)\)$", val, re.I))
                    if count == 1 and not sd_missing:
                        raise ValueError(f"{col_name} 第{i+1}行 n=1 与样本SD的可估计状态不符；n=1必须用mean (NE)或mean (.)")
                    if count > 1 and sd_missing:
                        raise ValueError(f"{col_name} 第{i+1}行 n={count} 与样本SD的可估计状态不符；n>1应计算SD")
                if count > 0:
                    issue = validate_cell_by_rounding_rule(val, [stat_label], "", [])
                    if issue:
                        raise ValueError(f"{col_name} {stat_label}={val}: {issue}")
                    if stat_label == "median (min, max)":
                        dps = decimal_places(val)
                        if dps:
                            precision.add(dps[0] - 1)
                            precision.update(dps[1:])
                    else:
                        offset = 0 if stat_label.startswith(("min", "max")) else 1
                        precision.update(digits - offset for digits in decimal_places(val))
            if count:
                from .statistical_checks import check_summary_order
                check_summary_order(data, col_name, followers, i + 1)
            if len(precision) > 1:
                from ..diagnostics import ValidationIssue
                raise ValidationIssue("SUMMARY_PRECISION", f"{col_name} 第{i+1}行统计块精度不一致 "
                                      f"(inconsistent continuous precision)，反推 d 为 {sorted(precision)}。"
                                      "按参数统一 d，Min/Max 用 d，Mean、SD、Median 及四分位数用 d+1。",
                                      row=i+1, column=col_name, inferred_digits=sorted(precision))
    check_paired_counts(data, col_names, stub_count, source=paired_source, coverage=paired_coverage)
    if not allow_all_zero and baseline_counts and any(all_counts) and not any(baseline_counts):
        raise ValueError(
            "表内所有 Baseline 连续统计块的受试者数 n 均为 0，但其他分块存在非零数据；"
            "疑似 BASETYPE/ABLFL 字符缺失值筛选误用了 is.na() 而未兼容 SAS 空字符串 \"\"。"
        )
    if len(parameter_counts) >= 2 and any(any(counts) for counts in parameter_counts.values()):
        empty = [heading for heading, counts in parameter_counts.items() if not any(counts)]
        if empty:
            raise ValueError("以下连续统计参数的所有可用列和访视 n 均为 0：" + "、".join(empty[:5])
                             + "。其他参数有数据，请核对 PARAMCD 和分析筛选条件。")
    return checked


def validate_programming_note_parameters(
    data: dict, names: list[str], shell: dict | None, schemas: dict | None, *, allow_all_zero: bool = False,
) -> int:
    """Ensure tables whose programming_note enumerates >=2 known PARAMCDs do not omit parameters."""
    if allow_all_zero or not isinstance(shell, dict) or not isinstance(schemas, dict):
        return 0
    from ..specs import extract_programming_note_parameters, match_programming_note_parameter

    pn_params = extract_programming_note_parameters(shell.get("programming_note"), schemas)
    if len(pn_params) < 2 or _is_listing_shell(shell):
        return 0
    table = shell.get("table") or {}
    stub_count = max(1, int(table.get("row_label_columns") or 1))
    stub_cols = names[:min(stub_count, len(names))]
    if not stub_cols:
        return 0
    stub_blob = " ".join(label_text(val) for col in stub_cols for val in data.get(col, ()))
    matched = [code for code, lbl in pn_params if match_programming_note_parameter(code, lbl, stub_blob)]
    shell_stub_blob = " ".join(
        label_text(cell)
        for row in (table.get("rows") or [])
        if not row.get("is_header")
        for cell in (row.get("cells") or [])[:stub_count]
    )
    looks_param_table = (
        stub_count >= 2
        or bool(matched)
        or bool(re.search(r"\b(?:parameter|lab\s*test)\s*\d|\bxxxx\s*\(xx\)", shell_stub_blob, re.I))
    )
    if not looks_param_table:
        return 0
    missing = [code for code, _ in pn_params if code not in matched]
    if missing:
        sample = "、".join(missing[:8]) + (" 等" if len(missing) > 8 else "")
        raise ValueError(
            f"Shell programming_note 明确列出的 {len(pn_params)} 个参数未全部出现在展示 XPT 中"
            f"（缺失 {len(missing)}/{len(pn_params)} 项：{sample}）；请完整输出全部指定参数，不要只输出 Shell 示例行。"
        )
    data_cols = names[stub_count:]
    n_rows = len(data.get(names[0], ()))
    if data_cols and n_rows > 0:
        active_params: set[str] = set()
        params_with_data: set[str] = set()
        for i in range(n_rows):
            row_stub = " ".join(label_text(data[col][i]) for col in stub_cols)
            row_has_data = any(label_text(data[col][i]).strip() for col in data_cols)
            row_hits = {code for code, lbl in pn_params if match_programming_note_parameter(code, lbl, row_stub)}
            if row_hits:
                active_params = set(row_hits)
                if row_has_data:
                    params_with_data.update(row_hits)
            elif row_has_data and active_params:
                params_with_data.update(active_params)
        if params_with_data:
            empty_params = [code for code in matched if code not in params_with_data]
            if empty_params:
                sample = "、".join(empty_params[:8]) + (" 等" if len(empty_params) > 8 else "")
                raise ValueError(
                    f"Shell programming_note 明确列出的参数在展示 XPT 中仅出现空标题行、缺少任何统计数据行"
                    f"（空参数 {len(empty_params)}/{len(pn_params)}：{sample}）；请为每个参数完整计算并输出真实统计块，严禁只追加占位标题行。"
                )
    if not _is_listing_shell(shell):
        from .display_diagnostics import check_parameter_digits
        check_parameter_digits(data, names, stub_count, shell["programming_note"], pn_params, _STAT_BLOCK_FOLLOWERS)
    return len(pn_params)


def _is_listing_shell(shell: dict | None) -> bool:
    return output_kind(shell) == "Listing"


def validate_nonblank_data_columns(
    data: dict, names: list[str], shell: dict | None, *, allow_all_zero: bool = False,
) -> int:
    """Reject tables/listings whose non-stub data columns are 100% blank (ghost/header-only output)."""
    if allow_all_zero or not names:
        return 0
    table = (shell or {}).get("table") or {}
    stub_count = max(1, int(table.get("row_label_columns") or 1))
    if stub_count >= len(names):
        return 0
    data_cols = names[stub_count:]
    n_rows = len(data.get(names[0], ()))
    if n_rows == 0:
        return 0
    nonblank = sum(
        1
        for col in data_cols
        for val in data.get(col, ())
        if label_text(val).strip()
    )
    if nonblank == 0:
        raise ValueError(
            f"展示 XPT 全部数据列（第 {stub_count + 1}–{len(names)} 列：{', '.join(data_cols[:6])}）均为空白，"
            "疑似仅输出了行标签/标题占位行或过滤条件清空了全部数据；请核对数据集连接、筛选条件与输出列映射。"
        )
    return nonblank


def validate_no_duplicated_rows(
    data: dict, names: list[str], shell: dict | None, *, allow_all_zero: bool = False,
) -> int:
    """Catch accidental whole-table row duplication in summary tables (e.g. OpenSAS if _N_=1 without stop;)."""
    if allow_all_zero or not names or _is_listing_shell(shell):
        return 0
    table = (shell or {}).get("table") or {}
    stub_count = max(1, int(table.get("row_label_columns") or 1))
    if stub_count >= len(names):
        return 0
    n_rows = len(data.get(names[0], ()))
    if n_rows < 2:
        return 0
    rows = [tuple(label_text(data[col][i]).strip() for col in names) for i in range(n_rows)]
    nonempty = sum(1 for row in rows if any(row))
    adj_dups: list[tuple[int, tuple[str, ...]]] = []
    for i in range(1, n_rows):
        row = rows[i]
        if row == rows[i - 1] and any(row[:stub_count]) and any(row[stub_count:]):
            adj_dups.append((i + 1, row))
    if len(adj_dups) >= 2 or (len(adj_dups) == 1 and nonempty <= 4 and len(adj_dups) * 2 >= nonempty):
        sample_row_num, sample_row = adj_dups[0]
        sample_lbl = " / ".join(c for c in sample_row[:stub_count] if c)
        raise ValueError(
            f"汇总表展示 XPT 存在 {len(adj_dups)} 处相邻完全重复的非空数据行（如第 {sample_row_num} 行 {sample_lbl!r}）；"
            "常见于 SAS DATA 步使用 'if _N_=1 then set ...;' 末尾缺少 'stop;' 导致整表行翻倍，或 MERGE/JOIN 扇出重复，请排查并去重。"
        )
    return n_rows


def validate_programming_note_change_blocks(
    data: dict, names: list[str], shell: dict | None, *, allow_all_zero: bool = False,
) -> int:
    """Ensure longitudinal tables whose Shell includes Change/Percent Change blocks output them across post-baseline visits."""
    if allow_all_zero or not isinstance(shell, dict) or not names or _is_listing_shell(shell):
        return 0
    from ..specs import extract_programming_note_visits, normalize_visit_text

    pn_visits = extract_programming_note_visits(shell.get("programming_note"))
    post_visits = [
        v for v in pn_visits
        if not re.match(r"^(?:baseline|screening|worst)\b", v, re.I)
    ]
    if len(post_visits) < 3:
        return 0
    table = shell.get("table") or {}
    stub_count = max(1, int(table.get("row_label_columns") or 1))
    stub_cols = names[:min(stub_count, len(names))]
    shell_stubs = [
        " ".join(label_text(c) for c in (r.get("cells") or [])[:stub_count]).strip()
        for r in (table.get("rows") or [])
        if not r.get("is_header")
    ]
    pct_chg_re = re.compile(r"percent(?:\s*\(\s*%\s*\))?\s+change\s+from\s+baseline|%\s*change\s+from\s+baseline", re.I)
    abs_chg_re = re.compile(r"change\s+from\s+baseline", re.I)
    shell_has_pct = any(pct_chg_re.search(s) for s in shell_stubs)
    shell_has_abs = any(abs_chg_re.search(s) and not re.search(r"percent|%", s, re.I) for s in shell_stubs)
    if not (shell_has_abs or shell_has_pct):
        return 0

    n_rows = len(data.get(names[0], ()))
    actual_stubs = [
        normalize_visit_text(" ".join(label_text(data[c][i]) for c in stub_cols)).strip()
        for i in range(n_rows)
    ]
    def variant(label):
        if pct_chg_re.search(label):
            return "Percent (%) Change from Baseline"
        if abs_chg_re.search(label):
            return "Change from Baseline"
        return "Observed"

    required = ["Observed"]
    if shell_has_abs:
        required.append("Change from Baseline")
    if shell_has_pct:
        required.append("Percent (%) Change from Baseline")
    # One layout repeats the visit on every variant. Others put visits under
    # section headers, or unqualified variant labels below each visit.
    patterns = [(v, re.compile(rf"(?<!\w){re.escape(v)}(?!\w)", re.I))
                for v in sorted(post_visits, key=len, reverse=True)]
    # Restrict coverage when the note explicitly scopes a variant to one visit.
    expected = {kind: post_visits for kind in required}
    for sentence in re.split(r"[.;]", shell.get("programming_note") or ""):
        kind = variant(sentence)
        if kind != "Observed" and re.search(r"\bonly\b", sentence, re.I):
            selected = [v for v, pat in patterns if pat.search(sentence)]
            if selected:
                expected[kind] = selected

    groups = {}
    group = ""
    headers = table.get("columns") or []
    by_parameter = stub_count > 1 and headers and re.fullmatch(
        r"(?:parameter|(?:lab(?:oratory)? )?test|paramcd)(?:\s*\(units?\))?",
        str(headers[0].get("header") or "").strip(), re.I)
    for idx, text in enumerate(actual_stubs):
        if by_parameter:
            group = label_text(data[stub_cols[0]][idx]).strip() or group
        visit = next((v for v, pat in patterns if pat.search(text)), None)
        groups.setdefault(group, []).append((text, visit, variant(text)))
    for group, entries in groups.items():
        first_change = next((i for i, (_, _, k) in enumerate(entries) if k != "Observed"), len(entries))
        stacked = (all(kind == "Observed" for _, v, kind in entries if v)
                   and len({v for _, v, _ in entries[:first_change] if v}) >= 2)
        seen = set()
        section = "Observed"
        visit = None
        for text, v, kind in entries:
            if v:
                visit = v
                seen.add((visit, section if stacked else kind))
            elif kind != "Observed":
                if stacked:
                    section = kind
                elif visit:
                    seen.add((visit, kind))
            elif re.fullmatch(r"(?:observed|baseline)", text, re.I):
                section = "Observed"
                visit = None
        if not seen and len(groups) > 1:
            continue
        missing = {k: [v for v in visits if (v, k) not in seen] for k, visits in expected.items()}
        missing = {k: vs for k, vs in missing.items() if vs}
        if missing:
            detail = "；".join(f"{k} 缺少 {'、'.join(vs[:5])}" for k, vs in missing.items())
            location = f"{group} " if group else ""
            raise ValueError(f"{location}Shell 包含 {' / '.join(missing)} 统计子块，展示 XPT 未逐访视覆盖。{detail}。"
                             "请逐一核对计划访视，重复其他访视不能替代缺失子块。")
    return len(post_visits)


def render_report(
    xpt: Path, spec: ReportSpec, pdf: Path, *, shell: dict | None = None,
    layout: dict | None = None, expected: ExpectedReport | None = None,
    display: dict | None = None, study_id: str = "", annotation: dict | None = None,
    schemas: dict | None = None,
) -> dict:
    from .pdf_checks import has_nonzero_display_value, is_no_data_display
    from .report_pdf import render_tfl_pdf

    if not xpt.is_file() or xpt.is_symlink() or xpt.stat().st_size > 256 * 1024 * 1024:
        raise ValueError("缺少合法的本次输出 XPT，或文件超限")
    data, meta = read_xport(str(xpt), output_format="dict", disable_datetime_conversion=True)
    spec = align_spec_columns(data, spec)
    names = [col.name for col in spec.columns]
    if len(names) != len(set(names)):
        raise ValueError("报告存在重复列")
    missing = set(names) - set(data)
    if missing:
        raise ValueError("报告引用 XPT 中不存在的列：" + ", ".join(sorted(missing)) + "；实际列：" + ", ".join(data))
    stub_count_pre = max(1, int((shell or {}).get("table", {}).get("row_label_columns") or 1))
    for col_name in names[stub_count_pre:]:
        for r_idx, raw_val in enumerate(data[col_name], 1):
            val_s = "" if raw_val is None else str(raw_val).strip()
            if re.search(r"\S {4,}\S", val_s):
                if output_kind(shell) == "Listing":
                    from ..diagnostics import ValidationIssue
                    raise ValidationIssue("LISTING_CELL_SPACING", f"第 {r_idx} 行 {col_name} 有大段连续空白，请检查拼接。",
                                          row=r_idx, column=col_name)
                raise ValueError(
                    f"展示 XPT 数值单元格包含大段连续空白（第 {r_idx} 行 {col_name}={val_s[:80]!r}），"
                    "常见于 SAS 用 '||' 拼接定长字符变量时未对两侧套 strip()；"
                    "请改用 strip(a) || ' (' || strip(b) || ')' 或预加载宏 %tfl_fmt_meansd / %tfl_fmt_minmax / %tfl_stats（不要通过缩小列 LENGTH 来绕过）。"
                )
    from ..materials import check_hidden_columns
    check_hidden_columns(data, names)
    if shell:
        validate_report_shell(spec, shell)
    headers = _report_headers(data, spec)
    display = display or {}
    annotation = {**(annotation or {}), "display": display}
    no_data = is_no_data_display(data, names)
    if shell:
        validate_header_n_consistency(headers, shell)
        validate_header_n_nonzero_arms(
            headers, names, shell, annotation=annotation, schemas=schemas,
            allow_all_zero=bool(display.get("allow_all_zero")),
        )
    checked_rows = validate_shell_rows(
        data, spec, shell, required_labels=display.get("required_row_labels", ()), annotation=annotation,
    ) if shell else 0
    if shell and not no_data:
        allow_zero = bool(display.get("allow_all_zero"))
        validate_nonblank_data_columns(data, names, shell, allow_all_zero=allow_zero)
        validate_no_duplicated_rows(data, names, shell, allow_all_zero=allow_zero)
        validate_programming_note_parameters(data, names, shell, schemas, allow_all_zero=allow_zero)
        validate_programming_note_change_blocks(data, names, shell, allow_all_zero=allow_zero)
    group_limits = {}
    if display.get("check_subject_counts") or display.get("percentage_denominator"):
        stub_count = int((shell or {}).get("table", {}).get("row_label_columns") or 1)
        for column, header in zip(spec.columns[stub_count:], headers[stub_count:]):
            match = re.search(r"\bN\s*=\s*(\d+)\b", header, re.I)
            if column.header_n is None and not match and shell and shell.get("table"):
                # A count-only Shell has no visible N. Use approved per-row denominators.
                continue
            if column.header_n is None or match is None or not re.search(r"\bN\s*=\s*\{N\}", column.label, re.I):
                raise ValueError(f"{column.name} 启用了受试者人数检查，须提供动态表头 N。")
            group_limits[column.name] = int(match[1])
    from .display_diagnostics import display_diagnostics
    warnings = (display_diagnostics(data, names, shell, display, group_limits, annotation=annotation, schemas=schemas)
                if shell and not no_data else [])
    checked_cells = validate_display_data(data, spec, shell) if shell and not no_data else 0
    checked_relationships = check_statistical_relationships(data, names, shell or {}, display,
                                                               group_limits=group_limits or None)
    paired = {}
    checked_summaries = validate_summary_blocks(
        data, spec, shell, group_limits=group_limits, allow_all_zero=bool(display.get("allow_all_zero")),
        paired_source=display.get("paired_count_source"), paired_coverage=paired,
    ) if shell else 0
    row_count = len(next(iter(data.values()))) if data else 0
    if row_count > 50_000:
        raise ValueError("报告数据超过 50000 行")
    checked_statistics = verify_expected_values(data, dict(zip(names, headers)), expected) if expected else None
    resolved = render_tfl_pdf(data, spec, headers, pdf, shell=shell, layout=layout, study_id=study_id)
    if resolved.get("missing_glyphs"):
        warnings.append("PDF 字体缺少字形，请核对显示：" + ", ".join(resolved["missing_glyphs"][:20]))
    pdf.with_suffix(".layout.json").write_text(json.dumps(resolved, ensure_ascii=False, indent=2), encoding="utf-8")
    displayed_headers = ["\n".join(row[col] for row in resolved["headers"] if row[col]) for col in range(len(names))]
    stub_count = int((shell or {}).get("table", {}).get("row_label_columns") or 1)
    nonzero = has_nonzero_display_value(value for name in names[stub_count:] for value in data[name])
    return {"rows": row_count, "statistical_warnings": warnings, "columns": meta.column_names, "rendered_headers": displayed_headers,
            "subject_limit_columns": list(group_limits), "format_checked_cells": checked_cells,
            "required_rows_checked": checked_rows, "summary_blocks_checked": checked_summaries,
            "paired_count_checks": paired, "layout": resolved, "statistical_relationships_checked": checked_relationships,
            "statistical_checks": checked_statistics, "no_data_display": no_data, "has_nonzero_values": nonzero}
