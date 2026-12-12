"""Researcher command to set the ceiling for one approved annotation and language."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harness.common import HarnessError, ProjectLock
from harness.project import Project
from harness.service import active_task, attempt_limit
from harness.store import Store


def extend(project, table, language, revision, limit):
    with ProjectLock(project.state):
        store = Store(project.state)
        try:
            task = active_task(project, store, table)
            if not task["approved_at"] or task["spec_hash"] != revision:
                raise HarnessError("STALE_APPROVAL", "请核对当前表的已批准标注版本。")
            current = attempt_limit(project, store, task, language)
            if not current <= limit <= 20:
                raise HarnessError("INVALID_LIMIT", f"该版本当前上限为 {current}，可追加至 20。")
            if current != limit:
                with store.db:
                    store.event(table, "attempt_limit_extended", {"language": language, "spec_hash": revision,
                                "previous_limit": current, "limit": limit})
        finally:
            store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("table")
    parser.add_argument("language", choices=["r", "sas"])
    parser.add_argument("revision")
    parser.add_argument("limit", type=int, help="新的累计尝试上限，最大 20")
    args = parser.parse_args()
    try:
        extend(Project(args.project), args.table, args.language, args.revision, args.limit)
    except HarnessError as exc:
        parser.exit(1, exc.message + "\n")
    print(f"{args.table} {args.language.upper()} {args.revision} 上限为 {args.limit}。")
