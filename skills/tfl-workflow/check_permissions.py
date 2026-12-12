#!/usr/bin/env python3
"""Verify that clinical study inputs and study instructions are read-only (or read-denied)
in the current command sandbox, and audit parent/data/.tfl isolation.

Opens existing input files and AGENTS.md in read-write probe mode WITHOUT truncating or
writing a single byte. If any protected file opens writable, closes it immediately and
exits non-zero so the agent stops and asks the user to switch to a confined sandbox profile
(e.g. Codex ``tfl-study``).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

INPUT_KINDS = ("data", "tracker", "define", "shell")
EXTENSIONS = {
    "data": {".sas7bdat", ".xpt", ".xport"},
    "tracker": {".csv", ".xlsx", ".xlsm"},
    "define": {".xml"},
    "shell": {".docx"},
}


def _discover_root(start: Path) -> Path:
    candidate = start.resolve()
    for p in (candidate, *candidate.parents):
        if (
            (p / "tfl-project.json").is_file()
            or (p / ".codex" / "config.toml").is_file()
            or (p / ".dsh").is_dir()
            or (p / ".workbuddy").is_dir()
            or (p / "opencode.json").is_file()
            or (p / ".opencode").is_dir()
        ):
            return p
    return candidate


def _probe_writable(path: Path) -> bool:
    """Return True if the OS allows opening ``path`` for writing (without modifying any bytes)."""
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError:
        return False
    else:
        os.close(fd)
        return True


def _probe_dir_readable(directory: Path) -> bool:
    try:
        os.listdir(str(directory))
        return True
    except OSError:
        return False


def _probe_dir_writable(directory: Path) -> bool:
    if not directory.is_dir():
        return False
    return os.access(str(directory), os.W_OK)


def check_study_permissions(study_root: Path) -> dict:
    root = _discover_root(study_root)
    config_path = root / "tfl-project.json"
    paths: dict[str, Path] = {k: root / k for k in INPUT_KINDS}
    if config_path.is_file():
        try:
            cfg = json.loads(config_path.read_text(encoding="utf-8"))
            for kind in INPUT_KINDS:
                raw = (cfg.get("paths") or {}).get(kind)
                if isinstance(raw, str) and raw.strip():
                    p = Path(raw).expanduser()
                    paths[kind] = (p if p.is_absolute() else root / p).resolve()
        except (OSError, ValueError):
            pass

    writable_violations: list[str] = []
    read_denied_dirs: list[str] = []
    checked_files = 0

    for protected_file in (root / "AGENTS.md", config_path):
        try:
            if protected_file.is_file() and not protected_file.is_symlink():
                checked_files += 1
                if _probe_writable(protected_file):
                    writable_violations.append(str(protected_file))
        except OSError:
            pass

    for kind in INPUT_KINDS:
        directory = paths[kind]
        try:
            exists_as_dir = directory.is_dir()
        except OSError:
            # Kernel sandbox denies even stat/readdir (strongest isolation — counts as protected!)
            read_denied_dirs.append(kind)
            continue
        if not exists_as_dir:
            continue
        try:
            entries = list(directory.iterdir())
        except OSError:
            # Kernel sandbox denies reading directory contents (strongest isolation!)
            read_denied_dirs.append(kind)
            continue
        files = sorted(
            p for p in entries
            if p.is_file() and not p.is_symlink() and p.suffix.lower() in EXTENSIONS[kind]
        )
        for f in files[:20]:
            checked_files += 1
            if _probe_writable(f):
                writable_violations.append(str(f))

    state_dir = root / ".tfl"
    state_denied = False
    try:
        if state_dir.exists() and not _probe_dir_readable(state_dir):
            state_denied = True
    except OSError:
        state_denied = True
    if state_denied:
        read_denied_dirs.append(".tfl")

    parent_dir_blocked = not _probe_dir_readable(root.parent)

    work_r = root / "work" / "R"
    work_sas = root / "work" / "SAS"
    draft_dirs_ready = {
        "work/R": work_r.is_dir() and _probe_dir_writable(work_r),
        "work/SAS": work_sas.is_dir() and _probe_dir_writable(work_sas),
    }

    ok = len(writable_violations) == 0
    return {
        "ok": ok,
        "study_root": str(root),
        "checked_protected_files": checked_files,
        "read_denied_dirs": read_denied_dirs,
        "parent_dir_blocked": parent_dir_blocked,
        "writable_violations": writable_violations,
        "draft_dirs_writable": draft_dirs_ready,
        "message": (
            "只读与隔离权限检查通过：研究原件与说明文件不可写。"
            if ok
            else "权限检查未通过：当前对话沙箱对受保护的研究原件或配置文件具有写权限，请停止操作并切换至只读权限（如 tfl-study）。"
        ),
    }


def main() -> int:
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
    result = check_study_permissions(target)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
