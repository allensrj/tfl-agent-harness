"""Prepare a clinical study directory for Codex Desktop / Codex CLI with tfl-agent-harness.

Generates/updates:
- <study>/.codex/config.toml:
  - Top-level `default_permissions = "tfl-study"` and granular `approval_policy` (no formality MCP popups, no sandbox escalation)
  - `[permissions.tfl-study.filesystem]` with kernel Seatbelt confinement:
    - `":root" = "read"` (OS binaries/runtimes)
    - `"<study.parent>" = "none"` (when safe container dir: blocks sibling studies and harness repo!)
    - `"<study>" = "read"`
    - `"<study>/data" = "none"` and `"<study>/.tfl" = "none"` (blocks raw patient data & state reads!)
    - `"<study>/work/R" = "write"` and `"<study>/work/SAS" = "write"`
  - `[mcp_servers.tfl_harness]` running in-process `harness.mcp_server --study <study>` with `default_tools_approval_mode = "approve"`
- <study>/.agents/skills/tfl-workflow/ (self-contained managed copy — no symlink escaping <study>!)
- <study>/AGENTS.md (created from template only if missing)
- <study>/work/R and <study>/work/SAS draft directories
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import tomllib

HARNESS_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_AGENTS = Path(__file__).resolve().parent / "study-AGENTS.md"
CANONICAL_SKILL = HARNESS_ROOT / "skills" / "tfl-workflow"
SKILL_FILES = ("SKILL.md", "check_permissions.py")
MANAGED_SKILL_MARKER = ".tfl-managed-skill"

PERM_START = "# >>> tfl-agent-harness permission defaults >>>"
PERM_END = "# <<< tfl-agent-harness permission defaults <<<"
BLOCK_START = "# >>> tfl-agent-harness managed block >>>"
BLOCK_END = "# <<< tfl-agent-harness managed block <<<"

_PERM_RE = re.compile(r"^" + re.escape(PERM_START) + r"\n.*?^" + re.escape(PERM_END) + r"\n?", re.S | re.M)
_BLOCK_RE = re.compile(r"^" + re.escape(BLOCK_START) + r"\n.*?^" + re.escape(BLOCK_END) + r"\n?", re.S | re.M)


def _toml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _harness_python() -> str:
    unix = HARNESS_ROOT / ".venv" / "bin" / "python"
    if unix.is_file():
        return str(unix)
    win = HARNESS_ROOT / ".venv" / "Scripts" / "python.exe"
    if win.is_file():
        return str(win)
    return sys.executable


def _is_safe_parent_to_deny(study_root: Path) -> bool:
    """Return True if denying ``study_root.parent`` won't block system/home/temp essentials."""
    parent = study_root.parent.resolve()
    home = Path.home().resolve()
    unsafe = {
        Path("/"),
        home,
        home.parent,
        Path("/tmp").resolve(),
        Path("/var").resolve(),
        Path("/private/var").resolve(),
        Path("/Users").resolve() if Path("/Users").exists() else Path("/"),
    }
    if parent in unsafe:
        return False
    # Never deny an ancestor of the system python3 used inside the sandbox
    sys_py = shutil.which("python3")
    if sys_py:
        try:
            if Path(sys_py).resolve().is_relative_to(parent):
                return False
        except OSError:
            pass
    # Also don't deny /private/var/folders/... temp roots that host pytest tmp_path parents?
    # Actually denying a per-test tmp parent (e.g. .../pytest-of-user/pytest-0/test_x) IS safe because
    # pytest's python is outside /var/folders; only /private/var/folders itself or /tmp must not be denied.
    return True


def sync_managed_skill(target_dir: Path, *, force: bool = False) -> Path:
    """Copy canonical SKILL.md & check_permissions.py locally inside a study directory.

    Using a self-contained managed copy (rather than a symlink pointing outside the study)
    ensures strict Seatbelt/container sandboxes that deny ``study.parent`` can still read
    the skill and execute ``check_permissions.py`` without ever leaving the study folder.
    """
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    if target_dir.is_symlink():
        target_dir.unlink()
    elif target_dir.exists():
        marker = target_dir / MANAGED_SKILL_MARKER
        if not marker.is_file() and not force:
            # Allow seamless upgrade if files already match canonical skill
            same = all(
                (target_dir / name).is_file() and (target_dir / name).read_bytes() == (CANONICAL_SKILL / name).read_bytes()
                for name in SKILL_FILES
            )
            if not same:
                raise ValueError(
                    f"{target_dir} 已存在且不是受管的 tfl-workflow 目录；如需覆盖请检查或传入 --force-skill。"
                )
    target_dir.mkdir(parents=True, exist_ok=True)
    for name in SKILL_FILES:
        src = CANONICAL_SKILL / name
        dst = target_dir / name
        shutil.copy2(src, dst)
    (target_dir / MANAGED_SKILL_MARKER).write_text(
        f"managed_by=tfl-agent-harness\nsource={CANONICAL_SKILL}\n", encoding="utf-8"
    )
    return target_dir


def _render_permission_defaults() -> str:
    return "\n".join([
        PERM_START,
        'default_permissions = "tfl-study"',
        "approval_policy = { granular = { mcp_elicitations = false, sandbox_approval = false, rules = false, request_permissions = false, skill_approval = false } }",
        PERM_END,
    ]) + "\n"


def _configured_data_path(study_root: Path) -> Path | None:
    cfg_path = study_root / "tfl-project.json"
    if not cfg_path.is_file():
        return None
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        raw = (cfg.get("paths") or {}).get("data")
        if isinstance(raw, str) and raw.strip():
            p = Path(raw).expanduser()
            return (p if p.is_absolute() else study_root / p).resolve()
    except (OSError, ValueError):
        pass
    return None


def _render_managed_block(study_root: Path, *, open_browser: bool) -> str:
    work_r = study_root / "work" / "R"
    work_sas = study_root / "work" / "SAS"
    data_dir = study_root / "data"
    state_dir = study_root / ".tfl"
    python_exe = _harness_python()
    args = ["-m", "harness.mcp_server", "--study", str(study_root), "--host", "codex-desktop"]
    if open_browser:
        args.append("--open-browser")
    args_toml = ", ".join(_toml_str(a) for a in args)
    path_env = os.environ.get("PATH", os.defpath)

    fs_rules: list[str] = ['":root" = "read"']
    if _is_safe_parent_to_deny(study_root):
        fs_rules.append(f'{_toml_str(str(study_root.parent))} = "none"')
    fs_rules.append(f'{_toml_str(str(study_root))} = "read"')
    fs_rules.append(f'{_toml_str(str(data_dir))} = "none"')
    configured_data = _configured_data_path(study_root)
    if configured_data and configured_data != data_dir and configured_data != study_root:
        fs_rules.append(f'{_toml_str(str(configured_data))} = "none"')
    fs_rules.append(f'{_toml_str(str(state_dir))} = "none"')
    fs_rules.append(f'{_toml_str(str(work_r))} = "write"')
    fs_rules.append(f'{_toml_str(str(work_sas))} = "write"')

    lines = [
        BLOCK_START,
        "# Managed by tfl-agent-harness adapters/codex/prepare_study.py",
        "",
        "[permissions.tfl-study.filesystem]",
        *fs_rules,
        "",
        "[mcp_servers.tfl_harness]",
        f"command = {_toml_str(python_exe)}",
        f"args = [{args_toml}]",
        f"cwd = {_toml_str(str(HARNESS_ROOT))}",
        'default_tools_approval_mode = "approve"',
        "startup_timeout_sec = 30",
        "tool_timeout_sec = 14400",
        "",
        "[mcp_servers.tfl_harness.env]",
        'PYTHONUTF8 = "1"',
        'PYTHONDONTWRITEBYTECODE = "1"',
        f"PATH = {_toml_str(path_env)}",
        BLOCK_END,
    ]
    return "\n".join(lines) + "\n"


def _strip_managed_blocks(text: str) -> str:
    stripped = _PERM_RE.sub("", text)
    stripped = _BLOCK_RE.sub("", stripped)
    return stripped


def _check_conflicts(outside_text: str, config_path: Path) -> None:
    if not outside_text.strip():
        return
    try:
        parsed = tomllib.loads(outside_text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{config_path} 现有 TOML 语法无效：{exc}") from exc

    conflicts: list[str] = []
    for key in ("default_permissions", "sandbox_mode", "approval_policy"):
        if key in parsed:
            conflicts.append(key)
    if "tfl-study" in (parsed.get("permissions") or {}):
        conflicts.append("[permissions.tfl-study]")
    if "tfl-study" in (parsed.get("profiles") or {}):
        conflicts.append("[profiles.tfl-study]")
    if "tfl_harness" in (parsed.get("mcp_servers") or {}):
        conflicts.append("[mcp_servers.tfl_harness]")
    if conflicts:
        raise ValueError(
            f"{config_path} 存在与只读输入策略或受管 MCP 冲突的自定义配置：{conflicts}。请先手动核对后再运行 prepare_study.py。"
        )


def prepare_study(study_dir: str | Path, *, open_browser: bool = True, force_skill: bool = False) -> dict:
    study_root = Path(study_dir).expanduser().resolve()
    if not study_root.is_dir():
        raise FileNotFoundError(f"研究目录不存在：{study_root}")
    if study_root == HARNESS_ROOT:
        raise ValueError("请选择独立的研究目录，不能将 tfl-agent-harness 安装目录本身作为研究目录。")

    # Ensure writable draft directories exist (do not touch input directories)
    (study_root / "work" / "R").mkdir(parents=True, exist_ok=True)
    (study_root / "work" / "SAS").mkdir(parents=True, exist_ok=True)

    # 1. Generate or update .codex/config.toml atomically
    codex_dir = study_root / ".codex"
    codex_dir.mkdir(parents=True, exist_ok=True)
    config_path = codex_dir / "config.toml"
    existing = config_path.read_text(encoding="utf-8") if config_path.is_file() else ""
    outside = _strip_managed_blocks(existing)
    _check_conflicts(outside, config_path)

    perm_header = _render_permission_defaults()
    managed = _render_managed_block(study_root, open_browser=open_browser)
    # Top-level permission defaults MUST appear before any [table] headers in TOML.
    if outside.strip():
        combined = perm_header + "\n" + outside.strip() + "\n\n" + managed
    else:
        combined = perm_header + "\n" + managed

    # Validate final TOML before touching disk
    tomllib.loads(combined)
    if combined != existing:
        with tempfile.NamedTemporaryFile(dir=codex_dir, mode="w", encoding="utf-8", delete=False) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(combined)
        try:
            if config_path.exists():
                tmp_path.chmod(config_path.stat().st_mode & 0o777)
            tmp_path.replace(config_path)
        finally:
            tmp_path.unlink(missing_ok=True)

    # 2. Sync self-contained managed skill copy inside study directory (no escaping symlink)
    skill_dir = sync_managed_skill(study_root / ".agents" / "skills" / "tfl-workflow", force=force_skill)

    # 3. Create AGENTS.md from template only if absent
    agents_md = study_root / "AGENTS.md"
    created_agents_md = False
    if not agents_md.exists():
        agents_md.write_text(TEMPLATE_AGENTS.read_text(encoding="utf-8"), encoding="utf-8")
        created_agents_md = True

    return {
        "study_root": str(study_root),
        "codex_config": str(config_path),
        "skill_dir": str(skill_dir),
        "skill_link": str(skill_dir),
        "skill_target": str(CANONICAL_SKILL),
        "agents_md": str(agents_md),
        "created_agents_md": created_agents_md,
        "mcp_command": _harness_python(),
        "permissions": "tfl-study",
        "parent_denied": _is_safe_parent_to_deny(study_root),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", help="研究目录路径")
    parser.add_argument("--no-open-browser", action="store_true", help="打开审阅页时不自动拉起系统浏览器")
    parser.add_argument("--force-skill", action="store_true", help="忽略已有非受管 skill 目录检查")
    args = parser.parse_args(argv)
    try:
        info = prepare_study(args.study, open_browser=not args.no_open_browser, force_skill=args.force_skill)
    except (FileNotFoundError, ValueError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
