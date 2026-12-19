"""Cross-host PreToolUse / BeforeTool hard guardrail for tfl-agent-harness.

Enforces the same single-study confinement and read-only raw-data boundaries as
the native Pi extension and Codex Seatbelt profile across MCP-compatible coding
agents that support lifecycle hooks:

- Claude Code (`.claude/settings.json` -> `hooks.PreToolUse`)
- Antigravity (`.agents/plugins/tfl-agent-harness/hooks.json` -> `PreToolUse`)
- Kimi Code (`~/.kimi/config.toml` -> `[[hooks]] event = "PreToolUse"`)
- WorkBuddy (`.workbuddy/settings.json` -> `hooks.PreToolUse`)
- CodeBuddy (`.codebuddy/settings.json` -> `hooks.PreToolUse`)
- Cursor (`.cursor/hooks.json` -> `beforeShellExecution`, `beforeReadFile`, `preToolUse`)
- VS Code Copilot (`.github/hooks/tfl-study-guard.json` -> `hooks.preToolUse`)
- Gemini CLI (`.gemini/settings.json` -> `hooks.BeforeTool`)

Usage:
    python -m harness.host_guard --host <dialect> --study <study_root>
    python -m harness.host_guard --host kimi --auto-study
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shlex
import sys
from typing import Any

HARNESS_ROOT = Path(__file__).resolve().parents[1]

TFL_MCP_TOOLS = frozenset({
    "tfl_project",
    "tfl_preprocess",
    "tfl_task",
    "tfl_reference",
    "tfl_confirm_shell_annotation",
    "tfl_draft_mode",
    "tfl_draft_batch",
    "tfl_submit_batch",
    "tfl_submit_r",
    "tfl_submit_sas",
    "tfl_revalidate",
    "tfl_status",
    "tfl_merge_pdf",
    "tfl_finalize",
    "tfl_compare",
    "tfl_compare_pdf",
    "tfl_ars",
})

SAFE_NON_FS_TOOLS = frozenset({
    "skill",
    "todowrite",
    "todoread",
    "settodolist",
    "task",
    "taskcreate",
    "taskupdate",
    "tasklist",
    "taskget",
    "askuserquestion",
    "ask_question",
    "update_focus",
    "update_steps",
    "enterplanmode",
    "exitplanmode",
    "think",
    "mcp_list_resources",
    "list_resources",
    "read_resource",
})

READ_TOOLS = frozenset({
    "read",
    "read_file",
    "readfile",
    "readmediafile",
    "read_media_file",
    "read_many_files",
    "get_file_contents",
    "view_file",
    "view_file_outline",
    "view_code_item",
    "notebookread",
    "notebook_read",
    "grep",
    "grep_search",
    "search_file_content",
    "find",
    "find_by_name",
    "glob",
    "ls",
    "list_dir",
    "list_directory",
    "listfiles",
    "list_files",
    "file_search",
    "ripgrep",
    "before_read_file",
})

WRITE_TOOLS = frozenset({
    "write",
    "write_file",
    "writefile",
    "write_to_file",
    "edit",
    "edit_file",
    "multiedit",
    "multi_edit",
    "notebookedit",
    "notebook_edit",
    "replace",
    "replace_file_content",
    "multi_replace_file_content",
    "replace_string_in_file",
    "multi_replace_string_in_file",
    "strreplacefile",
    "str_replace_file",
    "str_replace",
    "str_replace_editor",
    "create_file",
    "delete",
    "delete_file",
    "apply_patch",
    "insert_edit_into_file",
    "patch_file",
})

SHELL_TOOLS = frozenset({
    "bash",
    "shell",
    "sh",
    "run_command",
    "run_shell_command",
    "execute_command",
    "run_in_terminal",
    "run_terminal_cmd",
    "run_terminal_command",
    "terminal",
    "command",
    "exec",
    "cmd",
    "powershell",
    "before_shell_execution",
})

PROTECTED_WRITE_SEGMENTS = frozenset({
    "data",
    "define",
    "shell",
    "tracker",
    "output",
    ".tfl",
    ".agents",
    ".claude",
    ".codex",
    ".dsh",
    ".kimi",
    ".cursor",
    ".vscode",
    ".github",
    ".gemini",
    ".workbuddy",
    ".codebuddy",
    ".opencode",
    "tfl-project.json",
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
    "CODEBUDDY.md",
    ".mcp.json",
    "opencode.json",
})

_DIRECT_BYPASS_RE = re.compile(
    r"(?:"
    r"\b(?:docker|podman|opensas|Rscript)\b"
    r"|harness\.(?:cli|service|mcp_server|review|runner|host_guard)\b"
    r"|harness/(?:cli|service|mcp_server|review|runner|host_guard)\.py\b"
    r"|\btfl-agent-harness\b"
    r"|\bextend_attempts\.py\b"
    r"|\bapprove[-_]spec\b"
    r"|\bpyreadstat\b"
    r"|\bhaven::read_xpt\b"
    r"|\bread_xpt\b"
    r"|\bsas7bdat\b"
    r"|\bstate\.sqlite\b"
    r")",
    re.I,
)

_PARENT_ESCAPE_RE = re.compile(r"(?:^|[\s\"'=/:;,(\[])\.\.(?:/|\\|[\s\"';|&)\]]|$)")
_PROTECTED_TFL_TOKEN_RE = re.compile(
    r"(?:^|[\s\"'=/:;,(\[])(?:\./)?\.tfl(?:/|\\|[\s\"';|&)\]]|$)"
)
_PROTECTED_DATA_DIR_RE = re.compile(
    r"(?:^|[\s\"'=/:;,(\[])(?:\./)?data(?:/|\\)"
    r"|\b(?:ls|find|tree|du|stat|cd|cat|head|tail|less|more|file|strings|hexdump|xxd|cp|mv|rm|chmod|chown|tar|zip)\b[^\n;|&]*?(?:^|[\s\"'=])(?:\./)?data(?:[\s\"';|&)]|$)"
    r"|\b(?:listdir|scandir|walk|Path|open|glob|rglob|iglob|chdir)\s*\(\s*['\"](?:\./)?data['\"]"
)
_SHELL_MUTATION_RE = re.compile(
    r"(?:>>?|\b(?:rm|mv|cp|chmod|chown|ln|tee|touch|mkdir|truncate|unlink)\b|\bsed\s+-i\b|\bperl\s+-i\b)"
)
_SAFE_ABS_BIN_PREFIXES = (
    "/dev/null",
    "/bin/",
    "/usr/bin/",
    "/usr/local/bin/",
    "/opt/homebrew/bin/",
    "/sbin/",
    "/usr/sbin/",
)
_BENIGN_CAT_HEREDOC_PATTERNS = (
    re.compile(
        r"^\s*(?:cat|tee)\s+<<-?\s*['\"]?([A-Za-z0-9_]+)['\"]?\s*>>?\s*(\S+)\s*\n.*?\n\s*\1\s*$",
        re.S,
    ),
    re.compile(
        r"^\s*(?:cat|tee)\s+>>?\s*(\S+)\s+<<-?\s*['\"]?([A-Za-z0-9_]+)['\"]?\s*\n.*?\n\s*\2\s*$",
        re.S,
    ),
)


@dataclass(frozen=True)
class GuardDecision:
    allowed: bool
    reason: str = ""


def _safe_realpath(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return Path(os.path.abspath(str(path)))


def _is_inside(target: Path, parent: Path) -> bool:
    t = _safe_realpath(target)
    p = _safe_realpath(parent)
    return t == p or p in t.parents


def _configured_data_dir(study_root: Path) -> Path | None:
    cfg_path = study_root / "tfl-project.json"
    if not cfg_path.is_file():
        return None
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        raw = (cfg.get("paths") or {}).get("data")
        if isinstance(raw, str) and raw.strip():
            p = Path(raw).expanduser()
            return _safe_realpath(p if p.is_absolute() else study_root / p)
    except (OSError, ValueError):
        return None
    return None


def _protected_read_dirs(study_root: Path) -> list[Path]:
    dirs = [_safe_realpath(study_root / "data"), _safe_realpath(study_root / ".tfl")]
    configured = _configured_data_dir(study_root)
    if configured and configured not in dirs and configured != _safe_realpath(study_root):
        dirs.append(configured)
    return dirs


def _allowed_draft_dirs(study_root: Path) -> list[Path]:
    return [
        _safe_realpath(study_root / "work" / "R"),
        _safe_realpath(study_root / "work" / "SAS"),
    ]


def _allowed_harness_read_dirs() -> list[Path]:
    return [
        _safe_realpath(HARNESS_ROOT / "skills" / "tfl-workflow"),
        _safe_realpath(HARNESS_ROOT / "references"),
    ]


def _strip_mcp_tool_name(tool_name: str) -> str:
    raw = (tool_name or "").strip()
    if not raw:
        return ""
    for sep in ("__", ":", "/"):
        if sep in raw:
            tail = raw.rsplit(sep, 1)[-1]
            if tail:
                raw = tail
    if raw.startswith("mcp_"):
        # Handle Gemini CLI mcp_<server>_<tool> prefix
        for known in TFL_MCP_TOOLS:
            if raw == known or raw.endswith("_" + known):
                return known
    if raw.startswith("tools."):
        raw = raw.rsplit(".", 1)[-1]
    return raw


def _is_tfl_mcp_tool(tool_name: str) -> bool:
    bare = _strip_mcp_tool_name(tool_name).lower()
    return bare in TFL_MCP_TOOLS


def _normalize_tool_name(tool_name: str) -> str:
    name = _strip_mcp_tool_name(tool_name).strip()
    # Convert CamelCase to snake_case for matching
    snake = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()
    return snake


def _has_symlink_or_hardlink(target: Path, study_root: Path) -> bool:
    """Reject symlinks and hard-linked aliases inside the study root (mirrors Pi guard)."""
    root_abs = _safe_realpath(study_root)
    raw_target = Path(os.path.abspath(str(target)))
    # Normalize prefix if study_root sits under a symlinked OS path (e.g. /var -> /private/var)
    try:
        rel = raw_target.relative_to(Path(os.path.abspath(str(study_root))))
    except ValueError:
        try:
            rel = raw_target.relative_to(root_abs)
        except ValueError:
            return True
    cur = root_abs
    for part in rel.parts:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            continue
        except OSError:
            return True
        if os.path.islink(cur):
            return True
        if os.path.isfile(cur) and st.st_nlink > 1:
            return True
    return False


def _extract_paths(tool_input: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    scalar_keys = (
        "file_path",
        "filePath",
        "path",
        "Path",
        "AbsolutePath",
        "TargetFile",
        "DirectoryPath",
        "SearchPath",
        "SearchDirectory",
        "dir_path",
        "dirPath",
        "directory",
        "target_file",
        "filename",
    )
    for key in scalar_keys:
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            paths.append(val.strip())
    list_keys = ("paths", "files", "file_paths", "targets")
    for key in list_keys:
        val = tool_input.get(key)
        if isinstance(val, list):
            for item in val:
                if isinstance(item, str) and item.strip():
                    paths.append(item.strip())
    # apply_patch style unified patch text
    patch_text = tool_input.get("patch") or tool_input.get("input") or tool_input.get("diff")
    if isinstance(patch_text, str):
        for m in re.finditer(r"^\*\*\*\s+(?:Add|Update|Delete)\s+File:\s*(.+?)\s*$", patch_text, re.M):
            paths.append(m.group(1).strip())
        for m in re.finditer(r"^\+\+\+\s+(?:b/)?(.+?)\s*$", patch_text, re.M):
            cand = m.group(1).strip()
            if cand and cand != "/dev/null":
                paths.append(cand)
    return paths


def _resolve_against(raw: str, base_dir: Path) -> Path:
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = base_dir / p
    return _safe_realpath(p)


def _check_read_path(raw: str, base_dir: Path, study_root: Path) -> GuardDecision:
    if _PARENT_ESCAPE_RE.search(raw):
        target = _resolve_against(raw, base_dir)
    else:
        target = _resolve_against(raw, base_dir)
    if _is_inside(target, study_root):
        for protected in _protected_read_dirs(study_root):
            if _is_inside(target, protected):
                return GuardDecision(
                    False,
                    "禁止直接读取原始数据集目录（data/）或内部状态目录（.tfl/）；请使用 tfl_task 与 tfl_status MCP 工具获取合规元数据。",
                )
        return GuardDecision(True)
    if any(_is_inside(target, allowed) for allowed in _allowed_harness_read_dirs()):
        return GuardDecision(True)
    return GuardDecision(
        False,
        f"严格单研究隔离：禁止读取当前研究目录（{study_root}）之外的路径（目标：{raw}）。",
    )


def _check_write_path(raw: str, base_dir: Path, study_root: Path) -> GuardDecision:
    p = Path(raw).expanduser()
    raw_abs = p if p.is_absolute() else (base_dir / p)
    target = _safe_realpath(raw_abs)
    draft_dirs = _allowed_draft_dirs(study_root)
    # Must be strictly inside work/R/ or work/SAS/ (not the directory itself)
    in_draft = any(d in target.parents for d in draft_dirs)
    if not in_draft:
        return GuardDecision(
            False,
            "研究输入、内部状态（.tfl/）、宿主配置与发布目录只读；代码草稿仅允许写入 work/R/ 或 work/SAS/。",
        )
    if _has_symlink_or_hardlink(raw_abs, study_root):
        return GuardDecision(False, "草稿路径包含符号链接或硬链接，请使用普通独立文件。")
    return GuardDecision(True)


def _extract_benign_draft_heredoc_target(command: str, base_dir: Path, study_root: Path) -> Path | None:
    """If ``command`` is purely ``cat/tee <<'EOF' > work/(R|SAS)/file``, return its target path."""
    target_raw = ""
    for idx, pat in enumerate(_BENIGN_CAT_HEREDOC_PATTERNS):
        m = pat.match(command)
        if m:
            target_raw = (m.group(2) if idx == 0 else m.group(1)).strip().strip("'\"")
            break
    if not target_raw:
        return None
    decision = _check_write_path(target_raw, base_dir, study_root)
    return _resolve_against(target_raw, base_dir) if decision.allowed else None


def _check_shell_command(command: str, base_dir: Path, study_root: Path) -> GuardDecision:
    if not _is_inside(base_dir, study_root):
        return GuardDecision(
            False,
            f"严格单研究隔离：禁止在当前研究目录（{study_root}）之外执行命令（cwd={base_dir}）。",
        )
    text = command.strip()
    if not text:
        return GuardDecision(True)

    # Pure heredoc literal file write strictly targeting work/R or work/SAS is safe
    if _extract_benign_draft_heredoc_target(text, base_dir, study_root) is not None:
        return GuardDecision(True)

    if _DIRECT_BYPASS_RE.search(text):
        return GuardDecision(
            False,
            "禁止在终端直接调用 Docker、Rscript、OpenSAS 或 harness 内部 CLI/原始 ADaM 读取库；所有执行与校验必须通过 tfl_* MCP 工具完成。",
        )

    if _PARENT_ESCAPE_RE.search(text):
        return GuardDecision(
            False,
            "严格单研究隔离：禁止在终端命令中使用 '..' 越出当前研究目录。",
        )

    if _PROTECTED_TFL_TOKEN_RE.search(text) or _PROTECTED_DATA_DIR_RE.search(text):
        return GuardDecision(
            False,
            "禁止在终端直接访问原始数据集目录（data/）或内部状态目录（.tfl/）；请使用 tfl_task 与 tfl_status MCP 工具。",
        )

    # Check custom configured data directory name/path if non-default
    configured_data = _configured_data_dir(study_root)
    if configured_data and configured_data != _safe_realpath(study_root / "data"):
        if str(configured_data) in text or configured_data.name in re.findall(r"[A-Za-z0-9._-]+", text):
            rel = None
            try:
                rel = str(configured_data.relative_to(study_root))
            except ValueError:
                rel = str(configured_data)
            if rel and rel in text:
                return GuardDecision(
                    False,
                    f"禁止在终端直接访问受保护的数据目录（{rel}）；请使用 tfl_* MCP 工具。",
                )

    # Inspect explicit absolute or home paths mentioned in shell command
    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split()

    study_resolved = _safe_realpath(study_root)
    protected_reads = _protected_read_dirs(study_root)
    draft_dirs = _allowed_draft_dirs(study_root)
    has_mutation = bool(_SHELL_MUTATION_RE.search(text))

    for tok in tokens:
        clean = tok.strip("\"'()[]{};,|&")
        if not clean:
            continue
        # Strip redirection prefix like >work/R/a.R or 2>/dev/null
        clean = re.sub(r"^[0-9]*>>?", "", clean)
        if not clean:
            continue
        if clean.startswith("~/"):
            resolved = _safe_realpath(Path(clean).expanduser())
            if not _is_inside(resolved, study_resolved):
                return GuardDecision(
                    False,
                    f"严格单研究隔离：禁止在终端访问研究目录之外的主目录路径（{clean}）。",
                )
        elif clean.startswith("/"):
            if any(clean == p or clean.startswith(p) for p in _SAFE_ABS_BIN_PREFIXES):
                continue
            resolved = _safe_realpath(Path(clean))
            if any(_is_inside(resolved, p) for p in protected_reads):
                return GuardDecision(
                    False,
                    f"禁止直接访问受保护目录（{clean}）；请使用 tfl_* MCP 工具。",
                )
            if not _is_inside(resolved, study_resolved):
                # Allow reading the harness python binary itself ONLY if not bypassing MCP (already checked above)
                if not any(_is_inside(resolved, d) for d in _allowed_harness_read_dirs()):
                    return GuardDecision(
                        False,
                        f"严格单研究隔离：禁止在终端访问当前研究目录之外的绝对路径（{clean}）。",
                    )

        if has_mutation:
            # Block mutations targeting protected directories/files inside the study
            top = clean.lstrip("./").split("/", 1)[0]
            if top in PROTECTED_WRITE_SEGMENTS:
                return GuardDecision(
                    False,
                    f"禁止在终端修改受保护的输入、状态、输出或宿主配置路径（{clean}）；草稿仅限 work/R/ 与 work/SAS/。",
                )
            if "/" in clean or clean.startswith("."):
                cand = _resolve_against(clean, base_dir)
                if _is_inside(cand, study_resolved) and not any(d in cand.parents or cand == d for d in draft_dirs):
                    # Allow read-only command flags/args like check_permissions.py, only block redirections or rm/mv targets
                    if tok.startswith((">", ">>")) or re.search(
                        rf"\b(?:rm|mv|cp|chmod|chown|ln|tee|touch|truncate|sed\s+-i|perl\s+-i)\b[^\n;]*{re.escape(clean)}",
                        text,
                    ):
                        return GuardDecision(
                            False,
                            f"禁止在终端写入或修改草稿目录之外的路径（{clean}）；草稿仅限 work/R/ 与 work/SAS/。",
                        )

    return GuardDecision(True)


def evaluate_tool_call(
    study_root: Path,
    tool_name: str,
    tool_input: dict[str, Any] | None,
    *,
    cwd: Path | None = None,
) -> GuardDecision:
    study = _safe_realpath(study_root)
    base_dir = _safe_realpath(cwd) if cwd is not None else study
    args = tool_input if isinstance(tool_input, dict) else {}

    if _is_tfl_mcp_tool(tool_name):
        return GuardDecision(True)

    norm = _normalize_tool_name(tool_name)
    if not norm or norm in SAFE_NON_FS_TOOLS or norm.startswith("browser_"):
        return GuardDecision(True)

    if norm in READ_TOOLS:
        paths = _extract_paths(args)
        if not paths:
            # Check glob/pattern for explicit traversal or protected dirs
            pat = str(args.get("pattern") or args.get("glob") or args.get("Query") or "")
            if _PARENT_ESCAPE_RE.search(pat) or _PROTECTED_TFL_TOKEN_RE.search(pat) or _PROTECTED_DATA_DIR_RE.search(pat):
                return GuardDecision(
                    False,
                    "禁止通过通配符或搜索模式越出研究目录或访问 data/、.tfl/。",
                )
            return _check_read_path(".", base_dir, study)
        for p in paths:
            res = _check_read_path(p, base_dir, study)
            if not res.allowed:
                return res
        return GuardDecision(True)

    if norm in WRITE_TOOLS:
        paths = _extract_paths(args)
        if not paths:
            return GuardDecision(
                False,
                "写入类工具未提供明确目标路径；草稿仅允许写入 work/R/ 或 work/SAS/。",
            )
        for p in paths:
            res = _check_write_path(p, base_dir, study)
            if not res.allowed:
                return res
        return GuardDecision(True)

    if norm in SHELL_TOOLS:
        cmd = str(
            args.get("command")
            or args.get("CommandLine")
            or args.get("cmd")
            or args.get("script")
            or args.get("input")
            or ""
        )
        shell_cwd_raw = args.get("cwd") or args.get("Cwd") or args.get("workdir") or args.get("working_directory")
        shell_base = _resolve_against(str(shell_cwd_raw), base_dir) if isinstance(shell_cwd_raw, str) and shell_cwd_raw.strip() else base_dir
        return _check_shell_command(cmd, shell_base, study)

    # Unknown non-TFL tool: inspect any explicit path arguments defensively
    for p in _extract_paths(args):
        res = _check_read_path(p, base_dir, study)
        if not res.allowed:
            return res
    return GuardDecision(True)


def _extract_event(payload: dict[str, Any], host: str) -> tuple[str, dict[str, Any], Path | None]:
    cwd_raw = payload.get("cwd") or payload.get("workingDirectory")
    if not cwd_raw and isinstance(payload.get("workspacePaths"), list) and payload["workspacePaths"]:
        cwd_raw = payload["workspacePaths"][0]
    if not cwd_raw and isinstance(payload.get("workspace_roots"), list) and payload["workspace_roots"]:
        cwd_raw = payload["workspace_roots"][0]
    cwd = Path(str(cwd_raw)).expanduser() if isinstance(cwd_raw, str) and cwd_raw.strip() else None

    # Antigravity protojson format: {"toolCall": {"name": ..., "args": {...}}, ...}
    if isinstance(payload.get("toolCall"), dict):
        tc = payload["toolCall"]
        name = str(tc.get("name") or "")
        args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        return name, args, cwd

    event_name = str(payload.get("hook_event_name") or payload.get("hookEventName") or "").strip()
    if event_name == "beforeShellExecution" or (host == "cursor" and "command" in payload and "tool_name" not in payload):
        return "before_shell_execution", {"command": payload.get("command", ""), "cwd": payload.get("cwd")}, cwd
    if event_name == "beforeReadFile" or (host == "cursor" and "file_path" in payload and "tool_name" not in payload):
        return "before_read_file", {"file_path": payload.get("file_path") or payload.get("path") or ""}, cwd

    name = str(payload.get("tool_name") or payload.get("toolName") or payload.get("tool") or "")
    raw_args = (
        payload.get("tool_input")
        if payload.get("tool_input") is not None
        else payload.get("toolInput")
        if payload.get("toolInput") is not None
        else payload.get("toolArgs")
        if payload.get("toolArgs") is not None
        else payload.get("args")
        if payload.get("args") is not None
        else payload.get("arguments")
    )
    if isinstance(raw_args, str):
        try:
            raw_args = json.loads(raw_args)
        except ValueError:
            raw_args = {"input": raw_args}
    args = raw_args if isinstance(raw_args, dict) else {}
    return name, args, cwd


def _discover_auto_study(cwd: Path | None) -> Path | None:
    start = _safe_realpath(cwd or Path.cwd())
    cur = start
    while True:
        for marker in (
            cur / ".kimi-code" / "tfl-study-guard.json",
            cur / ".kimi" / "tfl-study-guard.json",
        ):
            if marker.is_file():
                try:
                    data = json.loads(marker.read_text(encoding="utf-8"))
                    sr = data.get("study_root")
                    if isinstance(sr, str) and sr.strip():
                        return _safe_realpath(Path(sr))
                except (OSError, ValueError):
                    pass
                return cur
        if (cur / "tfl-project.json").is_file():
            return cur
        if cur.parent == cur:
            return None
        cur = cur.parent


def format_hook_response(host: str, decision: GuardDecision) -> tuple[int, str, str]:
    """Return ``(exit_code, stdout_text, stderr_text)`` matching the host's native hook contract."""
    dialect = host.lower()
    if dialect == "antigravity":
        if decision.allowed:
            return 0, json.dumps({"decision": "allow"}, ensure_ascii=False) + "\n", ""
        return 0, json.dumps({"decision": "deny", "reason": decision.reason}, ensure_ascii=False) + "\n", ""

    if dialect == "cursor":
        if decision.allowed:
            return 0, json.dumps({"permission": "allow"}, ensure_ascii=False) + "\n", ""
        out = {
            "permission": "deny",
            "user_message": decision.reason,
            "agent_message": decision.reason,
        }
        return 0, json.dumps(out, ensure_ascii=False) + "\n", ""

    if dialect == "vscode-copilot":
        if decision.allowed:
            return 0, json.dumps({"permissionDecision": "allow"}, ensure_ascii=False) + "\n", ""
        out = {
            "permissionDecision": "deny",
            "permissionDecisionReason": decision.reason,
        }
        return 0, json.dumps(out, ensure_ascii=False) + "\n", ""

    if dialect == "gemini-cli":
        if decision.allowed:
            return 0, json.dumps({"decision": "allow"}, ensure_ascii=False) + "\n", ""
        out = {"decision": "deny", "reason": decision.reason}
        return 0, json.dumps(out, ensure_ascii=False) + "\n", ""

    if dialect == "kimi":
        if decision.allowed:
            return 0, "", ""
        # Exit code 2 + stderr reason is the native block contract in both Kimi Code v2.x and legacy kimi-cli v1.x.
        return 2, "", decision.reason + "\n"

    # claude-code, workbuddy, codebuddy (all support hookSpecificOutput.permissionDecision)
    if decision.allowed:
        return 0, "", ""
    out = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": decision.reason,
        }
    }
    return 0, json.dumps(out, ensure_ascii=False) + "\n", ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host",
        required=True,
        choices=(
            "claude-code",
            "antigravity",
            "kimi",
            "workbuddy",
            "codebuddy",
            "cursor",
            "vscode-copilot",
            "gemini-cli",
        ),
        help="Target host hook dialect",
    )
    parser.add_argument("--study", help="Locked study directory root")
    parser.add_argument(
        "--auto-study",
        action="store_true",
        help="Auto-detect TFL study from hook cwd; allow silently outside TFL studies",
    )
    args = parser.parse_args(argv)

    raw_stdin = sys.stdin.read().strip()
    if not raw_stdin:
        code, out, err = format_hook_response(args.host, GuardDecision(True))
        if out:
            sys.stdout.write(out)
        if err:
            sys.stderr.write(err)
        return code

    try:
        payload = json.loads(raw_stdin)
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    tool_name, tool_input, cwd = _extract_event(payload, args.host)

    study_root: Path | None
    if args.study:
        study_root = _safe_realpath(Path(args.study).expanduser())
    elif args.auto_study:
        study_root = _discover_auto_study(cwd)
    else:
        study_root = None

    if study_root is None:
        decision = GuardDecision(True)
    else:
        decision = evaluate_tool_call(study_root, tool_name, tool_input, cwd=cwd)

    code, out, err = format_hook_response(args.host, decision)
    if out:
        sys.stdout.write(out)
    if err:
        sys.stderr.write(err)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
