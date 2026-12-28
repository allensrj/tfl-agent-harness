"""One sandbox execution, never an agent/model/retry loop."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import uuid
from bisect import bisect_right
from statistics import median
from pathlib import Path

from .common import HarnessError, atomic_json, file_hash, read_json, read_xport
from .project import HARNESS_ROOT, Project, docker_command, prebuilt_image_candidates, resolve_docker_context

_ISO_DATE = r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?"
_ISO_DATE_RE = re.compile(_ISO_DATE)
_SAFE_HYPHEN_TERMS = frozenset({
    "tfl-r-sandbox", "tfl-sas-sandbox", "pi-tfl-agent-harness", "tfl-project-json",
    "r-reporter-v1", "utf-8", "x-www-form-urlencoded", "no-new-privileges",
    "read-only", "table-layout", "auto-validated", "auto-check-failed",
})
_SUBJECT_ID_RE = re.compile(
    rf"\b(?:{_ISO_DATE}(?![\w-])|[A-Za-z0-9]+(?:-[A-Za-z0-9]+){{2,}}|"
    r"(?:SUBJ|PAT|SITE|USUBJ|SYN|CDISC)[A-Za-z0-9]*-\d{2,})\b"
)
_KEYED_ID_RE = re.compile(
    r"""\b((?:USUBJID|SUBJID|PATID|PATIENTID|SITEID)\b['"]?\s*[:=]\s*)(?:'[^'\r\n]+'|"[^"\r\n]+"|[\w-]+)""",
    re.I,
)
_CRITICAL_SAS_WARNING_RE = re.compile(
    r"(?:truncated|not\s+initialized|uninitialized|repeats\s+of\s+by\s+values|missing\s+values\s+were\s+generated)",
    re.I,
)


def _redact_diagnostic(value: str) -> str:
    def _replace(match: re.Match) -> str:
        token = match.group(0)
        if _ISO_DATE_RE.fullmatch(token) or token.lower() in _SAFE_HYPHEN_TERMS:
            return token
        # Preserve hyphenated English/package tokens that contain no digits (e.g. "read-only-root").
        if not any(ch.isdigit() for ch in token):
            return token
        return "<ID_REDACTED>"

    value = _KEYED_ID_RE.sub(r"\1<ID_REDACTED>", value.strip())
    return _SUBJECT_ID_RE.sub(_replace, value)[:800]


def _resolve_local_image_id(image: str, *, docker_context: str | None = None) -> str | None:
    """Fallback lookup via `docker image ls` for Docker Desktop daemons where `image inspect <tag>` flakes."""
    want = image if ":" in image else f"{image}:latest"
    docker_cmd = docker_command("docker", docker_context=docker_context)
    try:
        ls = subprocess.run(
            [*docker_cmd, "image", "ls", "--no-trunc", "--format", "{{.Repository}}:{{.Tag}}\t{{.ID}}"],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if ls.returncode:
        return None
    for line in ls.stdout.splitlines():
        ref, sep, img_id = line.partition("\t")
        if sep and ref.strip() == want and img_id.strip():
            return img_id.strip()
    return None


def _inspect_local_image(image: str) -> tuple[subprocess.CompletedProcess[str] | None, str]:
    docker_ctx = resolve_docker_context()
    docker_cmd = docker_command("docker", docker_context=docker_ctx)
    try:
        p = subprocess.run([*docker_cmd, "image", "inspect", image], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise HarnessError("SANDBOX_UNAVAILABLE", f"Docker 镜像预检失败：{e}") from e
    if p.returncode:
        resolved_id = (
            _resolve_local_image_id(image, docker_context=docker_ctx)
            if docker_ctx
            else _resolve_local_image_id(image)
        )
        if resolved_id:
            try:
                p = subprocess.run([*docker_cmd, "image", "inspect", resolved_id], capture_output=True, text=True, timeout=20)
            except (OSError, subprocess.TimeoutExpired) as e:
                raise HarnessError("SANDBOX_UNAVAILABLE", f"Docker 镜像预检失败：{e}") from e
    return p, image


def image_info(project: Project, *, language="r") -> dict:
    if shutil.which("docker") is None:
        raise HarnessError("SANDBOX_UNAVAILABLE", "没有 docker CLI。请启动 Docker 并运行 scripts/sandboxes.py pull（或构建 sandbox 镜像）。")
    image = project.config["execution"]["sas_image" if language == "sas" else "image"]
    docker_ctx = resolve_docker_context()
    context = "sandbox/sas" if language == "sas" else "sandbox"
    candidates = prebuilt_image_candidates(image)
    p, _matched = _inspect_local_image(image)
    if p.returncode:
        for candidate in candidates:
            cand_p, _ = _inspect_local_image(candidate)
            if cand_p.returncode == 0:
                p = cand_p
                break
    if p.returncode:
        if candidates:
            ref = candidates[0]
            ctx_flag = f" --context {docker_ctx}" if docker_ctx else ""
            hint = (
                f"Docker 或镜像 {image} 不可用。推荐先拉取预构建镜像："
                f"在 harness 目录执行 python scripts/sandboxes.py pull --only {language}{ctx_flag}"
                f"（或 docker pull {ref} && docker tag {ref} {image}）；"
                f"如需本地构建，可执行 docker build -t {image} {context}/。"
            )
        else:
            hint = f"Docker 或镜像 {image} 不可用。请在 harness 目录执行 docker build -t {image} {context}/。"
        raise HarnessError("SANDBOX_UNAVAILABLE", hint, detail=p.stderr[-500:])
    info = json.loads(p.stdout)[0]
    result = {"id": info["Id"], "repo_digests": info.get("RepoDigests", [])}
    if language == "r":
        result.update(r_helper_sha256=file_hash(HARNESS_ROOT / "R/tfl_io.R"),
                      bootstrap_sha256=file_hash(HARNESS_ROOT / "R/bootstrap.R"))
    elif language == "sas":
        result.update(sas_helper_sha256=file_hash(HARNESS_ROOT / "SAS/tfl_macros.sas"),
                      sas_bootstrap_sha256=file_hash(HARNESS_ROOT / "SAS/bootstrap.sas"))
    return result


def sandbox_command(project: Project, directory: Path, environment: dict, data_dir: Path, spec_path: Path, *, language="r"):
    name = f"pi-tfl-{uuid.uuid4().hex[:12]}"
    outputs = directory / "outputs"
    outputs.mkdir()
    cfg = project.config["execution"]
    uid = os.getuid() if hasattr(os, "getuid") else 1000
    gid = os.getgid() if hasattr(os, "getgid") else 1000
    if uid == 0:
        raise HarnessError("ROOT_EXECUTION", "请以非 root 用户运行 harness。")
    tmpfs_size = str(cfg.get("tmpfs_size", "512m"))
    pids_limit = str(cfg.get("pids_limit", 256))
    workdir = "/work" if language == "sas" else "/work/output"
    # execute() inspects OOMKilled before removing the container in its finally block.
    docker_cmd = docker_command("docker")
    cmd = [*docker_cmd, "run", "--name", name, "--network", "none", "--read-only",
           "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", f"{uid}:{gid}",
           "--memory", str(cfg["memory"]), "--cpus", str(cfg["cpus"]), "--pids-limit", pids_limit,
           "--tmpfs", f"/tmp:rw,noexec,nosuid,nodev,size={tmpfs_size}", "--workdir", workdir]
    for value in ["HOME=/tmp", "LANGUAGE=en", "TZ=UTC"]:
        cmd += ["--env", value]
    if language == "sas":
        output_data = outputs / "data"
        output_data.mkdir()
        mounts = [(data_dir, "/work/input_file/Dataset", "ro"),
                  (HARNESS_ROOT / "SAS", "/work/harness", "ro"),
                  (directory / "program.sas", "/work/job/program.sas", "ro"),
                  (output_data, "/work/output/data", "rw")]
        command = ["opensas", "/work/harness/bootstrap.sas"]
    else:
        for value in ["TFL_DATA_DIR=/work/data", "TFL_PDF_PATH=/work/output/output.pdf",
                      "TFL_XPT_PATH=/work/output/output.xpt", "TFL_SPEC_PATH=/work/job/spec.json"]:
            cmd += ["--env", value]
        mounts = [(data_dir, "/work/data", "ro"), (HARNESS_ROOT / "R", "/work/harness", "ro"),
                  (directory / "program.R", "/work/job/program.R", "ro"),
                  (spec_path, "/work/job/spec.json", "ro"), (outputs, "/work/output", "rw")]
        command = ["Rscript", "--vanilla", "/work/harness/bootstrap.R"]
    for source, target, mode in mounts:
        cmd += ["--volume", f"{source.resolve()}:{target}:{mode}"]
    return [*cmd, environment["id"], *command], name


def execute_r(project: Project, directory: Path, environment: dict, data_dir: Path, spec_path: Path) -> dict:
    return execute(project, directory, environment, data_dir, spec_path, language="r")


def _extract_r_errors(log: str, returncode: int) -> list[str]:
    """Extract multi-line R / rlang / cli errors cleanly, with fallback on non-zero exit."""
    blocks = re.findall(r"\[TFL_ERROR_BEGIN\]\s*(.*?)\s*\[TFL_ERROR_END\]", log, flags=re.S)
    if blocks:
        return [b.strip() for b in blocks if b.strip()]
    lines = log.splitlines()
    errors: list[str] = []
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if re.match(r"^(?:Error(?: in\b|:)|Execution halted|错误[:：])", line):
            chunk = [line.strip()]
            idx += 1
            while idx < len(lines) and (
                re.match(r"^(?:\s+|Caused by|[!ℹ✖×•]|Backtrace:)", lines[idx])
                and not re.match(r"^\[TFL_WARNING\]", lines[idx])
                and len(chunk) < 8
            ):
                if lines[idx].strip():
                    chunk.append(lines[idx].strip())
                idx += 1
            errors.append(" | ".join(chunk))
            continue
        idx += 1
    if not errors and returncode != 0:
        tail = [line.strip() for line in lines if line.strip()][-6:]
        if returncode == 137:
            errors.append(
                "Docker 沙箱进程被 SIGKILL 终止（returncode=137，可能内存超限 OOM）；"
                "处理 ADLB 等大表时请尽早 filter() 所需参数/人群并 select() 必要列以降低内存占用。"
            )
        elif tail:
            errors.append("R 非零退出（returncode=" + str(returncode) + "）：" + " | ".join(tail))
        else:
            errors.append(f"R 进程异常退出（returncode={returncode}），无错误输出。")
    return errors


def _safe_engine_note_causes(notes: list[str]) -> list[str]:
    """Extract only strictly whitelisted, value-free ASCII engine NOTE cause phrases."""
    patterns = (
        (r"^invalid (?:\w+\s+)?argument to function\s+[A-Za-z_]\w*", None),
        (r"^division by zero detected\b", "Division by zero detected"),
        (r"^mathematical operations could not be performed\b", "Mathematical operations could not be performed"),
        (r"^array subscript out of range\b", "Array subscript out of range"),
        (r"^invalid numeric data\b", "Invalid numeric data"),
        (r"^invalid data\b", "Invalid data"),
    )
    found: list[str] = []
    seen: set[str] = set()
    for note in notes:
        stripped = note.strip()
        for pattern, fixed in patterns:
            match = re.match(pattern, stripped, re.I)
            if not match:
                continue
            phrase = fixed if fixed is not None else " ".join(match.group(0).split())
            key = phrase.casefold()
            if key not in seen:
                seen.add(key)
                found.append(phrase)
            break
        if len(found) >= 3:
            break
    return found


def sas_note_diagnostics(log, program=""):
    """Only inspect engine NOTE records, never echo source values or PDV dumps."""
    signals = [
        (r"invalid (?:numeric )?data\b", "SAS_INVALID_DATA", True, "检查输入格式、变量类型与隐式转换"),
        (r"invalid (?:\w+\s+)?argument to function\b", "SAS_INVALID_ARGUMENT", True,
         "函数参数无效（如 INPUT/SUBSTR/PUT 传入了含尾随空格的定长字符未用 strip()，或对已是数值的日期变量误用 INPUT/anydtdte.），请核对函数入参与变量类型"),
        (r".*\b_ERROR_\s*=\s*1\b", "SAS_DATA_STEP_ERROR", True, "检查 DATA step 的赋值、LENGTH 与 RETAIN"),
        (r"missing values were generated", "SAS_MISSING_GENERATED", False, "检查缺失值传播和分母"),
        (r"merge statement .*repeats of by values", "SAS_REPEATED_BY", False, "检查多对多连接和 BY 键"),
        (r"(?:character|numeric) values have been converted", "SAS_CONVERSION", False, "核对字符和数值类型"),
        (r".*\b(?:truncated|truncation|multiple lengths)\b", "SAS_LENGTH", False, "核对字符长度及截断"),
    ]
    notes = re.findall(r"(?im)^[ \t]*NOTE:[ \t]*([^\r\n]+)", log)
    # Some engines emit the PDV as a separate unprefixed record.
    notes.extend(re.findall(r"(?im)^(?![ \t]*NOTE:)(?=[^\n]*\b_N_\s*=\s*\d+)[^\n]*\b_ERROR_\s*=\s*1\b", log))
    safe_causes = _safe_engine_note_causes(notes)
    func_causes = [c for c in safe_causes if "argument to function" in c.casefold()]
    result = []
    for pattern, code, block, hint in signals:
        hits = sum(bool(re.match(pattern, note, re.I)) for note in notes)
        if not hits:
            continue
        item = {"code": code, "severity": "error" if block else "warning", "message": hint,
                "repair_target": "program", "occurrences": hits}
        if code == "SAS_INVALID_ARGUMENT" and func_causes:
            item["causes"] = func_causes
            item["message"] = f"{hint}（引擎 NOTE：{'；'.join(func_causes)}）"
        elif code == "SAS_DATA_STEP_ERROR" and safe_causes:
            item["causes"] = safe_causes
            item["message"] = f"{hint}（引擎 NOTE 原因：{'；'.join(safe_causes)}）"
        result.append(item)
    uninitialized = [m[1] for note in notes if (m := re.match(r"variable (\w+) is uninitialized\b", note, re.I))]
    if uninitialized:
        from .reused.sas_data_steps import unused_note_inputs
        unused = unused_note_inputs(program)
        names = sorted({v.upper() for v in uninitialized if re.fullmatch(r"[a-zA-Z_]\w{0,31}", v, re.ASCII)})[:12]
        dead = all(v.lower() in unused for v in uninitialized)
        hint = ("仅影响未保留且未再使用的赋值，请清理无用分支。" if dead else
                "核对 SET 输入、KEEP、RENAME 和变量拼写。可选变量须显式初始化，勿用常量替代源数据。")
        result.append({"code": "SAS_UNINITIALIZED", "severity": "warning" if dead else "error",
                       "variables": names, "occurrences": len(uninitialized), "repair_target": "program",
                       "message": "未初始化变量 " + "、".join(names) + "。" + hint})
        result.sort(key=lambda issue: issue["severity"] != "error")
    return result


def execute(project: Project, directory: Path, environment: dict, data_dir: Path, spec_path: Path, *, language: str) -> dict:
    cmd, name = sandbox_command(project, directory, environment, data_dir, spec_path, language=language)
    docker_ctx = resolve_docker_context()
    docker_cmd = docker_command("docker", docker_context=docker_ctx)
    exec_record = {"container_name": name, "image_id": environment["id"]}
    if docker_ctx:
        exec_record["docker_context"] = docker_ctx
    atomic_json(directory / "execution.json", exec_record)
    deadline = time.monotonic() + int(project.config["execution"]["timeout_seconds"])
    oom = None
    process = None
    timed_out = log_limit = False
    stdout_path, stderr_path = directory / "stdout.log", directory / "stderr.log"
    try:
        with stdout_path.open("w") as out, stderr_path.open("w") as err:
            process = subprocess.Popen(cmd, stdout=out, stderr=err, start_new_session=(os.name != "nt"))
            while process.poll() is None:
                timed_out = time.monotonic() >= deadline
                log_limit = sum(os.fstat(f.fileno()).st_size for f in (out, err)) > 16 * 1024 * 1024
                if timed_out or log_limit:
                    process.kill()
                    break
                try:
                    process.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    pass
            returncode = process.wait(timeout=10)
            if returncode == 137:
                try:
                    check = subprocess.run([*docker_cmd, "inspect", "--format", "{{.State.OOMKilled}}", name],
                                           capture_output=True, text=True, timeout=5)
                    if not check.returncode:
                        oom = {"true": True, "false": False}.get(check.stdout.strip())
                except (OSError, subprocess.TimeoutExpired):
                    pass
    finally:
        if process is not None and process.poll() is None:
            try:
                process.kill()
                process.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                pass
        try:
            removal = subprocess.run([*docker_cmd, "rm", "-f", name], capture_output=True, timeout=15)
            cleanup_failed = removal.returncode != 0
        except (OSError, subprocess.TimeoutExpired):
            cleanup_failed = True
    log_limit = log_limit or sum(p.stat().st_size for p in (stdout_path, stderr_path)) > 16 * 1024 * 1024
    # Keep raw logs local and only send bounded diagnostic lines back to the host.
    log_parts = []
    for path in (stdout_path, stderr_path):
        with path.open("rb") as handle:
            log_parts.append(handle.read(16 * 1024 * 1024).decode(errors="replace"))
    log = "\n".join(log_parts)
    notes = []
    critical_warnings: list[str] = []
    if language == "sas":
        # Strip ANSI prefixes before matching the engine's severity.
        log = re.sub(r"\x1b\[[0-9;]*m", "", log)
        warnings = re.findall(r"(?im)^\s*WARNING\b[^\n]*", log)
        critical_warnings = [w for w in warnings if _CRITICAL_SAS_WARNING_RE.search(w)]
        errors = re.findall(r"(?im)^\s*(?:ERROR|UNSUPPORTED)\b[^\n]*", log)
        program = directory / "program.sas"
        notes = sas_note_diagnostics(log, program.read_text() if program.is_file() else "")
        missing_files = sum(bool(re.search(r"\bfile .+? does not exist", error, re.I)) for error in errors)
        if missing_files:
            notes.insert(0, {"code": "SAS_FILE_NOT_FOUND", "occurrences": missing_files, "severity": "error", "repair_target": "program",
                             "message": "输入库请照 contract.xport_inputs 逐文件绑定，文件名区分大小写，"
                                        "SET 使用文件内成员名。WORK 表请检查上游 DATA/PROC 输出及执行顺序。"})
        for note in notes:
            destination = errors if note["severity"] == "error" else warnings
            destination.append(f"{note['code']} ({note.get('occurrences', 1)}) {note['message']}")
        if not errors and returncode not in (0, 137):
            errors.append(f"OpenSAS 非零退出（returncode={returncode}），未发现明确的错误行。")
        for pattern, code, hint in [
            ("BY variables are not properly sorted", "SAS_BY_ORDER", "各输入先按完整 BY 键及相同升降序排序。"),
            ("TRANSPOSE.*ID value", "SAS_TRANSPOSE_KEY", "检查每个 BY 组内 ID 的唯一性及是否漏了分层键，避免直接删重。"),
            ("not supported|^UNSUPPORTED", "SAS_UNSUPPORTED", "查询 tfl_reference 的 OpenSAS 支持范围并替换不兼容语法。"),
            ("unknown (?:column|variable)|columns? .*not found", "SAS_COLUMN", "核对输入列名及上游 KEEP、DROP 和 RENAME。"),
        ]:
            if any(re.search(pattern, error, re.I) for error in errors):
                notes.append({"code": code, "message": hint, "severity": "error", "repair_target": "program"})
    else:
        warnings = re.findall(r"(?m)^\[TFL_WARNING\].*$", log)
        errors = _extract_r_errors(log, returncode)
    if timed_out:
        errors.append("Docker 沙箱执行超时。")
    if log_limit:
        errors.append("Docker 沙箱日志超过 16 MiB。")
    result = {
        "status": "passed" if returncode == 0 and not errors else "failed",
        "returncode": returncode, "timeout": timed_out, "warning_count": len(warnings),
        "errors": [_redact_diagnostic(s) for s in errors[:8]],
        "warnings": [_redact_diagnostic(s) for s in warnings[:8]],
        "stdout_path": str(stdout_path), "stderr_path": str(stderr_path),
    }
    if cleanup_failed:
        result["container_cleanup_failed"] = True
    if returncode == 137:
        result["oom_killed"] = oom
        explanation = {True: "Docker 确认内存超限，先筛选并裁剪输入列，检查多对多连接。",
                       False: "Docker 未标记 OOM，请检查外部终止信号。",
                       None: "缺少容器退出证据，不能确定是否 OOM。"}[oom]
        result["errors"] = ["沙箱 SIGKILL (returncode=137)。" + explanation] + [
            message for message in result["errors"] if "returncode=137" not in message
        ]
    if notes:
        result["diagnostics"] = notes
    if critical_warnings:
        result["critical_warnings"] = [_redact_diagnostic(s) for s in critical_warnings[:8]]
    return result


def reap_interrupted(directory: Path):
    path = directory / "execution.json"
    if not path.is_file():
        return
    rec = read_json(path)
    name = rec.get("container_name", "")
    if not re.fullmatch(r"pi-tfl-[0-9a-f]{12}", name):
        raise HarnessError("RECOVERY_INVALID", "中断执行的容器名称不符合 harness 契约。")
    docker_cmd = docker_command("docker", docker_context=rec.get("docker_context"))
    try:
        check = subprocess.run([*docker_cmd, "container", "inspect", name], capture_output=True, text=True, timeout=15)
        if check.returncode == 0:
            result = subprocess.run([*docker_cmd, "rm", "-f", name], capture_output=True, timeout=15)
            if result.returncode:
                raise HarnessError("RECOVERY_CLEANUP_FAILED", "旧执行容器未能回收，请先检查 Docker。")
        elif not re.search(r"No such (?:object|container)", check.stderr, re.I):
            raise HarnessError("RECOVERY_CLEANUP_FAILED", "无法确认旧容器是否存活，请先恢复 Docker，再继续。")
    except (OSError, subprocess.TimeoutExpired) as e:
        raise HarnessError("RECOVERY_CLEANUP_FAILED", f"无法检查/回收中断容器：{e}") from e


_LAYOUT_PUNCTUATION = str.maketrans("–—−‘’“”", "---''\"\"")


def _display_cell(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = " ".join(str(value).translate(_LAYOUT_PUNCTUATION).casefold().split())
    return re.sub(r"(?<=[(\[])\s+|\s+(?=[)\]])", "", text)


def _cell_pattern(value):
    pattern = r"\s+".join(re.escape(word) for word in value.split())
    for opening, closing in ((r"\(", r"\)"), (r"\[", r"\]")):
        pattern = pattern.replace(opening, opening + r"\s*").replace(closing, r"\s*" + closing)
    return pattern


def _layout_spans(line, values, *, prefix=""):
    pattern = r"\s+".join(f"({_cell_pattern(value)})" for value in values)
    match = re.fullmatch(r"\s*" + prefix + pattern + r"\s*", line)
    if match:
        return [match.span(index) for index in range(1, len(values) + 1)]
    return None


def _layout_column_boundaries(lines, complete_rows, headers):
    """Infer the data-column boundaries in the layout character grid of one page."""
    samples = []
    for line in lines:
        if row := complete_rows.get(_display_cell(line)):
            stub, values = row
            if spans := _layout_spans(line, values, prefix=_cell_pattern(stub) + r"\s+"):
                samples.append(spans)
    if not samples:
        for line in lines[:25]:
            ns = [match.span() for match in re.finditer(r"\bn\s*=\s*\d+\b", line)]
            if len(ns) == len(headers):
                samples.append(ns)
                break
            ends = []
            position = 0
            for alternatives in headers:
                match = next((m for label in alternatives if label
                              if (m := re.search(r"(?<!\w)" + _cell_pattern(label) + r"(?!\w)", line[position:]))), None)
                if match is None:
                    break
                ends.append((position + match.start(), position + match.end()))
                position += match.end()
            if len(ends) == len(headers):
                samples.append(ends)
                break
    if not samples:
        return None
    boundaries = []
    spans_by_column = list(zip(*samples))
    for left, right in zip(spans_by_column, spans_by_column[1:]):
        left_edge = max(end for _, end in left)
        right_edge = min(start for start, _ in right)
        if left_edge <= right_edge:
            boundaries.append((left_edge + right_edge) / 2)
        else:
            left_center = median((start + end) / 2 for start, end in left)
            right_center = median((start + end) / 2 for start, end in right)
            boundaries.append((left_center + right_center) / 2)
    return boundaries


def _layout_row_end(lines, offset, cells, stub_count, boundaries):
    stub = " ".join(cell for cell in cells[:stub_count] if cell)
    data = cells[stub_count:]
    occupied = [(index, value) for index, value in enumerate(data) if value]
    values = [value for _, value in occupied]
    line = lines[offset]
    row = " ".join(filter(None, (stub, *values)))
    if _display_cell(line) == row:
        end = offset
        stub_text = stub
    elif stub and " " in stub:
        # A renderer may wrap its stub below the line carrying the data.
        spans = _layout_spans(line, values, prefix=r"(?:.*?\s{2,})") if values else None
        if values and not spans:
            return None
        stub_text = _display_cell(line[:spans[0][0]] if spans else line)
        if not stub_text or not stub.startswith(stub_text + " "):
            return None
        maximum = spans[0][0] if spans else len(line) + 100
        indent = len(line) - len(line.lstrip())
        end = offset
        partial = stub_text
        for following in range(offset + 1, len(lines)):
            continuation = lines[following].rstrip()
            if (not continuation or len(continuation) > maximum
                    or len(continuation) - len(continuation.lstrip()) > indent + 2):
                return None
            partial += " " + _display_cell(continuation)
            if partial == stub:
                end = following
                break
            if not stub.startswith(partial + " "):
                return None
        if end == offset:
            return None
    else:
        return None

    if 0 < len(values) < len(data):
        if boundaries is None:
            return None
        prefix = _cell_pattern(stub_text) + r"\s+" if stub_text else ""
        spans = _layout_spans(line, values, prefix=prefix)
        if spans is None or any(
            bisect_right(boundaries, (start + stop) / 2) != index
            for (index, _), (start, stop) in zip(occupied, spans)
        ):
            return None
    return end


def _extract_pdf_header_ns(reader, columns: list[str], stub_count: int, table=None) -> tuple[dict[str, str], dict[str, int]]:
    """Extract (N = ...) counts from R PDF page headers aligned to data columns."""
    data_cols = columns[stub_count:]
    if not data_cols:
        return {}, {}
    from .reused.sas_reports import required_header_ns
    table = table or {}
    required = sorted(i for i in required_header_ns(table) if i < len(columns))
    groups = {i: (i,) for i in required}
    for span in table.get("header_spans") or []:
        if not re.search(r"\bN\s*=", str(span.get("text")), re.I):
            continue
        start = int(span["col"])
        if start not in groups:
            continue
        groups[start] = tuple(range(start, min(len(columns), start + int(span.get("colspan", 1)))))
        for index in groups[start][1:]:
            groups.pop(index, None)
    for page in reader.pages:
        text = page.extract_text(extraction_mode="layout") or ""
        for line in text.splitlines()[:25]:
            matches = re.findall(r"\bN\s*=\s*(\d+)\b", line, re.I)
            if not matches:
                continue
            if len(matches) == len(data_cols):
                limits = dict(zip(data_cols, map(int, matches)))
            elif len(matches) == len(required):
                limits = {columns[i]: int(n) for i, n in zip(required, matches)}
            elif len(matches) == len(groups):
                limits = {columns[i]: int(n) for group, n in zip(groups.values(), matches) for i in group}
            else:
                continue
            return {col: f"(N={n})" for col, n in limits.items()}, limits
    return {}, {}


def check_display_rows(reader, data, shell, *, required_labels=(), annotation=None):
    """Match ordered display rows, allowing leading section metadata in legacy XPTs."""
    table = shell.get("table", {})
    width = table.get("column_count") or len(data)
    if width <= 0 or len(data) < width:
        raise ValueError("展示 XPT 列数少于 Shell 的展示列数。")
    from .reused.sas_reports import validate_display_row_labels

    names = list(data)[-width:]
    validate_display_row_labels(data, names, shell, required_labels=required_labels, annotation=annotation)
    stub_count = max(1, int(table.get("row_label_columns") or 1))
    rows = [tuple(_display_cell(value) for value in row) for row in zip(*(data[name] for name in names))]
    needs_alignment = any(any(row[stub_count:]) and not all(row[stub_count:]) for row in rows)
    complete_rows = {}
    headers = []
    if needs_alignment:
        for row in rows:
            stub = " ".join(value for value in row[:stub_count] if value)
            values = row[stub_count:]
            if stub and all(values):
                complete_rows[" ".join([stub, *values])] = (stub, values)
        shell_columns = table.get("columns", [])
        for index, name in enumerate(names[stub_count:], stub_count):
            heading = shell_columns[index].get("header", "") if index < len(shell_columns) else ""
            heading = re.split(r"\s*\(\s*n\s*=", heading, maxsplit=1, flags=re.I)[0]
            headers.append((_display_cell(heading), _display_cell(name)))

    def page_layouts():
        for page in reader.pages:
            layout = (page.extract_text(extraction_mode="layout") or "").translate(_LAYOUT_PUNCTUATION).casefold()
            lines = layout.splitlines()
            boundaries = _layout_column_boundaries(lines, complete_rows, headers) if needs_alignment else None
            yield lines, boundaries

    layouts = iter(page_layouts())
    lines, boundaries = [], None
    cursor = 0
    checked = 0
    for index, cells in enumerate(rows, 1):
        if not any(cells):
            continue
        while True:
            for offset in range(cursor, len(lines)):
                end = _layout_row_end(lines, offset, cells, stub_count, boundaries)
                if end is not None:
                    cursor = end + 1
                    checked += 1
                    break
            else:
                next_page = next(layouts, None)
                if next_page is None:
                    raise ValueError(f"PDF 中未按顺序在对应列找到展示 XPT 第 {index} 行，请核对展示列、行序和格式。")
                lines, boundaries = next_page
                cursor = 0
                continue
            break
    if not checked:
        raise ValueError("展示 XPT 中没有可核对的单元格。")


def _check_r_xpt_value_sanity(data: dict, display_cols: list[str], stub_count: int) -> None:
    """Reject leaked subject ID columns, negative counts, and out-of-range percentages (SAS parity)."""
    from .reused.statistical_checks import percentage_out_of_range, subject_percent_cell

    from .materials import check_hidden_columns
    check_hidden_columns(data, display_cols)
    if not display_cols or stub_count >= len(display_cols):
        return
    row_count = len(data[display_cols[0]])
    for i in range(row_count):
        labels = [data[c][i] for c in display_cols[:stub_count]]
        label = " ".join(str(value or "").strip().casefold() for value in labels)
        is_n_row = label in {"n", "number of subjects"}
        for col in display_cols[stub_count:]:
            val = str(data[col][i] if data[col][i] is not None else "").strip()
            if is_n_row and re.match(r"^-\d", val):
                raise ValueError(f"第 {i + 1} 行 {col} 计数不能为负数：{val}")
            pct = subject_percent_cell(val, labels)
            if pct:
                if int(pct[1]) < 0 or (pct[3] is not None and int(pct[3]) < 0):
                    raise ValueError(f"第 {i + 1} 行 {col} 计数/事件数不能为负数：{val}")
                if percentage_out_of_range(pct[2]):
                    raise ValueError(f"第 {i + 1} 行 {col} 百分比超出 0–100：{val}")


def check_outputs(directory: Path, task: dict, spec: dict, *, acceptance=None) -> dict:
    from pypdf import PdfReader
    import pyreadstat
    from .reused.pdf_checks import is_no_data_display, verify_pdf
    from .reused.sas_reports import validate_header_n_nonzero_arms, validate_summary_blocks_by_columns, required_header_ns
    from .reused.statistical_checks import check_statistical_relationships
    from .reused.statistical_acceptance import verify_expected_values
    from .specs import PDF_ORIENTATION, shell_for_display
    issues = []
    output = directory / "outputs"
    expected = {"pdf": output / "output.pdf", "xpt": output / "output.xpt"}
    for kind, p in expected.items():
        if p.is_symlink() or not p.is_file() or p.stat().st_size == 0:
            issues.append({"check": "OUTPUT_MISSING", "severity": "error", "message": f"缺少非空 {kind} 产物。"})
    if issues:
        return {"status": "fail", "issues": issues}
    relationships = 0
    summary_blocks = 0
    paired = {}
    column_headers = []
    statistics = {"status": "not_configured" if acceptance is None else "failed", "section_ids": []}
    if acceptance is not None:
        statistics["reference"] = acceptance.reference
    try:
        shell = {**shell_for_display(task["shell"], spec["display"]), "page_orientation": PDF_ORIENTATION}
        check = verify_pdf(expected["pdf"], shell, direct_reporter=True, language="r")
        issues.extend(check["issues"])
        if spec["display"].get("allow_all_zero"):
            for issue in issues:
                if issue["check"] == "all_zero_table":
                    issue["severity"] = "warning"
                    issue["message"] += "；当前获批规格允许全零展示。"
        reader = PdfReader(expected["pdf"])
        if not reader.pages:
            issues.append({"check": "PDF_EMPTY", "severity": "error", "message": "PDF 没有页面。"})
        if not any((p.extract_text() or "").strip() for p in reader.pages):
            issues.append({"check": "PDF_UNREADABLE", "severity": "error", "message": "无法提取 PDF 内容，首版不能验收。"})
        data, _meta = read_xport(str(expected["xpt"]), output_format="dict", disable_datetime_conversion=True)
        statistics["section_ids"].append("primary")
        rows = len(next(iter(data.values()))) if data else 0
        width = shell.get("table", {}).get("column_count") or len(data)
        display_cols = list(data)[-width:] if data else []
        stub_count = int(shell.get("table", {}).get("row_label_columns") or 1)
        _check_r_xpt_value_sanity(data, display_cols, stub_count)
        from .reused.sas_reports import (
            validate_cell_patterns, validate_no_duplicated_rows, validate_nonblank_data_columns,
            validate_programming_note_change_blocks, validate_programming_note_parameters,
        )
        validate_cell_patterns(data, display_cols, shell, direct_reporter=True)
        check_display_rows(reader, data, shell, required_labels=spec["display"].get("required_row_labels", ()), annotation=spec)
        no_data = is_no_data_display(data, display_cols)
        if not no_data:
            allow_zero = bool(spec["display"].get("allow_all_zero"))
            validate_nonblank_data_columns(data, display_cols, shell, allow_all_zero=allow_zero)
            validate_no_duplicated_rows(data, display_cols, shell, allow_all_zero=allow_zero)
            validate_programming_note_parameters(data, display_cols, shell, task.get("schemas"), allow_all_zero=allow_zero)
            validate_programming_note_change_blocks(data, display_cols, shell, allow_all_zero=allow_zero)
        if spec["display"].get("allow_all_zero") and no_data:
            issues = [issue for issue in issues if issue["check"] != "missing_programming_note_visits"]
        pdf_headers, pdf_limits = _extract_pdf_header_ns(reader, display_cols, stub_count, shell.get("table"))
        for idx in sorted(required_header_ns(shell.get("table", {}))):
            if idx >= len(display_cols) or display_cols[idx] not in pdf_limits:
                raise ValueError(f"PDF 第 {idx+1} 列缺少 Shell 要求的表头 N。")
        column_headers = [pdf_headers.get(name, "") for name in display_cols]
        if pdf_limits:
            validate_header_n_nonzero_arms(
                pdf_limits, display_cols, shell, annotation=spec,
                schemas=task.get("schemas"), allow_all_zero=bool(spec["display"].get("allow_all_zero")),
            )
        group_limits = pdf_limits if (spec["display"].get("check_subject_counts") or spec["display"].get("percentage_denominator")) else None
        from .reused.display_diagnostics import display_diagnostics
        if not no_data:
            for message in display_diagnostics(data, display_cols, shell, spec["display"], group_limits, annotation=spec,
                                               schemas=task.get("schemas")):
                issues.append({"check": "statistical_review", "severity": "warning", "message": message})
        relationships = check_statistical_relationships(data, display_cols, shell, spec["display"], group_limits=group_limits)
        summary_blocks = validate_summary_blocks_by_columns(
            data, display_cols, shell, group_limits=group_limits,
            paired_source=spec["display"].get("paired_count_source"), paired_coverage=paired,
            allow_all_zero=bool(spec["display"].get("allow_all_zero")),
        )
        if acceptance:
            totals = verify_expected_values(data, pdf_headers, acceptance.reports["primary"])
            statistics.update(status="passed" if any(totals.values()) else "variants_only", **totals)
        if rows == 0:
            issues.append({"check": "XPT_EMPTY", "severity": "error", "message": "展示数据集 XPT 没有记录。"})
    except Exception as e:
        from .diagnostics import output_issue
        from .reused.shell_parser import output_kind
        issues.append(output_issue(e, directory=directory, listing=output_kind(task["shell"]) == "Listing"))
    return {"status": "fail" if any(i["severity"] == "error" for i in issues) else "pass", "issues": issues,
            "column_headers": column_headers, "statistical_relationships_checked": relationships, "summary_blocks_checked": summary_blocks, "paired_count_checks": paired,
            "statistical_acceptance": statistics,
            "note": "自动版式/产物检查与一致性校验，不等于独立统计 QC。"}
