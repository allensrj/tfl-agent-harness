"""Small, host-independent protocol and file primitives."""
from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class HarnessError(Exception):
    def __init__(self, code: str, message: str, **details: Any):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def atomic_json(path: Path, value: Any) -> None:
    atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def atomic_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(value)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


_XPT_LIB_HEADER = b"HEADER RECORD*******LIBRARY HEADER RECORD!!!!!!!"
_XPT_MEMBER_HEADER = b"HEADER RECORD*******MEMBER  HEADER RECORD!!!!!!!"
_XPT_DSCRPTR_HEADER = b"HEADER RECORD*******DSCRPTR HEADER RECORD!!!!!!!"
# 1970-01-02 UTC is strictly positive in every timezone (UTC-12 to UTC+14),
# avoiding Windows UCRT EINVAL when pyreadstat calls datetime.fromtimestamp().
_XPT_SAFE_TIMESTAMP = b"02JAN70:00:00:00"


def _copy_with_safe_xpt_timestamps(src: Path, dst: Path) -> bool:
    with src.open("rb") as handle:
        if handle.read(len(_XPT_LIB_HEADER)) != _XPT_LIB_HEADER:
            return False
    shutil.copyfile(src, dst)
    with dst.open("r+b") as f:
        size = f.seek(0, os.SEEK_END)
        if size < 240:
            return False
        f.seek(144)
        f.write(_XPT_SAFE_TIMESTAMP)
        f.seek(160)
        f.write(_XPT_SAFE_TIMESTAMP)
        chunk_records = 1024
        chunk_size = 80 * chunk_records
        pos = 240
        while pos < size:
            f.seek(pos)
            buf = f.read(chunk_size + 160)
            if len(buf) < 160:
                break
            limit = min(chunk_size, len(buf) - 160)
            for rel in range(0, limit + 1, 80):
                if (
                    buf[rel:rel + len(_XPT_MEMBER_HEADER)] == _XPT_MEMBER_HEADER
                    and buf[rel + 80:rel + 80 + len(_XPT_DSCRPTR_HEADER)] == _XPT_DSCRPTR_HEADER
                ):
                    abs_off = pos + rel
                    if abs_off + 256 <= size:
                        saved = f.tell()
                        f.seek(abs_off + 224)
                        f.write(_XPT_SAFE_TIMESTAMP)
                        f.seek(abs_off + 240)
                        f.write(_XPT_SAFE_TIMESTAMP)
                        f.seek(saved)
            pos += chunk_size
        f.flush()
    return True


def read_xport(path: str | Path, **kwargs: Any):
    """Read SAS XPORT v5 safely on Windows when headers carry pre-1970 timestamps (e.g. OpenSAS 01JAN60)."""
    import pyreadstat

    try:
        return pyreadstat.read_xport(str(path), **kwargs)
    except OSError as exc:
        if exc.errno != errno.EINVAL:
            raise
        src = Path(path)
        if not src.is_file():
            raise
        fd, tmp_name = tempfile.mkstemp(prefix="tfl-xpt-", suffix=".xpt")
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            if not _copy_with_safe_xpt_timestamps(src, tmp_path):
                raise
            return pyreadstat.read_xport(str(tmp_path), **kwargs)
        finally:
            tmp_path.unlink(missing_ok=True)


def safe_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", value) or ".." in value:
        raise HarnessError("INVALID_ID", "TFL ID 只允许字母、数字、点、下划线和短横线。")
    return value


class ProjectLock:
    """OS-owned advisory lock supporting exclusive mutations and concurrent shared reads."""
    def __init__(self, state_dir: Path, *, shared: bool = False, wait_seconds: float = 0.0):
        self.path = state_dir / "mutation.lock"
        self.shared = shared
        self.wait_seconds = max(0.0, float(wait_seconds))

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open("a+b")
        deadline = time.monotonic() + self.wait_seconds
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    self.file.seek(0)
                    if not self.shared:
                        self.file.write(b"0")
                        self.file.flush()
                        self.file.seek(0)
                    msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    mode = (fcntl.LOCK_SH if self.shared else fcntl.LOCK_EX) | fcntl.LOCK_NB
                    fcntl.flock(self.file.fileno(), mode)
                return self
            except OSError:
                if time.monotonic() < deadline:
                    time.sleep(0.05)
                    continue
                self.file.close()
                raise HarnessError("PROJECT_BUSY", "此项目已有材料/规格/执行操作；待其结束后重试。") from None

    def __exit__(self, *_):
        self.file.close()
