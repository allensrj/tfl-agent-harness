"""Durable task facts and attempts, not an agent conversation store."""
from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import nullcontext
from pathlib import Path

from .common import HarnessError, canonical, now


class Store:
    def __init__(self, state: Path):
        state.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(state / "state.sqlite", timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA busy_timeout=5000;
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS task (
          id TEXT PRIMARY KEY, snapshot TEXT NOT NULL, position INTEGER NOT NULL,
          payload TEXT NOT NULL, spec TEXT, spec_hash TEXT, approved_at TEXT,
          state TEXT NOT NULL, latest_attempt TEXT, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS attempt (
          id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES task(id),
          fingerprint TEXT NOT NULL, code_hash TEXT NOT NULL, state TEXT NOT NULL,
          directory TEXT NOT NULL, report TEXT, started_at TEXT NOT NULL, finished_at TEXT);
        CREATE TABLE IF NOT EXISTS event (
          id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL,
          task_id TEXT, kind TEXT NOT NULL, payload TEXT NOT NULL);
        """)
        self._ensure_columns()

    def _ensure_columns(self) -> None:
        existing = {row["name"] for row in self.db.execute("PRAGMA table_info(task)")}
        with self.db:
            if "annotation_state" not in existing:
                self.db.execute("ALTER TABLE task ADD COLUMN annotation_state TEXT")
                self.db.execute("""
                    UPDATE task SET annotation_state = CASE
                        WHEN state = 'REMOVED' THEN 'REMOVED'
                        WHEN approved_at IS NOT NULL THEN 'SPEC_APPROVED'
                        WHEN state = 'SPEC_CHANGES_REQUESTED' THEN 'SPEC_CHANGES_REQUESTED'
                        WHEN spec_hash IS NOT NULL THEN 'SPEC_READY'
                        ELSE 'NEEDS_SPEC'
                    END
                """)
            if "prior_spec" not in existing:
                self.db.execute("ALTER TABLE task ADD COLUMN prior_spec TEXT")

    def close(self):
        self.db.close()

    def has_pending_recovery(self) -> bool:
        row = self.db.execute("SELECT 1 FROM attempt WHERE state='RUNNING' LIMIT 1").fetchone()
        return row is not None

    def event(self, task_id, kind, payload):
        self.db.execute("INSERT INTO event(at,task_id,kind,payload) VALUES (?,?,?,?)",
                        (now(), task_id, kind, canonical(payload)))

    def tasks(self):
        return [self._decode(r) for r in self.db.execute("SELECT * FROM task ORDER BY position,id")]

    def task(self, task_id):
        row = self.db.execute("SELECT * FROM task WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise HarnessError("TASK_NOT_FOUND", f"找不到任务 {task_id}，请先预处理并查看任务清单。")
        return self._decode(row)

    @staticmethod
    def _decode(row):
        result = dict(row)
        for key in ("payload", "spec", "report", "prior_spec"):
            if key in result and result[key] is not None:
                result[key] = json.loads(result[key])
        if not result.get("annotation_state"):
            if result.get("state") == "REMOVED":
                result["annotation_state"] = "REMOVED"
            elif result.get("approved_at"):
                result["annotation_state"] = "SPEC_APPROVED"
            elif result.get("state") == "SPEC_CHANGES_REQUESTED":
                result["annotation_state"] = "SPEC_CHANGES_REQUESTED"
            elif result.get("spec_hash"):
                result["annotation_state"] = "SPEC_READY"
            else:
                result["annotation_state"] = "NEEDS_SPEC"
        return result

    def attempts(self, task_id):
        return [self._decode(r) for r in self.db.execute(
            "SELECT * FROM attempt WHERE task_id=? ORDER BY started_at,rowid", (task_id,))]

    def recover(self):
        # Called only while owning the exclusive OS project lock: no live submission can exist.
        rows = self.db.execute("SELECT id,task_id,directory,report FROM attempt WHERE state='RUNNING'").fetchall()
        for row in rows:
            from .runner import reap_interrupted
            from .common import atomic_json, read_json
            from .publication import restore_publication, unchanged
            directory = Path(row["directory"])
            reap_interrupted(directory)
            data_dir = directory / "data"
            try:
                if data_dir.is_symlink():
                    data_dir.unlink()
                else:
                    shutil.rmtree(data_dir)
            except FileNotFoundError:
                pass
            except OSError as exc:
                self.event(row["task_id"], "attempt_data_cleanup_failed", {
                    "attempt_id": row["id"], "error": type(exc).__name__, "errno": exc.errno,
                })
            saved = directory / "report.json"
            if saved.is_file():
                result = read_json(saved)
                if result["status"] == "AUTO_VALIDATED" and all(unchanged(a) for a in result["artifacts"].values()):
                    self.finish_attempt(row["id"], row["task_id"], result)
                    continue
            restore_publication(directory)
            report = json.loads(row["report"]) if row["report"] else {}
            report.update(status="INTERRUPTED", failure_stage="interrupted", next_action="进程中断，旧容器已核查；可继续修复/提交。")
            atomic_json(Path(row["directory"]) / "report.json", report)
            self.db.execute("UPDATE attempt SET state='INTERRUPTED',report=?,finished_at=? WHERE id=?", (canonical(report), now(), row["id"]))
            self.db.execute("UPDATE task SET state='AUTO_CHECK_FAILED',updated_at=? WHERE id=?", (now(), row["task_id"]))
            self.event(row["task_id"], "attempt_interrupted", {"attempt_id": row["id"]})
        self.db.commit()

    @staticmethod
    def _diff_components(old_payload: dict, new_task: dict) -> list[str]:
        changed = []
        if canonical(old_payload.get("shell")) != canonical(new_task.get("shell")):
            changed.append("shell")
        if canonical(old_payload.get("tracker")) != canonical(new_task.get("tracker")):
            changed.append("tracker")
        old_hashes = {k: v.get("source_sha256") for k, v in (old_payload.get("schemas") or {}).items()}
        new_hashes = {k: v.get("source_sha256") for k, v in (new_task.get("schemas") or {}).items()}
        if old_hashes != new_hashes:
            changed.append("datasets")
        if canonical((old_payload.get("define") or {}).get("datasets")) != canonical((new_task.get("define") or {}).get("datasets")):
            changed.append("define")
        return changed or ["inputs"]

    def replace_tasks(self, snapshot, tasks, *, retained_approvals=None):
        active = {task["id"] for task in tasks}
        with self.db:
            for old in self.tasks():
                if old["id"] not in active:
                    self.db.execute(
                        "UPDATE task SET state='REMOVED',annotation_state='REMOVED',updated_at=? WHERE id=?",
                        (now(), old["id"]),
                    )
            for task in tasks:
                row = self.db.execute(
                    "SELECT snapshot,payload,spec,spec_hash,approved_at,state,annotation_state FROM task WHERE id=?",
                    (task["id"],),
                ).fetchone()
                if row and row["state"] != "REMOVED":
                    previous = json.loads(row["payload"])
                    if task["id"] in (retained_approvals or {}):
                        task = {**task, "rerun_after": now()}
                    elif previous.get("rerun_after") and previous.get("table_fingerprint") == task.get("table_fingerprint"):
                        task = {**task, "rerun_after": previous["rerun_after"]}
                payload_json = canonical(task)
                if row and row["state"] == "REMOVED":
                    self.db.execute(
                        """UPDATE task SET snapshot=?,position=?,payload=?,spec=NULL,spec_hash=NULL,
                           approved_at=NULL,state='NEEDS_SPEC',annotation_state='NEEDS_SPEC',
                           latest_attempt=NULL,prior_spec=NULL,updated_at=? WHERE id=?""",
                        (snapshot, task["position"], payload_json, now(), task["id"]),
                    )
                    self.event(task["id"], "task_preprocessed", {
                        "snapshot": snapshot, "previous_snapshot": row["snapshot"], "resurrected": True,
                    })
                    continue
                if row and row["snapshot"] == snapshot:
                    if row["payload"] != payload_json:
                        self.db.execute("UPDATE task SET payload=?,position=?,updated_at=? WHERE id=?",
                                        (payload_json, task["position"], now(), task["id"]))
                    continue
                if row:
                    old_payload = previous
                    old_fp = old_payload.get("table_fingerprint")
                    new_fp = task.get("table_fingerprint")
                    # Per-table incremental preservation: if this table's own inputs did not change,
                    # preserve its spec, human approval, and execution state across the new snapshot.
                    if old_fp and new_fp and old_fp == new_fp:
                        self.db.execute(
                            "UPDATE task SET snapshot=?,position=?,payload=?,updated_at=? WHERE id=?",
                            (snapshot, task["position"], payload_json, now(), task["id"]),
                        )
                        self.event(task["id"], "task_preserved_across_snapshot", {
                            "previous_snapshot": row["snapshot"], "snapshot": snapshot, "table_fingerprint": new_fp,
                        })
                        continue
                    if retained_approvals and task["id"] in retained_approvals and row["approved_at"]:
                        self.db.execute(
                            """UPDATE task SET snapshot=?,position=?,payload=?,state='SPEC_APPROVED',
                               annotation_state='SPEC_APPROVED',latest_attempt=NULL,updated_at=? WHERE id=?""",
                            (snapshot, task["position"], payload_json, now(), task["id"]),
                        )
                        self.event(task["id"], "approval_retained_rerun_required", {
                            "snapshot": snapshot, "previous_snapshot": row["snapshot"],
                            "changed_variables": retained_approvals[task["id"]],
                        })
                        continue
                    prior = None
                    if row["spec"] is not None:
                        prior = {
                            "spec": json.loads(row["spec"]),
                            "spec_hash": row["spec_hash"],
                            "approved_at": row["approved_at"],
                            "previous_snapshot": row["snapshot"],
                            "changed_components": self._diff_components(old_payload, task),
                        }
                    self.db.execute(
                        """UPDATE task SET snapshot=?,position=?,payload=?,spec=NULL,spec_hash=NULL,
                           approved_at=NULL,state='NEEDS_SPEC',annotation_state='NEEDS_SPEC',
                           latest_attempt=NULL,prior_spec=?,updated_at=? WHERE id=?""",
                        (snapshot, task["position"], payload_json, canonical(prior) if prior else None, now(), task["id"]),
                    )
                    self.event(task["id"], "task_preprocessed", {
                        "snapshot": snapshot, "previous_snapshot": row["snapshot"],
                        "had_prior_spec": prior is not None,
                    })
                    continue
                self.db.execute(
                    """INSERT INTO task(id,snapshot,position,payload,state,annotation_state,updated_at)
                       VALUES(?,?,?,?,?,?,?)""",
                    (task["id"], snapshot, task["position"], payload_json, "NEEDS_SPEC", "NEEDS_SPEC", now()),
                )
                self.event(task["id"], "task_preprocessed", {"snapshot": snapshot})

    def save_spec(self, task_id, spec, spec_hash):
        with self.db:
            self.db.execute(
                "UPDATE task SET spec=?,spec_hash=?,approved_at=NULL,state='SPEC_READY',annotation_state='SPEC_READY',latest_attempt=NULL,updated_at=? WHERE id=?",
                (canonical(spec), spec_hash, now(), task_id),
            )
            self.event(task_id, "spec_proposed", {"spec_hash": spec_hash})

    def record_supplemental_evidence(self, task_id, spec_hash, added_sources):
        with self.db:
            self.event(task_id, "supplemental_evidence", {"spec_hash": spec_hash, "added_sources": added_sources})

    def supplemental_evidence(self, task):
        if not task.get("spec_hash"):
            return []
        rows = self.db.execute(
            """SELECT payload FROM event WHERE task_id=? AND kind='supplemental_evidence'
               AND json_extract(payload,'$.spec_hash')=? ORDER BY id ASC""",
            (task["id"], task["spec_hash"]),
        ).fetchall()
        result = []
        for row in rows:
            payload = json.loads(row["payload"])
            for entry in payload.get("added_sources") or []:
                if entry not in result:
                    result.append(entry)
        return result

    def _apply_review_revision(self, task_id, base_hash, revision):
        new_hash = revision["spec_hash"]
        self.db.execute("UPDATE task SET spec=?,spec_hash=?,latest_attempt=NULL WHERE id=?",
                        (canonical(revision["spec"]), new_hash, task_id))
        self.event(task_id, "spec_edited_by_user", {"base_spec_hash": base_hash, "spec_hash": new_hash,
                   "actor": "localhost-review", "fields": revision["fields"]})
        return new_hash

    def approve(self, task_id, spec_hash, actor, *, approved_at=None, archive_sha256=None,
                comment="", revision=None, base_max_attempts=None):
        task = self.task(task_id)
        if task["spec_hash"] != spec_hash or not task["spec"]:
            raise HarnessError("SPEC_CHANGED", "规格已变化，请重新读取完整规格并确认当前 Hash。")
        if task["approved_at"]:
            return
        timestamp = approved_at or now()
        with nullcontext() if self.db.in_transaction else self.db:
            if revision is not None:
                spec_hash = self._apply_review_revision(task_id, spec_hash, revision)
            self.db.execute(
                "UPDATE task SET approved_at=?,state='SPEC_APPROVED',annotation_state='SPEC_APPROVED',updated_at=? WHERE id=?",
                (timestamp, timestamp, task_id),
            )
            spec = revision["spec"] if revision is not None else task["spec"]
            treatment = (spec.get("analysis") or {}).get("treatment") or {}
            event = {"spec_hash": spec_hash, "actor": actor, "snapshot": task["snapshot"],
                     "treatment": {key: treatment[key] for key in ("dataset", "variable") if key in treatment}}
            if base_max_attempts is not None:
                event["base_max_attempts"] = base_max_attempts
            if archive_sha256:
                event["archive_sha256"] = archive_sha256
            if comment:
                event["comment"] = comment
            self.event(task_id, "spec_confirmed_by_user", event)

    def _approval_event(self, task_id, spec_hash=None):
        query = "SELECT id,payload FROM event WHERE task_id=? AND kind='spec_confirmed_by_user'"
        args = [task_id]
        if spec_hash is not None:
            query += " AND json_extract(payload,'$.spec_hash')=?"
            args.append(spec_hash)
        return self.db.execute(query + " ORDER BY id DESC LIMIT 1", args).fetchone()

    def approval_record(self, task):
        row = self._approval_event(task["id"], task.get("spec_hash")) if task.get("spec_hash") else None
        return json.loads(row["payload"]) if row else {}

    def budget_start(self, task_id):
        # Restoring a removed tracker entry begins a new task lifecycle.
        return self.db.execute("""SELECT MAX(at) FROM event WHERE task_id=? AND kind='task_preprocessed'
                               AND json_extract(payload,'$.resurrected')=1""", (task_id,)).fetchone()[0] or ""

    def approved_attempt_limit(self, task, language, default):
        if not task.get("approved_at"):
            return default
        event = self._approval_event(task["id"], task["spec_hash"])
        base = json.loads(event["payload"]).get("base_max_attempts", default) if event else default
        row = self.db.execute("""SELECT MAX(json_extract(payload,'$.limit')) FROM event
            WHERE task_id=? AND kind='attempt_limit_extended' AND id>?
            AND json_extract(payload,'$.language')=? AND json_extract(payload,'$.spec_hash')=?""",
            (task["id"], event["id"] if event else 0, language, task["spec_hash"])).fetchone()
        return max(base, row[0] or 0)

    def last_approved_spec(self, task, state):
        from .common import read_json

        event = self._approval_event(task["id"])
        if not event:
            return None
        record = json.loads(event["payload"])
        if "treatment" in record:
            return {"analysis": {"treatment": record["treatment"]}}
        spec_hash = record["spec_hash"]
        if spec_hash == task.get("spec_hash"):
            return task["spec"]
        prior = task.get("prior_spec") or {}
        if spec_hash == prior.get("spec_hash"):
            return prior.get("spec")
        # Older approvals contain only a hash. Use the archived proposal for that exact version.
        path = state / "shell_annotations" / f"{task['id']}.{spec_hash}.json"
        if path.is_file() and not path.is_symlink():
            return read_json(path)
        return None

    def spec_approval_feedback(self, task):
        return self.approval_record(task).get("comment") if task["approved_at"] else None

    def request_spec_changes(self, task_id, spec_hash, comment, *, revision=None):
        with nullcontext() if self.db.in_transaction else self.db:
            if revision is not None:
                spec_hash = self._apply_review_revision(task_id, spec_hash, revision)
            self.db.execute(
                "UPDATE task SET state='SPEC_CHANGES_REQUESTED',annotation_state='SPEC_CHANGES_REQUESTED',updated_at=? WHERE id=?",
                (now(), task_id),
            )
            self.event(task_id, "spec_changes_requested", {"spec_hash": spec_hash, "comment": comment})

    def spec_review_feedback(self, task):
        if task["state"] != "SPEC_CHANGES_REQUESTED":
            return None
        row = self.db.execute(
            "SELECT payload FROM event WHERE task_id=? AND kind='spec_changes_requested' ORDER BY id DESC LIMIT 1",
            (task["id"],),
        ).fetchone()
        return json.loads(row["payload"])["comment"] if row else None

    def begin_attempt(self, attempt_id, task_id, fingerprint, code_hash, directory, report=None):
        with self.db:
            self.db.execute("INSERT INTO attempt VALUES(?,?,?,?,?,?,?,?,?)",
                            (attempt_id, task_id, fingerprint, code_hash, "RUNNING", str(directory), canonical(report) if report else None, now(), None))
            self.db.execute("UPDATE task SET state='CODING',latest_attempt=?,updated_at=? WHERE id=?", (attempt_id, now(), task_id))
            self.event(task_id, "attempt_started", {"attempt_id": attempt_id, "code_hash": code_hash})

    def finish_attempt(self, attempt_id, task_id, report):
        with self.db:
            self.db.execute("UPDATE attempt SET state=?,report=?,finished_at=? WHERE id=?",
                            (report["status"], canonical(report), now(), attempt_id))
            self.db.execute("UPDATE task SET state=?,latest_attempt=?,updated_at=? WHERE id=?",
                            (report["status"], attempt_id, now(), task_id))
            self.event(task_id, "attempt_finished", {"attempt_id": attempt_id, "status": report["status"]})
