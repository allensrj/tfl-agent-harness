"""Unified multi-agent study preparation and launch CLI for tfl-agent-harness.

Usage:
    ./start.sh <agent> <study_dir> [--prepare-only] [--no-open-browser] [--install-global] [-- <extra-args...>]

Priority supported hosts:
    pi         - Pi 1.4+ (native extension + strict tool_call single-study guard)
    codex      - Codex Desktop / Codex CLI (Seatbelt kernel confinement + auto-approved MCP)
    dsh        - DeepSeek Harness Desktop & Web (managed mcp-manager / Cordis --patch + local skill copy)
    workbuddy  - WorkBuddy / CodeBuddy (.workbuddy/mcp.json + local skill copy)

Additional MCP hosts:
    claude-code | antigravity | cursor | kimi | generic
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any
import yaml

from adapters.codex.prepare_study import sync_managed_skill

HARNESS_ROOT = Path(__file__).resolve().parents[1]
CANONICAL_SKILL = HARNESS_ROOT / "skills" / "tfl-workflow"
PI_EXTENSION = HARNESS_ROOT / ".pi" / "extensions" / "tfl.ts"
PI_SKILL = HARNESS_ROOT / ".pi" / "skills" / "tfl-workflow"
STUDY_AGENTS_TEMPLATE = HARNESS_ROOT / "adapters" / "codex" / "study-AGENTS.md"

DSH_BLOCK_START = "# >>> tfl-agent-harness dsh-desktop managed block >>>"
DSH_BLOCK_END = "# <<< tfl-agent-harness dsh-desktop managed block <<<"
_DSH_BLOCK_RE = re.compile(
    r"^" + re.escape(DSH_BLOCK_START) + r"\n.*?^" + re.escape(DSH_BLOCK_END) + r"\n?",
    re.S | re.M,
)

AGENT_ALIASES: dict[str, str] = {
    "pi": "pi",
    "codex": "codex",
    "codex-desktop": "codex",
    "codex-cli": "codex",
    "dsh": "dsh",
    "deepseek": "dsh",
    "deepseek-harness": "dsh",
    "workbuddy": "workbuddy",
    "codebuddy": "workbuddy",
    "claude": "claude-code",
    "claude-code": "claude-code",
    "antigravity": "antigravity",
    "cursor": "cursor",
    "kimi": "kimi",
    "opencode": "opencode",
    "generic": "generic",
}

PRIMARY_AGENTS = ("pi", "codex", "dsh", "workbuddy")
ALL_CANONICAL_AGENTS = ("pi", "codex", "dsh", "workbuddy", "claude-code", "antigravity", "cursor", "kimi", "opencode", "generic")


def _harness_python() -> str:
    unix = HARNESS_ROOT / ".venv" / "bin" / "python"
    if unix.is_file():
        return str(unix)
    win = HARNESS_ROOT / ".venv" / "Scripts" / "python.exe"
    if win.is_file():
        return str(win)
    return sys.executable


def _resolve_study_dir(raw: str | Path) -> Path:
    study = Path(raw).expanduser().resolve()
    if not study.is_dir():
        raise FileNotFoundError(f"研究目录不存在：{study}")
    if study == HARNESS_ROOT:
        raise ValueError("请选择独立的研究目录，不能将 tfl-agent-harness 安装目录本身作为研究目录。")
    return study


def _ensure_draft_dirs(study: Path) -> None:
    (study / "work" / "R").mkdir(parents=True, exist_ok=True)
    (study / "work" / "SAS").mkdir(parents=True, exist_ok=True)


def _ensure_study_agents_md(study: Path) -> tuple[Path, bool]:
    target = study / "AGENTS.md"
    if target.exists() or target.is_symlink():
        return target, False
    content = STUDY_AGENTS_TEMPLATE.read_text(encoding="utf-8")
    target.write_text(content, encoding="utf-8")
    return target, True


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as tmp:
        tmp_path = Path(tmp.name)
        tmp.write(text)
    try:
        if path.exists():
            tmp_path.chmod(path.stat().st_mode & 0o777)
        tmp_path.replace(path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _mcp_server_entry(
    *,
    host: str,
    study: Path | None,
    open_browser: bool,
    locked: bool = True,
) -> dict[str, Any]:
    args = ["-m", "harness.mcp_server", "--host", host]
    if study is not None:
        args.extend(["--study" if locked else "--default-study", str(study)])
    if open_browser:
        args.append("--open-browser")
    return {
        "command": _harness_python(),
        "args": args,
        "cwd": str(HARNESS_ROOT),
        "env": {
            "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str(HARNESS_ROOT),
            "PATH": os.environ.get("PATH", os.defpath),
        },
    }


def _merge_mcp_json(path: Path, server_name: str, entry: dict[str, Any]) -> None:
    existing: dict[str, Any] = {}
    if path.is_file():
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError(f"{path} 必须是 JSON 对象。")
        existing = loaded
    servers = existing.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError(f"{path} 中的 mcpServers 必须是对象。")
    servers[server_name] = entry
    _atomic_write_text(path, json.dumps(existing, ensure_ascii=False, indent=2) + "\n")


def _sync_dsh_desktop_mcp(desktop_patch_path: Path, entry: dict[str, Any]) -> str:
    """Safely maintain the managed ``mcp-manager.config.servers.tfl_harness`` block in DSH Desktop's cordis.patch.yml.

    Preserves all existing lines (including ``!!js`` tags and comments) byte-for-byte outside the managed block.
    """
    existing = desktop_patch_path.read_text(encoding="utf-8") if desktop_patch_path.is_file() else ""
    outside = _DSH_BLOCK_RE.sub("", existing)

    # Check if there is an unmarked mcp-manager block outside our markers.
    # If it is solely a trailing tfl_harness block (e.g. written manually/by agent), absorb it cleanly;
    # otherwise refuse to clobber user's other mcp-manager servers.
    trailing_match = re.search(r"(?ms)^- id:\s*mcp-manager\s*\n.*$", outside)
    if trailing_match:
        tail = trailing_match.group(0)
        try:
            parsed_tail = yaml.safe_load(tail)
        except yaml.YAMLError as exc:
            raise ValueError(f"{desktop_patch_path} 包含无法解析的 mcp-manager 配置段，请手动核对。") from exc
        if (
            isinstance(parsed_tail, list)
            and len(parsed_tail) == 1
            and isinstance(parsed_tail[0], dict)
            and parsed_tail[0].get("id") == "mcp-manager"
            and set(((parsed_tail[0].get("config") or {}).get("servers") or {}).keys()) <= {"tfl_harness"}
        ):
            outside = outside[: trailing_match.start()]
        else:
            raise ValueError(
                f"{desktop_patch_path} 已有包含其他 MCP 服务的 mcp-manager 配置段，为避免覆盖请先手动核对或传 --no-sync-desktop。"
            )

    block_data = [
        {
            "id": "mcp-manager",
            "config": {
                "servers": {
                    "tfl_harness": {
                        "transport": "stdio",
                        "command": entry["command"],
                        "args": entry["args"],
                        "cwd": entry["cwd"],
                        "toolCallTimeoutMs": 660000,
                        "startupTimeoutMs": 120000,
                        "env": entry["env"],
                    }
                }
            },
        }
    ]
    block_yaml = yaml.safe_dump(block_data, allow_unicode=True, sort_keys=False, width=4096).rstrip("\n")
    # Validate our generated block strictly
    yaml.safe_load(block_yaml)
    managed_block = f"{DSH_BLOCK_START}\n{block_yaml}\n{DSH_BLOCK_END}\n"
    combined = (outside.rstrip("\n") + "\n" + managed_block) if outside.strip() else managed_block
    if combined != existing:
        _atomic_write_text(desktop_patch_path, combined)
    return str(desktop_patch_path)


def _find_codex_binary() -> str | None:
    found = shutil.which("codex")
    if found:
        return found
    for candidate in (
        "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
        "/Applications/Codex.app/Contents/Resources/codex",
    ):
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def _find_dsh_desktop_app() -> str | None:
    if sys.platform == "darwin":
        app = Path("/Applications/DeepSeek Harness.app")
        if app.exists():
            return str(app)
    return None


def _find_workbuddy_app() -> str | None:
    if sys.platform == "darwin":
        for app_name in ("WorkBuddy.app", "WorkBuddy AI.app"):
            if (Path("/Applications") / app_name).exists():
                return str(Path("/Applications") / app_name)
    return shutil.which("workbuddy") or shutil.which("codebuddy")


def prepare_for_agent(
    agent: str,
    study_dir: str | Path,
    *,
    open_browser: bool = True,
    dsh_profile: str = "desktop",
    sync_dsh_desktop: bool = True,
    dsh_desktop_patch: Path | None = None,
    install_global: bool = False,
    force_skill: bool = False,
) -> dict[str, Any]:
    canonical = AGENT_ALIASES.get(agent.lower())
    if not canonical:
        raise ValueError(f"不支持的 Agent：{agent}。支持：{', '.join(ALL_CANONICAL_AGENTS)}")

    study = _resolve_study_dir(study_dir)
    _ensure_draft_dirs(study)

    if canonical == "pi":
        return {
            "agent": "pi",
            "study_root": str(study),
            "extension": str(PI_EXTENSION),
            "skill": str(PI_SKILL),
            "launch_command": [
                "pi", "-e", str(PI_EXTENSION), "--skill", str(PI_SKILL),
            ],
            "next_step": "在 Pi 中输入 /tfl 或直接说明要处理的表格范围。",
        }

    if canonical == "codex":
        from adapters.codex.prepare_study import prepare_study as prepare_codex
        info = prepare_codex(study, open_browser=open_browser, force_skill=force_skill)
        codex_bin = _find_codex_binary()
        return {
            "agent": "codex",
            **info,
            "codex_binary": codex_bin,
            "launch_command": [codex_bin, "app", str(study)] if codex_bin else None,
            "next_step": "在 Codex Desktop 打开研究目录，确认左下角选中 tfl-study，输入：$tfl-workflow 读取当前研究状态",
        }

    if canonical == "dsh":
        entry = _mcp_server_entry(
            host="dsh-desktop" if dsh_profile == "desktop" else "dsh",
            study=study,
            open_browser=open_browser,
            locked=True,
        )
        patch_data = [
            {
                "insert": [
                    {
                        "id": "mcp-tfl-harness",
                        "name": "@deepseek-ai/dsh-mcp-client",
                        "config": {
                            "serverName": "tfl_harness",
                            "transport": "stdio",
                            "command": entry["command"],
                            "args": entry["args"],
                            "cwd": entry["cwd"],
                            "toolCallTimeoutMs": 660000,
                            "env": entry["env"],
                        },
                    }
                ]
            }
        ]
        patch_path = study / ".dsh" / "tfl-harness.patch.yml"
        patch_text = (
            "# Managed by tfl-agent-harness unified launcher (./start.sh dsh)\n"
            + yaml.safe_dump(patch_data, allow_unicode=True, sort_keys=False, width=4096)
        )
        _atomic_write_text(patch_path, patch_text)

        # Copy self-contained skills locally inside study (no symlinks escaping study root)
        dsh_skill = sync_managed_skill(study / ".dsh" / "skills" / "tfl-workflow", force=force_skill)
        agents_skill = sync_managed_skill(study / ".agents" / "skills" / "tfl-workflow", force=force_skill)
        agents_md, created_md = _ensure_study_agents_md(study)

        # Sync DSH Desktop global mcp-manager block locked strictly to this study
        desktop_patch_synced = None
        desktop_patch_target = dsh_desktop_patch or (Path.home() / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml")
        if sync_dsh_desktop and (dsh_desktop_patch is not None or desktop_patch_target.parent.is_dir()):
            desktop_patch_synced = _sync_dsh_desktop_mcp(desktop_patch_target, entry)

        global_skill = None
        if install_global:
            global_skill = str(sync_managed_skill(Path.home() / ".dsh" / "skills" / "tfl-workflow", force=force_skill))

        dsh_bin = shutil.which("dsh")
        desktop_app = _find_dsh_desktop_app()
        if dsh_profile == "desktop":
            launch_cmd = ["open", "-a", desktop_app] if desktop_app else None
        else:
            launch_cmd = [dsh_bin, "--profile", dsh_profile, "--patch", str(patch_path)] if dsh_bin else None

        return {
            "agent": "dsh",
            "study_root": str(study),
            "dsh_profile": dsh_profile,
            "patch_file": str(patch_path),
            "desktop_mcp_synced": desktop_patch_synced,
            "skill_dirs": [str(dsh_skill), str(agents_skill)],
            "global_skill_dir": global_skill,
            "agents_md": str(agents_md),
            "created_agents_md": created_md,
            "dsh_binary": dsh_bin,
            "dsh_desktop_app": desktop_app,
            "launch_command": launch_cmd,
            "next_step": (
                f"DSH Desktop 的 tfl_harness MCP 已锁定绑定到 {study}。在 DeepSeek Harness Desktop 打开该目录并输入 /tfl-workflow（每次切换研究目录前请重新运行 ./start.sh dsh <目标目录>）。"
                if dsh_profile == "desktop"
                else f"在研究目录运行 dsh --profile {dsh_profile} --patch {patch_path}，随后触发 /tfl-workflow。"
            ),
        }

    if canonical == "workbuddy":
        project_entry = _mcp_server_entry(host="workbuddy", study=study, open_browser=open_browser, locked=True)
        project_mcp = study / ".workbuddy" / "mcp.json"
        _merge_mcp_json(project_mcp, "tfl-harness", project_entry)
        wb_skill = sync_managed_skill(study / ".workbuddy" / "skills" / "tfl-workflow", force=force_skill)
        agents_skill = sync_managed_skill(study / ".agents" / "skills" / "tfl-workflow", force=force_skill)
        agents_md, created_md = _ensure_study_agents_md(study)
        global_mcp = None
        global_skill = None
        if install_global:
            global_entry = _mcp_server_entry(host="workbuddy", study=study, open_browser=open_browser, locked=True)
            global_mcp_path = Path.home() / ".workbuddy" / "mcp.json"
            _merge_mcp_json(global_mcp_path, "tfl-harness", global_entry)
            global_mcp = str(global_mcp_path)
            global_skill = str(sync_managed_skill(Path.home() / ".workbuddy" / "skills" / "tfl-workflow", force=force_skill))
        wb_app = _find_workbuddy_app()
        launch_cmd = (
            ["open", "-a", wb_app, str(study)]
            if wb_app and sys.platform == "darwin" and wb_app.endswith(".app")
            else ([wb_app, str(study)] if wb_app else None)
        )
        return {
            "agent": "workbuddy",
            "study_root": str(study),
            "project_mcp_json": str(project_mcp),
            "global_mcp_json": global_mcp,
            "skill_dirs": [str(wb_skill), str(agents_skill)],
            "global_skill_dir": global_skill,
            "agents_md": str(agents_md),
            "created_agents_md": created_md,
            "workbuddy_app": wb_app,
            "launch_command": launch_cmd,
            "next_step": "在 WorkBuddy 中打开研究目录（若桌面端未自动加载项目级 MCP，可加 --install-global 将当前研究绑定到 ~/.workbuddy/mcp.json），输入：使用 tfl-workflow 读取当前研究状态",
        }

    if canonical == "opencode":
        entry = _mcp_server_entry(host="opencode", study=study, open_browser=open_browser, locked=True)
        opencode_json = study / "opencode.json"
        existing: dict[str, Any] = {}
        if opencode_json.is_file():
            loaded = json.loads(opencode_json.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict):
                raise ValueError(f"{opencode_json} 必须是 JSON 对象。")
            existing = loaded
        mcp_section = existing.setdefault("mcp", {})
        if not isinstance(mcp_section, dict):
            raise ValueError(f"{opencode_json} 中的 mcp 必须是对象。")
        servers = mcp_section.setdefault("servers", {})
        if not isinstance(servers, dict):
            raise ValueError(f"{opencode_json} 中的 mcp.servers 必须是对象。")
        servers["tfl_harness"] = {
            "type": "local",
            "command": [entry["command"], *entry["args"]],
            "environment": entry["env"],
            "enabled": True,
        }
        _atomic_write_text(opencode_json, json.dumps(existing, ensure_ascii=False, indent=2) + "\n")
        oc_skill = sync_managed_skill(study / ".opencode" / "skills" / "tfl-workflow", force=force_skill)
        agents_skill = sync_managed_skill(study / ".agents" / "skills" / "tfl-workflow", force=force_skill)
        agents_md, created_md = _ensure_study_agents_md(study)
        global_skill = None
        if install_global:
            global_skill = str(sync_managed_skill(Path.home() / ".config" / "opencode" / "skills" / "tfl-workflow", force=force_skill))
        oc_bin = shutil.which("opencode")
        return {
            "agent": "opencode",
            "study_root": str(study),
            "project_mcp_json": str(opencode_json),
            "skill_dirs": [str(oc_skill), str(agents_skill)],
            "global_skill_dir": global_skill,
            "agents_md": str(agents_md),
            "created_agents_md": created_md,
            "opencode_binary": oc_bin,
            "launch_command": [oc_bin, "--standalone"] if oc_bin else None,
            "next_step": f"在研究目录 {study} 中运行 opencode --standalone（或 opencode --standalone run -m <model> --auto ...），已自动加载项目级 opencode.json 中的 tfl_harness MCP。",
        }

    # Other standard MCP agents: claude-code, antigravity, cursor, kimi, generic
    mcp_paths = {
        "claude-code": study / ".mcp.json",
        "cursor": study / ".cursor" / "mcp.json",
        "kimi": study / ".kimi" / "mcp.json",
        "antigravity": study / ".mcp.json",
        "generic": study / ".mcp.json",
    }
    global_skill_dirs = {
        "claude-code": Path.home() / ".claude" / "skills",
        "cursor": Path.home() / ".cursor" / "skills",
        "kimi": Path.home() / ".kimi" / "skills",
        "antigravity": Path.home() / ".gemini" / "antigravity" / "skills",
        "generic": None,
    }
    entry = _mcp_server_entry(host=canonical, study=study, open_browser=open_browser, locked=True)
    mcp_file = mcp_paths[canonical]
    _merge_mcp_json(mcp_file, "tfl-harness", entry)
    agents_skill = sync_managed_skill(study / ".agents" / "skills" / "tfl-workflow", force=force_skill)
    agents_md, created_md = _ensure_study_agents_md(study)
    global_skill = None
    if install_global and global_skill_dirs[canonical] is not None:
        global_skill = str(sync_managed_skill(global_skill_dirs[canonical] / "tfl-workflow", force=force_skill))
    launch_cmd = None
    if canonical == "claude-code" and shutil.which("claude"):
        launch_cmd = [shutil.which("claude")]
    elif canonical == "kimi" and shutil.which("kimi"):
        launch_cmd = [shutil.which("kimi"), "--mcp-config-file", str(mcp_file)]
    return {
        "agent": canonical,
        "study_root": str(study),
        "project_mcp_json": str(mcp_file),
        "skill_dirs": [str(agents_skill)],
        "global_skill_dir": global_skill,
        "agents_md": str(agents_md),
        "created_agents_md": created_md,
        "launch_command": launch_cmd,
        "next_step": f"在 {canonical} 中打开研究目录 {study}，确保已加载 {mcp_file.name}，并提示使用 tfl-workflow 读取当前研究状态。",
    }


def launch_agent(info: dict[str, Any], *, extra_args: list[str]) -> int:
    agent = info["agent"]
    study = Path(info["study_root"])
    cmd = info.get("launch_command")

    if agent == "pi":
        pi_bin = shutil.which("pi")
        if not pi_bin:
            print("错误：未找到 pi 命令，请先安装 Pi 1.4.x 或兼容版本。", file=sys.stderr)
            return 1
        os.chdir(study)
        env = dict(os.environ)
        env["TFL_LAUNCH_PROJECT"] = str(study)
        os.execvpe(pi_bin, [pi_bin, "-e", info["extension"], "--skill", info["skill"], *extra_args], env)

    if agent == "codex":
        if not cmd:
            print(info["next_step"])
            return 0
        os.execv(cmd[0], [*cmd, *extra_args])

    if agent == "dsh":
        if info.get("dsh_profile") == "desktop":
            if cmd:
                subprocess.run([*cmd, *extra_args], check=False)
            print(info["next_step"])
            return 0
        if not cmd:
            print("未检测到 dsh 命令，已完成配置。\n" + info["next_step"])
            return 0
        os.chdir(study)
        os.execvpe(cmd[0], [*cmd, *extra_args], dict(os.environ))

    if agent == "workbuddy":
        if not cmd:
            print("未检测到 WorkBuddy 应用，已完成配置。\n" + info["next_step"])
            return 0
        subprocess.run([*cmd, *extra_args], check=False)
        print(info["next_step"])
        return 0

    if cmd:
        os.chdir(study)
        os.execvpe(cmd[0], [*cmd, *extra_args], dict(os.environ))

    print(info["next_step"])
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="start.sh",
        description="TFL Agent Harness 统一多 Agent 启动器（支持 pi / codex / dsh / workbuddy 及其他标准 MCP Agent）",
    )
    parser.add_argument(
        "agent",
        choices=sorted(AGENT_ALIASES),
        help="目标 Coding Agent（重点支持：pi, codex, dsh, workbuddy；也支持 claude-code, antigravity, cursor, kimi, generic）",
    )
    parser.add_argument("study", help="研究目录路径（如 ../project-test2 或 examples/demo1）")
    parser.add_argument("--prepare-only", action="store_true", help="仅准备研究目录配置与 Skill，不自动拉起宿主程序")
    parser.add_argument("--no-open-browser", action="store_true", help="启动审阅页时不自动拉起系统浏览器")
    parser.add_argument("--dsh-profile", default="desktop", help="仅 dsh：指定模式（desktop[默认] 或 web / headless）")
    parser.add_argument("--no-sync-desktop", action="store_true", help="仅 dsh：不修改 ~/.dsh/profiles/desktop/cordis.patch.yml")
    parser.add_argument("--install-global", action="store_true", help="同时将配置/Skill 安装到用户全局目录（推荐 WorkBuddy 首次使用）")
    parser.add_argument("--force-skill", action="store_true", help="忽略已有非受管 skill 目录检查")
    args, extra_args = parser.parse_known_args(argv)
    if extra_args and extra_args[0] == "--":
        extra_args = extra_args[1:]

    try:
        info = prepare_for_agent(
            args.agent,
            args.study,
            open_browser=not args.no_open_browser,
            dsh_profile=args.dsh_profile,
            sync_dsh_desktop=not args.no_sync_desktop,
            install_global=args.install_global,
            force_skill=args.force_skill,
        )
    except (FileNotFoundError, ValueError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    print(json.dumps(info, ensure_ascii=False, indent=2))
    if args.prepare_only:
        return 0
    return launch_agent(info, extra_args=extra_args)


if __name__ == "__main__":
    raise SystemExit(main())
