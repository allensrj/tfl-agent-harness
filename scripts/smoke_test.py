"""Actual Docker/R regression with synthetic data. Makes no model API requests."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.create_demo import create_demo, demo_program
from harness.common import read_json
from harness.project import HARNESS_ROOT
from harness.service import dispatch


def run(directory):
    import pyreadstat
    root = create_demo(directory)
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    saved = dispatch(str(root), "save-spec", {"tfl_id": "01_14_1_1", "spec": spec})
    confirmed = {"tfl_id": "01_14_1_1", "spec_hash": saved["spec_hash"], "actor": "synthetic-regression-fixture"}
    dispatch(str(root), "approve-spec", confirmed)
    failed = dispatch(str(root), "submit", {**confirmed, "code": demo_program('stop("Intentional regression failure")')})
    assert failed["status"] == "AUTO_CHECK_FAILED" and failed["failure_stage"] == "r_execution", failed
    code = (HARNESS_ROOT / "references/r/demography/baseline.R").read_text().replace("baseline.R", "01_14_1_1.R", 1)
    passed = dispatch(str(root), "submit", {**confirmed, "code": code})
    assert passed["status"] == "AUTO_VALIDATED", passed
    data, _ = pyreadstat.read_xport(passed["artifacts"]["xpt"]["path"], output_format="dict")
    assert data["GROUP1"] == ["4", "55.0 (12.9)", "55.0", "40, 70"], data
    assert data["GROUP2"] == ["4", "45.0 (12.9)", "45.0", "30, 60"], data
    bundle = dispatch(str(root), "merge", {})
    result = {"passed": True, "project_root": str(root), "failed_attempt": failed["attempt_id"],
              "validated_attempt": passed["attempt_id"], "environment": passed["environment"],
              "artifacts": passed["artifacts"], "bundle": bundle,
              "checks": ["actual R failure", "actual R repair", "PDF acceptance", "known synthetic XPT statistics", "PDF merge"]}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path, help="New/empty synthetic study directory")
    run(parser.parse_args().directory)
