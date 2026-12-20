"""Study-local immutable input copies and researcher-controlled retention."""
from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
import re
import shutil

from .common import HarnessError, ProjectLock, digest, file_hash, read_json
from .store import Store

_SNAPSHOT = re.compile(r"[0-9a-f]{64}")


def snapshot_root(project):
    root = project.state / "snapshots"
    if root.is_symlink():
        raise HarnessError("UNSAFE_PATH", "快照目录不能是符号链接。")
    return root


def freeze_inputs(project, stage, inputs, previous):
    """Share *only* independently frozen, read-only copies. Never link live inputs."""
    previous_files = {}
    if previous and _SNAPSHOT.fullmatch(previous["snapshot"]):
        prior = snapshot_root(project) / previous["snapshot"]
        for item in previous["inputs"]:
            if Path(item["name"]).name == item["name"] and item["kind"] in {"data", "tracker", "define", "shell"}:
                previous_files[item["kind"], item["sha256"]] = prior / item["kind"] / item["name"]
    shared = 0
    for item in inputs:
        kind, name, sha = item["kind"], item["name"], item["sha256"]
        source = project.paths[kind] / name
        target = stage / kind / name
        target.parent.mkdir(mode=0o700, exist_ok=True)
        prior = previous_files.get((kind, sha))
        if (prior and prior.resolve() == prior and prior.is_file() and not prior.samefile(source)
                and not prior.stat().st_mode & 0o222 and file_hash(prior) == sha):
            try:
                os.link(prior, target, follow_symlinks=False)
                shared += item["size"]
            except OSError:
                pass  # Filesystems without hard links still support independent snapshots.
        if not target.exists():
            shutil.copyfile(source, target)
            target.chmod(0o400)
        if target.is_symlink() or file_hash(target) != sha:
            raise HarnessError("INPUT_CHANGED_DURING_COPY", "冻结材料时源文件变化，请重试预处理。")
    return shared


def retention(project, *, keep=3, apply_token=None):
    """Preview by default. The token binds explicit deletion to an unchanged, locked plan."""
    if type(keep) is not int or keep < 1:
        raise HarnessError("INVALID_LIMIT", "至少保留最近一个快照。")
    with ProjectLock(project.state):
        root = snapshot_root(project)
        current = read_json(project.state / "current.json")["snapshot"]
        if not _SNAPSHOT.fullmatch(current) or not (root / current / "manifest.json").is_file():
            raise HarnessError("SNAPSHOT_CHANGED", "当前快照不完整，无法清理。")
        pinned = {current}
        with closing(Store(project.state)) as store:
            if store.has_pending_recovery():
                raise HarnessError("PROJECT_BUSY", "有尚未结束的执行，无法清理。")
            for task in store.tasks():
                if task["state"] != "REMOVED":
                    pinned.add(task["snapshot"])
                    pinned.add((task.get("prior_spec") or {}).get("previous_snapshot"))
            # A retained approval can originate from a different snapshot.
            for row in store.db.execute("""
                SELECT json_extract(event.payload, '$.snapshot') FROM event JOIN task ON task.id=event.task_id
                WHERE event.kind='spec_confirmed_by_user' AND task.state != 'REMOVED'
                AND task.approved_at IS NOT NULL
                AND json_extract(event.payload, '$.spec_hash')=task.spec_hash"""):
                if row[0]:
                    pinned.add(row[0])
        entries = []
        for folder in root.iterdir():
            if not _SNAPSHOT.fullmatch(folder.name) or folder.is_symlink() or not folder.is_dir():
                continue
            manifest = folder / "manifest.json"
            if not manifest.is_file() or manifest.is_symlink():
                continue
            data = read_json(manifest)
            if data.get("snapshot") != folder.name or not isinstance(data.get("inputs"), list):
                continue
            entries.append((folder.stat().st_mtime_ns, folder.name))
        ordered = [name for _, name in sorted(entries, reverse=True)]
        candidates = [name for name in ordered[keep:] if name not in pinned]
        plan = {"study": str(project.root), "current": current, "keep": keep, "remove": candidates,
                "retained": [name for name in ordered if name not in candidates]}
        token = digest({"plan": plan, "entries": sorted(entries)})
        if apply_token is None:
            return {**plan, "preview": True, "token": token}
        if apply_token != token:
            raise HarnessError("STALE_PLAN", "清理范围已变化，请重新预览。")
        for name in candidates:
            shutil.rmtree(root / name)
        return {**plan, "preview": False}
