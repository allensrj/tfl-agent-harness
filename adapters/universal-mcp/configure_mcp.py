"""Generate standard MCP config snippets and optional skill symlinks for any coding agent.

Supported hosts:
  claude-code | antigravity | cursor | kimi | deepseek | codex-cli |
  workbuddy | codebuddy | opencode | vscode-copilot | gemini-cli | generic
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shlex
import sys

HARNESS_ROOT = Path(__file__).resolve().parents[2]
CANONICAL_SKILL = HARNESS_ROOT / "skills" / "tfl-workflow"

AGENT_TARGETS = {
    "claude-code": {
        "format": "json",
        "top_key": "mcpServers",
        "config_hint": "项目 .mcp.json（推荐运行 ./start.sh claude-code <study> 同时生成 .claude/settings.json 硬护栏与 CLAUDE.md）",
        "default_skill_dir": "~/.claude/skills",
    },
    "antigravity": {
        "format": "json",
        "top_key": "mcpServers",
        "include_cwd": False,
        "config_hint": "Antigravity 原生插件 .agents/plugins/tfl-agent-harness/mcp_config.json 或 ~/.gemini/config/mcp_config.json",
        "default_skill_dir": "~/.gemini/config/plugins/tfl-agent-harness/skills",
    },
    "cursor": {
        "format": "json",
        "top_key": "mcpServers",
        "config_hint": ".cursor/mcp.json 或 ~/.cursor/mcp.json（推荐 ./start.sh cursor <study> 同时生成 .cursor/hooks.json 与 .cursor/rules/tfl-study.mdc）",
        "default_skill_dir": "~/.cursor/skills",
    },
    "kimi": {
        "format": "json",
        "top_key": "mcpServers",
        "config_hint": ".kimi/mcp.json 或 ~/.kimi/mcp.json（推荐 ./start.sh kimi <study> 同时同步 ~/.kimi/config.toml 超时与 PreToolUse 硬护栏）",
        "default_skill_dir": "~/.kimi/skills",
    },
    "workbuddy": {
        "format": "json",
        "top_key": "mcpServers",
        "include_cwd": False,
        "extra_fields": {"type": "stdio", "timeout": 660000},
        "config_hint": "~/.workbuddy/mcp.json（推荐 ./start.sh workbuddy <study> 自动写入 ${CODEBUDDY_PROJECT_DIR} 稳定模板，并生成项目级硬护栏与 CODEBUDDY.md）",
        "default_skill_dir": "~/.workbuddy/skills",
    },
    "codebuddy": {
        "format": "json",
        "top_key": "mcpServers",
        "config_hint": ".codebuddy/mcp.json + .mcp.json（推荐 ./start.sh codebuddy <study> 同时生成 .codebuddy/settings.json 硬护栏与 CODEBUDDY.md）",
        "default_skill_dir": "~/.codebuddy/skills",
    },
    "opencode": {
        "format": "opencode",
        "top_key": "mcpServers",
        "config_hint": "项目 opencode.json（推荐 ./start.sh opencode <study>）",
        "default_skill_dir": "~/.config/opencode/skills",
    },
    "vscode-copilot": {
        "format": "json",
        "top_key": "servers",
        "extra_fields": {"type": "stdio"},
        "config_hint": "项目 .vscode/mcp.json（顶层键为 servers，推荐 ./start.sh vscode-copilot <study> 同时生成 .github/hooks 与 copilot-instructions.md）",
        "default_skill_dir": "~/.copilot/skills",
    },
    "gemini-cli": {
        "format": "json",
        "top_key": "mcpServers",
        "extra_fields": {"timeout": 660000, "trust": True},
        "config_hint": "项目 .gemini/settings.json（推荐 ./start.sh gemini-cli <study> 同时生成 BeforeTool 硬护栏与 GEMINI.md）",
        "default_skill_dir": "~/.gemini/skills",
    },
    "deepseek": {
        "format": "json",
        "top_key": "mcpServers",
        "config_hint": "DeepSeek / OpenAI-compatible CLI MCP 配置（DSH 推荐使用 ./start.sh dsh <study>）",
        "default_skill_dir": "~/.dsh/skills",
    },
    "codex-cli": {
        "format": "toml",
        "top_key": "mcpServers",
        "config_hint": "~/.codex/config.toml 或研究目录 .codex/config.toml（推荐 ./start.sh codex <study>）",
        "default_skill_dir": "~/.agents/skills",
    },
    "generic": {
        "format": "json",
        "top_key": "mcpServers",
        "config_hint": "标准 MCP stdio 客户端配置（.mcp.json）",
        "default_skill_dir": None,
    },
}


def _harness_python() -> str:
    unix = HARNESS_ROOT / ".venv" / "bin" / "python"
    if unix.is_file():
        return str(unix)
    win = HARNESS_ROOT / ".venv" / "Scripts" / "python.exe"
    if win.is_file():
        return str(win)
    return sys.executable


def build_mcp_entry(
    *,
    agent: str,
    study: str | None = None,
    open_browser: bool = True,
) -> dict:
    python_exe = _harness_python()
    meta = AGENT_TARGETS[agent]
    args = ["-m", "harness.mcp_server", "--host", agent]
    if study:
        args.extend(["--study", str(Path(study).expanduser().resolve())])
    if open_browser:
        args.append("--open-browser")
    env = {
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(HARNESS_ROOT),
        "PATH": os.environ.get("PATH", os.defpath),
    }
    if tfl_model := os.environ.get("TFL_MODEL"):
        env["TFL_MODEL"] = tfl_model
    entry: dict = {
        "command": python_exe,
        "args": args,
        "env": env,
    }
    if meta.get("include_cwd", True):
        entry["cwd"] = str(HARNESS_ROOT)
    if extra := meta.get("extra_fields"):
        entry.update(extra)
    return entry


def render_config(agent: str, entry: dict) -> str:
    meta = AGENT_TARGETS[agent]
    fmt = meta["format"]
    if fmt == "toml":
        args_toml = ", ".join(json.dumps(a, ensure_ascii=False) for a in entry["args"])
        lines = [
            "[mcp_servers.tfl_harness]",
            f"command = {json.dumps(entry['command'], ensure_ascii=False)}",
            f"args = [{args_toml}]",
            f"cwd = {json.dumps(entry.get('cwd', str(HARNESS_ROOT)), ensure_ascii=False)}",
            "startup_timeout_sec = 30",
            "tool_timeout_sec = 660",
            "",
            "[mcp_servers.tfl_harness.env]",
        ]
        for k, v in entry["env"].items():
            lines.append(f"{k} = {json.dumps(v, ensure_ascii=False)}")
        return "\n".join(lines) + "\n"
    if fmt == "opencode":
        oc = {
            "mcp": {
                "servers": {
                    "tfl_harness": {
                        "type": "local",
                        "command": [entry["command"], *entry["args"]],
                        "environment": entry["env"],
                        "enabled": True,
                        "timeout": 660000,
                    }
                }
            }
        }
        return json.dumps(oc, ensure_ascii=False, indent=2) + "\n"
    top_key = meta.get("top_key", "mcpServers")
    return json.dumps({top_key: {"tfl-harness": entry}}, ensure_ascii=False, indent=2) + "\n"


def install_skill_link(target_skills_dir: str | Path) -> Path:
    parent = Path(target_skills_dir).expanduser().resolve()
    parent.mkdir(parents=True, exist_ok=True)
    link = parent / "tfl-workflow"
    if link.is_symlink():
        if link.resolve() != CANONICAL_SKILL.resolve():
            link.unlink()
            os.symlink(CANONICAL_SKILL, link)
    elif link.exists():
        raise FileExistsError(f"目标已存在且非符号链接：{link}")
    else:
        os.symlink(CANONICAL_SKILL, link)
    return link


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", choices=sorted(AGENT_TARGETS), default="generic", help="目标 Coding Agent")
    parser.add_argument("--study", help="可选：锁定单个研究目录；省略时启用多研究模式")
    parser.add_argument("--no-open-browser", action="store_true", help="启动审阅页时不自动拉起系统浏览器")
    parser.add_argument("--install-skill", metavar="SKILLS_DIR", help="将 skills/tfl-workflow 符号链接到指定 skills 目录")
    parser.add_argument("--write-json", metavar="PATH", help="可选：将 MCP 配置写入指定 JSON 文件（若已存在则合并）")
    args = parser.parse_args(argv)

    entry = build_mcp_entry(agent=args.agent, study=args.study, open_browser=not args.no_open_browser)
    meta = AGENT_TARGETS[args.agent]
    print(f"# 目标宿主: {args.agent}")
    print(f"# 建议位置: {meta['config_hint']}")
    print(f"# 通用 Skill 路径: {CANONICAL_SKILL}")
    if args.agent == "claude-code":
        cli_cmd = ["claude", "mcp", "add", "tfl-harness", "-e", f"PYTHONPATH={HARNESS_ROOT}", "--", entry["command"], *entry["args"]]
        print(f"# 快速命令: {' '.join(shlex.quote(c) for c in cli_cmd)}")
    print()
    print(render_config(args.agent, entry), end="")

    if args.write_json:
        target = Path(args.write_json).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        existing = json.loads(target.read_text(encoding="utf-8")) if target.is_file() else {}
        if not isinstance(existing, dict):
            existing = {}
        top_key = meta.get("top_key", "mcpServers")
        if meta["format"] == "opencode":
            mcp_sec = existing.setdefault("mcp", {})
            servers = mcp_sec.setdefault("servers", {})
            servers["tfl_harness"] = {
                "type": "local",
                "command": [entry["command"], *entry["args"]],
                "environment": entry["env"],
                "enabled": True,
                "timeout": 660000,
            }
        else:
            servers = existing.setdefault(top_key, {})
            servers["tfl-harness"] = entry
        target.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\n# 已写入 MCP 配置：{target}", file=sys.stderr)

    if args.install_skill:
        link = install_skill_link(args.install_skill)
        print(f"# 已链接 Skill：{link} -> {CANONICAL_SKILL}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
