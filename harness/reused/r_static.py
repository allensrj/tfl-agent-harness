"""Deterministic static checks for generated R programs.

These checks intentionally avoid claiming interpreter-level validity. They catch
common structural mistakes before an LLM review or a real Rscript batch run
（后续阶段可接真实 Rscript 执行 + log 核查）。
"""

from __future__ import annotations

import re
from typing import Any


from .program_header import validate_program_header

Issue = dict[str, Any]


def _issue(
    severity: str,
    category: str,
    line: int | None,
    message: str,
    suggestion: str,
) -> Issue:
    return {
        "severity": severity,
        "category": category,
        "line": line,
        "message": message,
        "suggestion": suggestion,
    }


def _mask_comments_and_strings(code: str) -> tuple[str, list[Issue]]:
    """Mask R comments (# 到行尾) and strings，保留换行，报告未闭合字符串。"""
    output = list(code)
    issues: list[Issue] = []
    state = "normal"
    state_line = 1
    quote = ""
    line = 1
    index = 0

    while index < len(code):
        char = code[index]

        if state == "comment":
            if char != "\n":
                output[index] = " "
            else:
                state = "normal"
        elif state == "string":
            if char == "\\":
                output[index] = " "
                if index + 1 < len(code) and code[index + 1] != "\n":
                    output[index + 1] = " "
                    index += 2
                    continue
            elif char == quote:
                output[index] = " "
                state = "normal"
            elif char != "\n":
                # R 允许字符串内的字面换行（如 tfrmt 表头），保持 string 状态
                output[index] = " "
        elif char == "#":
            state = "comment"
            output[index] = " "
        elif char in {"'", '"'}:
            state = "string"
            state_line = line
            quote = char
            output[index] = " "

        if char == "\n":
            line += 1
        index += 1

    if state == "string":
        issues.append(
            _issue(
                "error",
                "string",
                state_line,
                "字符串引号没有闭合。",
                "补充匹配的字符串引号。",
            )
        )
    return "".join(output), issues


def _strip_comments(code: str) -> str:
    """Replace R comments (# to EOL) with spaces while preserving string literals and offsets."""
    output = list(code)
    state = "normal"
    quote = ""
    index = 0
    while index < len(code):
        char = code[index]
        if state == "comment":
            if char != "\n":
                output[index] = " "
            else:
                state = "normal"
        elif state == "string":
            if char == "\\":
                if index + 1 < len(code) and code[index + 1] != "\n":
                    index += 2
                    continue
            elif char == quote:
                state = "normal"
        elif char == "#":
            state = "comment"
            output[index] = " "
        elif char in {"'", '"'}:
            state = "string"
            quote = char
        index += 1
    return "".join(output)


def _check_brackets(masked_code: str) -> list[Issue]:
    """圆括号/花括号/方括号配对核查。"""
    issues: list[Issue] = []
    stack: list[tuple[str, int]] = []
    pairs = {")": "(", "]": "[", "}": "{"}
    line = 1
    for char in masked_code:
        if char in "([{":
            stack.append((char, line))
        elif char in ")]}":
            if stack and stack[-1][0] == pairs[char]:
                stack.pop()
            else:
                issues.append(
                    _issue(
                        "error",
                        "delimiter",
                        line,
                        f"发现没有对应左括号的 {char!r}。",
                        "删除多余括号或补充对应左括号。",
                    )
                )
        if char == "\n":
            line += 1
    for opening, opening_line in stack:
        issues.append(
            _issue(
                "error",
                "delimiter",
                opening_line,
                f"{opening!r} 没有对应的右括号。",
                "补充对应右括号。",
            )
        )
    return issues


def _check_sas_remnants(masked_code: str) -> list[Issue]:
    """SAS 语法残留：换成 R 后这些一律是语法错误。"""
    issues: list[Issue] = []
    patterns = [
        (r"\bproc\s+[a-z_][a-z0-9_]*\b", "proc <name>", "PROC 步骤", "改用对应 R 包函数（如 dplyr/tidyr/reporter）。"),
        (r"%let\s+[a-z_]", "%let", "宏变量赋值", "改用 R 变量赋值（name <- value）。"),
        (r"\blibname\s+[a-z_]", "libname", "库引用", "改用 tfl_read_adam('ADSL') 读取研究数据。"),
        (r"\brun\s*;", "run;", "步骤结束", "R 不需要 run; 结束符，直接删除。"),
        (r"\bquit\s*;", "quit;", "交互步骤结束", "R 不需要 quit; 结束符，直接删除。"),
        (r"%macro\b|%mend\b", "%macro/%mend", "宏定义", "改用 R 函数（function(...) {...}）。"),
    ]
    for pattern, sample, label, suggestion in patterns:
        for match in re.finditer(pattern, masked_code, re.IGNORECASE):
            issues.append(
                _issue(
                    "error",
                    "sas_remnant",
                    masked_code.count("\n", 0, match.start()) + 1,
                    f"发现 SAS 语法残留 {sample}（{label}），在 R 中是语法错误。",
                    suggestion,
                )
            )
    return issues


def _check_environment_hygiene(masked_code: str, code_no_comments: str) -> list[Issue]:
    """可移植性：install.packages / setwd / 绝对路径。"""
    issues: list[Issue] = []
    for match in re.finditer(r"\binstall\.packages\s*\(", masked_code):
        issues.append(
            _issue(
                "error",
                "environment",
                masked_code.count("\n", 0, match.start()) + 1,
                "程序内调用 install.packages()，破坏可重复运行。",
                "删除该调用；运行环境已预装所需 R 包。",
            )
        )
    for match in re.finditer(r"\bsetwd\s*\(", masked_code):
        issues.append(
            _issue(
                "error",
                "environment",
                masked_code.count("\n", 0, match.start()) + 1,
                "程序内调用 setwd()，依赖本机目录结构。",
                "删除 setwd；使用 tfl_read_adam()、tfl_pdf_path() 和 tfl_export_xpt()。",
            )
        )
    for match in re.finditer(r"(?:['\"])(?:/Users/|/home/|[A-Za-z]:\\\\)", code_no_comments):
        issues.append(
            _issue(
                "warning",
                "environment",
                code_no_comments.count("\n", 0, match.start()) + 1,
                "发现疑似宿主机绝对路径，程序不可移植。",
                "改用 tfl_read_adam()、tfl_pdf_path() 和 tfl_export_xpt()，不要硬编码本机路径。",
            )
        )
    return issues


# ---------------------------------------------------------------- 安全策略
# CR-03 前置门：生成代码最终在宿主机/沙箱执行，危险能力调用一律判 error
# 进入修复循环。静态检查不能替代沙箱，只拦截无恶意但危险的写法与明显的
# 注入载荷；真正的权限隔离由执行沙箱负责。

_SECURITY_ERROR_CALLS: dict[str, str] = {
    "system": "执行任意系统命令",
    "system2": "执行任意系统命令",
    "shell": "执行任意 shell 命令",
    "shell.exec": "执行/打开任意文件",
    "download.file": "访问网络下载文件",
    "dyn.load": "加载任意原生动态库",
    "dyn.unload": "卸载原生动态库",
    "socketConnection": "建立任意网络连接",
}

# 整包禁用（任何 namespaced 调用或 library/require 引用）：进程派生 / 网络 / 运行时装包
_SECURITY_BANNED_PACKAGES: tuple[str, ...] = (
    "sys", "processx", "callr",
    "httr", "httr2", "RCurl", "curl", "crul", "downloader",
    "remotes", "devtools", "pak", "BiocManager",
)

_SECURITY_WARN_CALLS: dict[str, str] = {
    "unlink": "删除文件",
    "file.remove": "删除文件",
    "file.rename": "移动/重命名文件",
    "Sys.setenv": "修改进程环境变量",
    "readRenviron": "读取环境配置文件",
    "source": "执行外部 R 脚本",
}


def _check_security_policy(code: str, masked_code: str) -> list[Issue]:
    """危险能力拦截：命令执行 / 网络访问 / 动态库 / 凭据读取 / 文件删除。"""
    issues: list[Issue] = []

    for name, capability in _SECURITY_ERROR_CALLS.items():
        for match in re.finditer(rf"\b{re.escape(name)}\s*\(", masked_code):
            issues.append(
                _issue(
                    "error",
                    "security",
                    masked_code.count("\n", 0, match.start()) + 1,
                    f"调用 {name}()：{capability}，超出 TFL 程序的最小权限范围。",
                    "删除该调用；TFL 程序只做数据变换与报表输出，无需系统/网络能力。",
                )
            )

    banned = "|".join(_SECURITY_BANNED_PACKAGES)
    for match in re.finditer(rf"\b(?:{banned})::[A-Za-z.]+", masked_code):
        issues.append(
            _issue(
                "error",
                "security",
                masked_code.count("\n", 0, match.start()) + 1,
                f"调用被禁包的 namespaced 函数 {match.group(0)}：进程派生/网络访问/运行时安装包均被禁止。",
                "删除该调用；所需能力应已在项目预装包与数据文件内。",
            )
        )
    for match in re.finditer(rf"\b(?:library|require)\s*\(\s*({banned})\b", masked_code):
        issues.append(
            _issue(
                "error",
                "security",
                masked_code.count("\n", 0, match.start()) + 1,
                f"加载被禁包 {match.group(1)}：进程派生/网络访问/运行时安装包均被禁止。",
                "删除该 library/require 调用。",
            )
        )

    for name, capability in _SECURITY_WARN_CALLS.items():
        for match in re.finditer(rf"\b{re.escape(name)}\s*\(", masked_code):
            issues.append(
                _issue(
                    "warning",
                    "security",
                    masked_code.count("\n", 0, match.start()) + 1,
                    f"调用 {name}()：{capability}，TFL 程序通常不需要。",
                    "确认必要性；优先删除，确需使用请改用项目相对路径并人工复核。",
                )
            )

    # 以下需要在去注释后的代码上匹配（字符串内容参与判定，masked 版已被抹除）
    for match in re.finditer(r"\bSys\.getenv\s*\(\s*[\"'][^\"']*(?:KEY|TOKEN|SECRET|PASSWORD)[^\"']*[\"']", code, re.IGNORECASE):
        issues.append(
            _issue(
                "error",
                "security",
                code.count("\n", 0, match.start()) + 1,
                "Sys.getenv() 读取疑似凭据的环境变量（KEY/TOKEN/SECRET/PASSWORD），存在密钥外泄风险。",
                "删除该调用；TFL 程序不需要也不允许访问模型凭据。",
            )
        )
    for match in re.finditer(r"\burl\s*\(\s*[\"']https?://", code, re.IGNORECASE):
        issues.append(
            _issue(
                "error",
                "security",
                code.count("\n", 0, match.start()) + 1,
                "url() 打开 http(s) 连接：网络访问被禁止。",
                "删除该调用；输入数据一律通过 tfl_read_adam() 读取。",
            )
        )
    return issues


def _iter_call_spans(masked_code: str, names: tuple[str, ...]):
    """Yield (name, args_text, line, args_start, args_end) for each name(...) call
    （括号配平截取参数；start/end 为原串下标，mask 不改变长度，可切回原文）。"""
    pattern = re.compile(r"\b(" + "|".join(names) + r")\s*\(")
    for match in pattern.finditer(masked_code):
        name = match.group(1)
        line = masked_code.count("\n", 0, match.start()) + 1
        depth = 1
        index = match.end()
        while index < len(masked_code) and depth > 0:
            char = masked_code[index]
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            index += 1
        yield name, masked_code[match.end() : index - 1], line, match.end(), index - 1


def _check_na_rm(masked_code: str) -> list[Issue]:
    """mean/sd/median/min/max 汇总调用缺 na.rm（warning 级启发式）。"""
    issues: list[Issue] = []
    for name, args, line, _start, _end in _iter_call_spans(
        masked_code, ("mean", "sd", "median", "min", "max")
    ):
        if not args.strip():
            continue  # min() 空调用是 R 合法（Inf），跳过
        if "na.rm" not in args and "is.na" not in args:
            issues.append(
                _issue(
                    "warning",
                    "na_handling",
                    line,
                    f"{name}() 汇总调用未发现 na.rm = TRUE，数据含 NA 时结果会是 NA。",
                    f"改为 {name}(x, na.rm = TRUE)；若此处确实不需要请忽略。",
                )
            )
    return issues


def _check_output_structure(masked_code: str) -> list[Issue]:
    """整体结构：library 调用、reporter write_report 输出。"""
    issues: list[Issue] = []
    if not re.search(r"\b(?:library|require)\s*\(", masked_code):
        issues.append(
            _issue(
                "warning",
                "structure",
                None,
                "未发现 library()/require() 调用，函数可能无法解析。",
                "在文件顶部集中声明 library(haven)、library(dplyr)、library(reporter) 等。",
            )
        )
    if not re.search(r"\bwrite_report\s*\(", masked_code):
        issues.append(
            _issue(
                "warning",
                "structure",
                None,
                "未发现 reporter::write_report() 输出，交付物可能不是 PDF。",
                "用 create_report(tfl_pdf_path(), output_type = 'PDF') %>% add_content(...) 后 write_report() 输出 PDF。",
            )
        )
    return issues


_RTF_REMNANTS = (
    "rtf_page", "rtf_title", "rtf_colheader", "rtf_body", "rtf_footnote",
    "rtf_source", "rtf_encode", "write_rtf", "rtf_doc",
)


def _check_pdf_table_style(code: str, masked_code: str) -> list[Issue]:
    """三线表启发式：reporter 输出参数缺失/违规、r2rtf 残留（warning/error 级）。

    字符串内容会被 mask，borders/output_type 的取值判断需切回原文。"""
    issues: list[Issue] = []
    for name, args, line, start, end in _iter_call_spans(
        masked_code, ("create_table", "create_report", *_RTF_REMNANTS)
    ):
        if name == "create_table":
            if "borders" not in args:
                issues.append(
                    _issue(
                        "warning",
                        "pdf_style",
                        line,
                        "create_table 未设置 borders：默认 borders = \"none\" 只有表头下线，缺顶线和底线。",
                        'create_table(df, borders = c("top", "bottom"))。',
                    )
                )
            else:
                raw_args = code[start:end]
                has_top = re.search(r"[\"']top[\"']", raw_args)
                has_bottom = re.search(r"[\"']bottom[\"']", raw_args)
                if not (has_top and has_bottom):
                    issues.append(
                        _issue(
                            "warning",
                            "pdf_style",
                            line,
                            "create_table 的 borders 未同时包含 \"top\" 和 \"bottom\"，三线表缺顶线或底线。",
                            '改为 borders = c("top", "bottom")；禁止 "all"/"outside"/"inside"/"body"（出现竖线或方框）。',
                        )
                    )
        elif name == "create_report":
            raw_args = code[start:end]
            if "PDF" not in raw_args:
                issues.append(
                    _issue(
                        "warning",
                        "pdf_style",
                        line,
                        "create_report 未发现 output_type = \"PDF\"，交付物可能不是 PDF。",
                        'create_report(..., output_type = "PDF")，输出文件用 .pdf 后缀。',
                    )
                )
        else:  # r2rtf / pharmaRTF 残留
            issues.append(
                _issue(
                    "error",
                    "pdf_style",
                    line,
                    f"发现 RTF 出表残留调用 {name}()，本项目已改用 reporter 输出 PDF。",
                    "删除 r2rtf/pharmaRTF 调用，改用 create_table + create_report(output_type = \"PDF\") + write_report。",
                )
            )
    return issues


_PDF_NAME_PATTERN = re.compile(r"[\"']([^\"']*\.pdf)[\"']")
_PDF_NAME_RULE = re.compile(r"^table\d{2}_[0-9]+(?:_[0-9]+)*\.pdf$")
_WIDTH_ARG = re.compile(r"\bwidth\s*=\s*([0-9]+(?:\.[0-9]+)?)")
_MARGINS_ARG = re.compile(
    r"\bleft\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*,\s*right\s*=\s*([0-9]+(?:\.[0-9]+)?)"
)

# 列宽安全余量：实测 reporter 1.4.x 在合计正好等于可用宽度时仍可能把
# 放不下的列（如 Overall）挪到续页（与列宽分配方式相关的浮点临界行为），
# 因此合计达到预算即判 error，目标应为预算减去余量。
_WIDTH_SAFETY_MARGIN = 0.1


def _usable_page_width(code_no_comments: str, masked_code: str) -> float:
    """可用宽度 = 纸宽 − 左右边距。letter landscape 11in / portrait 8.5in。

    orientation 的取值是字符串字面量（masked 后不可见），须在去注释原文上判断；
    set_margins 的数值不受 mask 影响。
    """
    page_width = 8.5 if re.search(r"\borientation\s*=\s*[\"']portrait", code_no_comments) else 11.0
    margins_match = None
    for _name, args, _line, _start, _end in _iter_call_spans(masked_code, ("set_margins",)):
        margins_match = _MARGINS_ARG.search(args)
    if margins_match:
        return page_width - float(margins_match.group(1)) - float(margins_match.group(2))
    return page_width - 2.0  # reporter 默认左右边距各 1 英寸


_DYNAMIC_WIDTH_ARG = re.compile(r"\bwidth\s*=\s*(?!\d+(?:\.\d+)?\b)[^,)]+")
_VALID_FONT_SIZES = {8, 9, 10, 11, 12}
_VALID_UNITS = {"inches", "cm"}


def _check_reporter_api(code_no_comments: str, masked_code: str) -> list[Issue]:
    """Catch high-frequency reporter package API errors before spending a Docker run."""
    issues: list[Issue] = []
    # 1) reporter::define() uses base NSE; tidy-eval `!!sym(...)` fails at runtime with "Variable does not exist: !".
    for _name, args, line, _s, _e in _iter_call_spans(masked_code, ("define",)):
        if re.search(r"!!\s*(?:[A-Za-z_.][\w.]*::)?", args):
            issues.append(
                _issue(
                    "error",
                    "reporter_api",
                    line,
                    "reporter::define() 使用 base NSE，不支持 tidy-eval 的 !! / !!sym(...) 写法（运行时会报 Variable does not exist: !）。",
                    '动态列请改用 define(tbl, col_name, ..., standard_eval = TRUE) 或 do.call(define, list(tbl, as.name(col_name), ...))，或改用 tfl_submit_r(..., report_spec = ...) 确定性渲染。',
                )
            )
    # 2) reporter::create_report() argument validation
    for _name, args_masked, line, start, end in _iter_call_spans(masked_code, ("create_report",)):
        raw_args = code_no_comments[start:end]
        if re.search(r"\bpage_size\s*=", args_masked):
            issues.append(
                _issue(
                    "error",
                    "reporter_api",
                    line,
                    "reporter::create_report() 不存在 page_size 参数（实际参数名为 paper_size，默认 \"letter\"）。",
                    '删除 page_size 或改用 paper_size = "letter"。',
                )
            )
        units_match = re.search(r"\bunits\s*=\s*[\"']([^\"']+)[\"']", raw_args)
        if units_match and units_match.group(1).strip().lower() not in _VALID_UNITS:
            bad_u = units_match.group(1)
            issues.append(
                _issue(
                    "error",
                    "reporter_api",
                    line,
                    f"reporter::create_report() 的 units = {bad_u!r} 无效；仅支持 \"inches\" 或 \"cm\"。",
                    '改为 units = "inches"（或省略以使用默认值）。',
                )
            )
        fs_match = re.search(r"\bfont_size\s*=\s*(\d+(?:\.\d+)?)\b", args_masked)
        if fs_match:
            fs_val = float(fs_match.group(1))
            if not fs_val.is_integer() or int(fs_val) not in _VALID_FONT_SIZES:
                issues.append(
                    _issue(
                        "error",
                        "reporter_api",
                        line,
                        f"reporter::create_report() 的 font_size = {fs_match.group(1)} 无效；仅支持 8、9、10、11、12。",
                        "改用 font_size = 8 并配合 set_margins(left = 0.5, right = 0.5)，或使用 tfl_submit_r(..., report_spec = ...) 确定性渲染宽表。",
                    )
                )
    return issues


_SPRINTF_CONV_RE = re.compile(r"%(?:\d+\$)?[-+ 0#]*(?:\*|\d+)?(?:\.(?:\*|\d+))?[diouxXfeEgGaAs]")


def _check_sprintf_percent(code_no_comments: str) -> list[Issue]:
    """Catch unescaped literal '%' inside sprintf() format strings (e.g. 'n (%)')."""
    issues: list[Issue] = []
    for match in re.finditer(r"\bsprintf\s*\(\s*([\"'])((?:\\.|(?!\1).)*)\1", code_no_comments, re.DOTALL):
        fmt = match.group(2)
        idx = 0
        bad_token = None
        while idx < len(fmt):
            if fmt[idx] != "%":
                idx += 1
                continue
            if idx + 1 < len(fmt) and fmt[idx + 1] == "%":
                idx += 2
                continue
            conv = _SPRINTF_CONV_RE.match(fmt, idx)
            if conv:
                idx = conv.end()
                continue
            bad_token = fmt[max(0, idx - 4):min(len(fmt), idx + 6)]
            break
        if bad_token is not None:
            line = code_no_comments.count("\n", 0, match.start()) + 1
            issues.append(
                _issue(
                    "error",
                    "syntax",
                    line,
                    f"sprintf() 格式串中存在未转义的 '%'（片段：{bad_token!r}），运行时会触发 too few arguments 或无效格式报错。",
                    '字面百分号须双写为 "%%"，例如 "n (%%)" 或 "n (%%) [e]"。',
                )
            )
    return issues


def _table_width_groups(masked_code: str) -> list[tuple[int | None, float, bool]]:
    """Group define(width = ...) totals per create_table() block and track dynamic/looped widths."""
    table_starts = [match.start() for match in re.finditer(r"\bcreate_table\s*\(", masked_code)]
    if not table_starts:
        total = 0.0
        seen = False
        has_dynamic = False
        first_line = None
        for _name, args, line, _s, _e in _iter_call_spans(masked_code, ("define",)):
            width_match = _WIDTH_ARG.search(args)
            if width_match:
                total += float(width_match.group(1))
                seen = True
                if first_line is None:
                    first_line = line
            elif _DYNAMIC_WIDTH_ARG.search(args):
                has_dynamic = True
                seen = True
                if first_line is None:
                    first_line = line
        if re.search(r"\b(?:for|while)\s*\([^)]*\)[^{;]*\{[^}]*\bdefine\s*\(", masked_code, re.DOTALL):
            has_dynamic = True
        return [(first_line, total, has_dynamic)] if seen else []

    boundaries = [*table_starts, len(masked_code)]
    groups: list[tuple[int | None, float, bool]] = []
    for idx, start in enumerate(table_starts):
        end = boundaries[idx + 1]
        segment = masked_code[start:end]
        total = 0.0
        seen = False
        has_dynamic = bool(re.search(r"\b(?:for|while)\s*\([^)]*\)[^{;]*\{[^}]*\bdefine\s*\(", segment, re.DOTALL))
        for _name, args, _line, _s, _e in _iter_call_spans(segment, ("define",)):
            width_match = _WIDTH_ARG.search(args)
            if width_match:
                total += float(width_match.group(1))
                seen = True
            elif _DYNAMIC_WIDTH_ARG.search(args):
                has_dynamic = True
                seen = True
        if seen:
            groups.append((masked_code.count("\n", 0, start) + 1, total, has_dynamic))
    return groups


_BLANK_LABEL_ARG = re.compile(r"\blabel\s*=\s*(?:['\"]\s*['\"]|NULL\b)")


def _check_blank_data_headers(code_no_comments: str, masked_code: str) -> list[Issue]:
    """Reject reporter create_table() blocks that wipe data-column headers with label = ''."""
    issues: list[Issue] = []
    table_starts = [match.start() for match in re.finditer(r"\bcreate_table\s*\(", masked_code)]
    if not table_starts:
        return issues
    boundaries = [*table_starts, len(masked_code)]
    for idx, start in enumerate(table_starts):
        end = boundaries[idx + 1]
        seg_masked = masked_code[start:end]
        seg_raw = code_no_comments[start:end]
        blank_data_lines: list[int] = []
        define_index = 0
        for _name, _args, rel_line, call_start, call_end in _iter_call_spans(seg_masked, ("define",)):
            define_index += 1
            # First 1-2 defines may be stub/row-label columns legitimately using label = "".
            if define_index <= 2:
                continue
            raw_call = seg_raw[call_start:call_end]
            if _BLANK_LABEL_ARG.search(raw_call):
                blank_data_lines.append(code_no_comments.count("\n", 0, start) + rel_line)
        if len(blank_data_lines) >= 2:
            issues.append(
                _issue(
                    "error",
                    "layout",
                    blank_data_lines[0],
                    f"检测到 {len(blank_data_lines)} 个数据列 define() 使用空表头 label = \"\"，疑似吞掉多层表头的子列头。",
                    "多层表头表请优先在 tfl_submit_r 中传入 report_spec 自动按 Shell 渲染；若使用 reporter，请为每个数据列填写真实叶子列头并配合 spanning_header(from = ..., to = ..., label = ..., level = ...) 绘制跨列头。",
                )
            )
    return issues


def _check_layout_rules(code_no_comments: str, masked_code: str) -> list[Issue]:
    """版式确定性规则：单页宽度预算与分页提示（warning/error 级）。"""
    issues: list[Issue] = []
    for _name, args, line, _start, _end in _iter_call_spans(masked_code, ("add_content",)):
        if re.search(r"\bpage_break\s*=\s*[A-Za-z_.][\w.]*\s*>\s*1L?\s*(?:,|$)", args):
            issues.append(_issue(
                "warning", "layout", line,
                "add_content 的 page_break 在当前表块之后生效；按 i > 1 条件可能把前两块放到同页。",
                "若每个表块对应一页，用 page_break = i < length(page_start)，按实际循环变量和切片列表调整。"
            ))
    # 1) 硬编码 .pdf 输出路径提醒（应使用 tfl_pdf_path()）
    if not re.search(r"\btfl_pdf_path\s*\(", masked_code):
        for match in _PDF_NAME_PATTERN.finditer(code_no_comments):
            name = match.group(1).rsplit("/", 1)[-1]
            issues.append(
                _issue(
                    "warning",
                    "layout",
                    code_no_comments.count("\n", 0, match.start()) + 1,
                    f"发现硬编码 PDF 路径 {name!r}，未使用 tfl_pdf_path()。",
                    "使用 create_report(tfl_pdf_path(), output_type = 'PDF', ...) 写入沙箱指定路径。",
                )
            )
    # 2) 宽度：按每个 create_table() 独立统计 Σdefine(width)，避免误杀多节/多块表；
    #    存在变量宽度或循环内 define() 时，仅检查字面量已超限，不误报“过窄”
    budget = _usable_page_width(code_no_comments, masked_code)
    target = budget - _WIDTH_SAFETY_MARGIN
    for table_line, total_width, has_dynamic in _table_width_groups(masked_code):
        if total_width >= budget:
            issues.append(
                _issue(
                    "error",
                    "layout",
                    table_line,
                    f"define 列宽合计 {total_width:.2f} 英寸，达到/超过单页可用宽度 {budget:.2f} 英寸："
                    "reporter 在合计正好等于可用宽度时也可能把放不下的列（如 Overall）挪到续页"
                    "（column_split，实测复现），属于版面错误。",
                    f"收窄列宽使合计 ≤ {target:.2f} 英寸（预算 − 0.1 安全余量）："
                    "rowlabel 1.6–2.2、统计列 1.0–1.2、长表头用 \\n 分行；"
                    "不够时 set_margins(left = 0.5, right = 0.5) 扩大预算后仍须留 0.1 余量。",
                )
            )
        elif total_width >= budget - 0.2:
            issues.append(
                _issue(
                    "warning",
                    "layout",
                    table_line,
                    f"define 列宽合计 {total_width:.2f} 英寸，贴近单页可用宽度 {budget:.2f} 英寸，"
                    "临界值下 reporter 可能把放不下的列挪到续页。",
                    f"建议合计 ≤ {target:.2f} 英寸（预算 − 0.1 安全余量）。",
                )
            )
        elif not has_dynamic and total_width < budget - 0.5:
            issues.append(
                _issue(
                    "warning",
                    "layout",
                    table_line,
                    f"define 列宽合计 {total_width:.2f} 英寸，明显小于单页可用宽度 {budget:.2f} 英寸，"
                    "表格未占满页面，右侧留白过大、左右边距不一致。",
                    f"保持各列相对比例，把剩余宽度按比例分配到 rowlabel 列和各统计列，"
                    f"使列宽合计约为 {target:.2f} 英寸（可用宽度 − 0.1 安全余量）。",
                )
            )
    return issues


_ORIENTATION_ARG = re.compile(r"\borientation\s*=\s*[\"']\s*(landscape|portrait)", re.IGNORECASE)


def _check_orientation(code_no_comments: str, expected_orientation: str | None) -> list[Issue]:
    """页面方向必须与期望方向一致（不一致判 error），忽略注释中的文本。"""
    issues: list[Issue] = []
    expected = (expected_orientation or "").strip().lower()
    if expected not in ("landscape", "portrait"):
        return issues
    match = _ORIENTATION_ARG.search(code_no_comments)
    if match is None:
        issues.append(
            _issue(
                "warning",
                "layout",
                None,
                f"未发现 create_report 的 orientation 参数；期望方向为 \"{expected}\"，应显式写出。",
                f'create_report(..., orientation = "{expected}")。',
            )
        )
        return issues
    actual = match.group(1).lower()
    if actual != expected:
        issues.append(
            _issue(
                "error",
                "layout",
                code_no_comments.count("\n", 0, match.start()) + 1,
                f"orientation = \"{actual}\" 与期望方向 \"{expected}\" 不一致。",
                f'改为 orientation = "{expected}"。',
            )
        )
    return issues


_CATALOG_VARIABLES = frozenset({
    "PARAMCD", "LBCAT", "ANRIND", "BNRIND", "ACLSIG", "BCLSIG", "BASETYPE", "AESICAT",
    "SEVERITY", "PREFL", "ONTRTFL", "TRTEMFL", "SAFFL", "ITTFL", "ABLFL",
    "ANL01FL", "ANL02FL", "ANL03FL", "ANL30FL",
})
_COMPANION_CATALOG_PAIRS = (
    ("BCLSIG", "ACLSIG"),
    ("BNRIND", "ANRIND"),
    ("BASEC", "AVALC"),
)
_FLAG_CATALOG_VARIABLES = frozenset({
    "PREFL", "ONTRTFL", "TRTEMFL", "SAFFL", "ITTFL", "ABLFL",
    "ANL01FL", "ANL02FL", "ANL03FL", "ANL30FL",
})
_R_LITERAL = r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""
_CATALOG_TOKENS = re.compile(
    rf"""(?P<raw>[rR]["'](?P<dashes>-*)\(.*?\)(?P=dashes)["'])|(?P<string>{_R_LITERAL})|"""
    r"(?P<name>[\w.]+|`[^`]*`)|==|!=|%in%|[^\s]",
    re.S,
)
_NOTE_VAR_EQ_RE = re.compile(
    r"""(?:\b[A-Za-z][A-Za-z0-9_]*\.)?\b(?P<var>[A-Za-z][A-Za-z0-9_]*)\s*={1,2}\s*"""
    r"""(?:'(?P<s1>[^'\n]+)'|"(?P<s2>[^"\n]+)"|‘(?P<s3>[^’\n]+)’|“(?P<s4>[^”\n]+)” )""".replace(" )", ")"),
)


def _complete_catalog_values(task_payload):
    values = {}
    incomplete = set()
    for schema in (task_payload or {}).get("schemas", {}).values():
        for field in schema.get("variables", ()):
            name = field["name"]
            if name.upper() not in _CATALOG_VARIABLES:
                continue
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
    if not observed:
        return {}, {}

    # Build exact-case allowed sets: observed values + companion pair domain + Define codelists +
    # explicit programming_note `VAR = 'literal'` values (never excusing case mismatches vs observed).
    allowed = {name: set(levels) for name, levels in observed.items()}
    for left, right in _COMPANION_CATALOG_PAIRS:
        if left in observed and right in observed:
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
    return observed, allowed


def _check_observed_catalog(code, task_payload):
    observed_catalog, allowed_catalog = _complete_catalog_values(task_payload)
    if not observed_catalog:
        return []
    tokens = list(_CATALOG_TOKENS.finditer(code))
    words = [t[0] for t in tokens]
    issues = []
    for index, token in enumerate(tokens):
        name = token[0].strip("`")
        if name not in observed_catalog or index + 2 >= len(tokens):
            continue
        operator = words[index + 1]
        literals = []
        if operator in {"==", "!="}:
            literals = tokens[index + 2:index + 3]
        elif operator == "," and (
            (index >= 2 and words[index - 2:index] == ["eqv", "("])
            or (index >= 4 and words[index - 4:index - 2] == ["eqv", "("] and words[index - 1] == "$")
        ):
            if words[index + 3:index + 4] == [")"]:
                literals = tokens[index + 2:index + 3]
        elif words[index + 1:index + 4] == ["%in%", "c", "("]:
            pos = index + 4
            while pos + 1 < len(tokens) and tokens[pos].lastgroup == "string":
                literals.append(tokens[pos])
                if words[pos + 1] == ")":
                    break
                if words[pos + 1] != ",":
                    literals = []
                    break
                pos += 2
            else:
                literals = []
        observed_set = observed_catalog[name]
        observed_fold = {lvl.casefold() for lvl in observed_set}
        allowed_set = allowed_catalog[name]
        for literal in literals:
            if literal.lastgroup != "string":
                continue
            value = re.sub(r"""\\(['"\\])""", r"\1", literal[0][1:-1])
            if not value or "\\" in value or value in observed_set:
                continue
            # Case mismatch against an observed value is always a bug, even if a note/label used different case.
            is_case_mismatch = value.casefold() in observed_fold
            if not is_case_mismatch and value in allowed_set:
                continue
            observed = ", ".join(repr(level) for level in sorted(observed_set)[:30])
            issues.append(_issue(
                "error", "observed_catalog", code.count("\n", 0, literal.start()) + 1,
                f"{name} 比较值 {value!r} 未出现在冻结数据的完整取值目录中。实际取值：{observed}。",
                "使用任务数据中的实际编码（含大小写）；显示标签只用于展示。",
            ))
    return issues


_SAS_BLANK_FILTER_VARS = frozenset({"BASETYPE", "DTYPE"})
_IS_NA_CALL_RE = re.compile(r"(?<![!\w])is\.na\s*\(\s*([^()]+?)\s*\)")
_BLANK_TO_NA_RE = re.compile(
    r"""\bna_if\s*\([^)]*["']\s*["']|\[\s*[^]]*==\s*["']\s*["']\s*\]\s*<-\s*NA(?:\b|_character_)""",
    re.I,
)


def _check_sas_char_is_na(code_no_comments: str, task_payload: dict | None) -> list[Issue]:
    """Catch bare positive is.na(BASETYPE/DTYPE) filters that fail on haven SAS empty strings."""
    if _BLANK_TO_NA_RE.search(code_no_comments):
        return []
    char_vars = set(_SAS_BLANK_FILTER_VARS)
    if task_payload:
        present_char = set()
        for schema in (task_payload.get("schemas") or {}).values():
            for field in schema.get("variables", ()):
                name = str(field.get("name") or "")
                dtype = str(field.get("type") or field.get("data_type") or "").lower()
                if name.upper() in _SAS_BLANK_FILTER_VARS and (not dtype or dtype in {"character", "char", "string", "text", "str"}):
                    present_char.add(name.upper())
        if present_char:
            char_vars = present_char
        elif task_payload.get("schemas"):
            return []
    issues: list[Issue] = []
    for lineno, line in enumerate(code_no_comments.splitlines(), 1):
        # Skip idioms that normalize NA to "" or pair is.na() with empty-string / inequality checks (e.g. is.na(X) | X != "Y").
        if re.search(r"""==\s*["']\s*["']|!=\s*["']|\bnzchar\s*\(|\bis_blank\s*\(|\bis_miss\s*\(|<-\s*["']\s*["']""", line):
            continue
        if re.search(r"""\b(?:ifelse|if_else|coalesce|replace_na)\s*\([^)]*is\.na\s*\([^)]*\)\s*,\s*["']""", line):
            continue
        for match in _IS_NA_CALL_RE.finditer(line):
            arg = match.group(1).strip()
            # Extract trailing column name (e.g. dv$BASETYPE, BASETYPE, dv[["BASETYPE"]])
            col_match = re.search(r"""(?:\$\s*|\[\[\s*["'])?([A-Za-z_][A-Za-z0-9_]*)(?:["']\s*\]\])?\s*$""", arg)
            if not col_match:
                continue
            col = col_match.group(1).upper()
            if col not in char_vars:
                continue
            issues.append(_issue(
                "error",
                "sas_missing_char",
                lineno,
                f"对 SAS 字符列 {col} 直接使用 is.na({arg}) 筛选空值：haven::read_sas() 将 SAS 字符缺失读为 \"\" 而非 NA，该条件会恒为 FALSE 导致整批记录被筛空。",
                f"改为 (is.na({arg}) | trimws(as.character({arg})) == \"\")。",
            ))
    return issues


def _check_lazy_closure_factory(masked_code: str) -> list[Issue]:
    """Catch R closure factories `function(x) function(...)` missing `force(x)` (lazy loop capture trap)."""
    issues: list[Issue] = []
    for match in re.finditer(r"\bfunction\s*\([^)]+\)\s*function\s*\(", masked_code):
        line = masked_code.count("\n", 0, match.start()) + 1
        issues.append(
            _issue(
                "error",
                "r_lazy_closure",
                line,
                "检测到 R 嵌套闭包工厂 `function(...) function(...)` 未调用 force()：R 参数惰性求值会导致循环内构造的所有闭包全部绑定到最后一次迭代值。",
                "改用 { force(arg1); ...; function(...) ... }，或直接在循环内计算结果而不存储闭包函数列表。",
            )
        )
    return issues


def _check_r_haven_date_origin(code_no_comments: str) -> list[Issue]:
    """Catch as.Date(as.numeric(x), origin = '1960-01-01') which shifts haven Date columns back 10 years."""
    issues: list[Issue] = []
    pat = re.compile(
        r"""\bas\.Date\s*\(\s*as\.(?:numeric|double|integer)\s*\([^)]+\)\s*,\s*origin\s*=\s*["']1960-01-01["']""",
        re.I,
    )
    for lineno, line in enumerate(code_no_comments.splitlines(), 1):
        if re.search(r"""\binherits\s*\([^)]*["']Date["']""", line):
            continue
        if pat.search(line):
            issues.append(
                _issue(
                    "error",
                    "r_date_epoch_trap",
                    lineno,
                    "检测到对日期列直接调用 as.Date(as.numeric(...), origin='1960-01-01')：haven::read_xpt()/read_sas() 读入的 SAS 日期列已是 R Date 对象（内部以 1970-01-01 计），强行 as.numeric 后再按 1960-01-01 转换会把全部日期静默回退 10 年（如 2014→2004）。",
                    "请直接调用预加载函数 tfl_fmt_date(x)，或先判断 inherits(x, 'Date') 再分支处理。",
                )
            )
    return issues


def run_static_r_checks(
    code: str, expected_orientation: str | None = None, *, report_spec_mode: bool = False,
    task_payload: dict | None = None, require_header: bool = False, task_id: str | None = None, expected_model=None,
) -> dict[str, Any]:
    """Return deterministic R issues and a conservative summary status."""
    issues = validate_program_header(code, "r", task_id=task_id, expected_model=expected_model) if require_header else []
    if not code.strip():
        issues.append(
            _issue("error", "content", 1, "R 程序为空。", "提供待检查的 R 代码。")
        )
        return {"status": "error", "issues": issues, "counts": {"error": len(issues), "warning": 0}}

    for match in re.finditer(r"```", code):
        issues.append(
            _issue(
                "error",
                "markdown",
                code.count("\n", 0, match.start()) + 1,
                "R 文件中包含 Markdown 代码围栏。",
                "删除 ```r 和 ``` 围栏，只保留原始 R 代码。",
            )
        )

    placeholder_pattern = re.compile(
        r"\b(?:todo|tbd)\b|modify\s+as\s+needed|your[_ -]?(?:path|code|value)",
        re.IGNORECASE,
    )
    for match in placeholder_pattern.finditer(code):
        issues.append(
            _issue(
                "warning",
                "placeholder",
                code.count("\n", 0, match.start()) + 1,
                f"发现可能未完成的占位内容：{match.group(0)!r}。",
                "替换为当前任务的实际代码或明确参数。",
            )
        )

    code_no_comments = _strip_comments(code)
    masked_code, lexical_issues = _mask_comments_and_strings(code)
    issues.extend(lexical_issues)
    issues.extend(_check_brackets(masked_code))
    issues.extend(_check_sas_remnants(masked_code))
    issues.extend(_check_environment_hygiene(masked_code, code_no_comments))
    issues.extend(_check_security_policy(code_no_comments, masked_code))
    issues.extend(_check_na_rm(masked_code))
    issues.extend(_check_sprintf_percent(code_no_comments))
    issues.extend(_check_observed_catalog(code_no_comments, task_payload))
    issues.extend(_check_sas_char_is_na(code_no_comments, task_payload))
    issues.extend(_check_lazy_closure_factory(masked_code))
    if re.search(r"\b(?:head|slice_head|top_n)\s*\(", masked_code):
        from .statistical_checks import _AE_PLACEHOLDER_RE
        shell = (task_payload or {}).get("shell") or {}
        table = shell.get("table") or {}
        stubs = int(table.get("row_label_columns") or 1)
        if (any(_AE_PLACEHOLDER_RE.fullmatch(str(c).strip()) for row in table.get("rows", [])
                for c in row.get("cells", [])[:stubs])
                and not re.search(r"\b(?:top|first)\s+\d+\b", str(shell.get("title")) + " " +
                                  str(shell.get("programming_note")), re.I)):
            issues.append(_issue("warning", "statistical_review", None,
                                 "动态分类表使用了截取函数，请检查是否仅保留前几项或把剩余类别合并到末项。",
                                 "按获批筛选条件和未舍入阈值展开全部类别，Shell 示例行数不限定输出行数。"))
    issues.extend(_check_r_haven_date_origin(code_no_comments))
    if not report_spec_mode:
        issues.extend(_check_reporter_api(code_no_comments, masked_code))
        issues.extend(_check_output_structure(masked_code))
        issues.extend(_check_pdf_table_style(code_no_comments, masked_code))
        issues.extend(_check_blank_data_headers(code_no_comments, masked_code))
        issues.extend(_check_layout_rules(code_no_comments, masked_code))
        issues.extend(_check_orientation(code_no_comments, expected_orientation))
    elif not re.search(r"\btfl_export_xpt\s*\(", masked_code):
        issues.append(
            _issue(
                "warning",
                "structure",
                None,
                "使用 report_spec 渲染 PDF 时，未发现 tfl_export_xpt() 调用。",
                "调用 tfl_export_xpt(final_df) 导出最终展示数据框。",
            )
        )

    error_count = sum(item["severity"] == "error" for item in issues)
    warning_count = sum(item["severity"] == "warning" for item in issues)
    status = "error" if error_count else "warning" if warning_count else "clean"
    return {
        "status": status,
        "issues": issues,
        "counts": {"error": error_count, "warning": warning_count},
    }
