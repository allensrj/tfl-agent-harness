"""Preview or explicitly apply study snapshot retention. No agent/MCP entry point."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harness.common import HarnessError
from harness.project import Project
from harness.snapshots import retention


def main():
    parser = argparse.ArgumentParser(description="预览过期快照，保留当前、最近版本和在用依赖。")
    parser.add_argument("study", type=Path)
    parser.add_argument("--keep", type=int, default=3)
    parser.add_argument("--apply", metavar="PREVIEW_TOKEN", help="确认永久删除预览中的历史快照")
    args = parser.parse_args()
    try:
        plan = retention(Project(args.study), keep=args.keep, apply_token=args.apply)
    except (HarnessError, OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))
    print(json.dumps(plan, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
