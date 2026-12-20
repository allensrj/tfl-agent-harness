"""TFL Agent Harness core package."""
from __future__ import annotations

import os
from pathlib import Path
import site
import sys

__version__ = "1.0.0"


def _bootstrap_harness_venv_site_packages() -> None:
    """Ensure the harness `.venv` site-packages remain importable even when an MCP host
    canonicalizes `.venv/bin/python` via ``realpath()`` before exec (e.g. WorkBuddy 5.13+'s
    ``resolveHarnessMcpServers``), which resolves the symlink to the base interpreter and
    bypasses CPython's ``pyvenv.cfg`` virtual environment detection."""
    harness_root = Path(__file__).resolve().parents[1]
    venv_root = harness_root / ".venv"
    if not venv_root.is_dir():
        return
    try:
        if Path(sys.prefix).resolve() == venv_root.resolve():
            return
    except OSError:
        pass

    if os.name == "nt":
        candidates = (venv_root / "Lib" / "site-packages",)
    else:
        ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
        candidates = (venv_root / "lib" / ver / "site-packages",)

    existing_resolved: set[str] = set()
    for entry in sys.path:
        if not entry:
            continue
        try:
            existing_resolved.add(str(Path(entry).resolve()))
        except OSError:
            existing_resolved.add(entry)

    harness_root_str = str(harness_root)
    for sp in candidates:
        if not sp.is_dir():
            continue
        try:
            sp_resolved = str(sp.resolve())
        except OSError:
            sp_resolved = str(sp)
        if sp_resolved in existing_resolved:
            continue
        before_len = len(sys.path)
        site.addsitedir(str(sp))
        added = sys.path[before_len:]
        if added:
            del sys.path[before_len:]
            insert_at = 1 if sys.path and sys.path[0] in {"", harness_root_str} else 0
            for offset, path_item in enumerate(added):
                sys.path.insert(insert_at + offset, path_item)


_bootstrap_harness_venv_site_packages()
