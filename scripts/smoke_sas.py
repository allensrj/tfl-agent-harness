"""Exercise both SAS reports and independent acceptance against a real OpenSAS image."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harness.common import HarnessError, atomic_json, file_hash, read_json
from harness.service import dispatch
from scripts.create_demo import create_demo, demo_program

PROGRAM = demo_program("""
libname src xport '/work/input_file/Dataset/adsl.xpt';
data work.safety;
  set src.pilot;
  if SAFFL='Y';
run;
proc means data=work.safety nway noprint;
  class TRT01A;
  var AGE;
  output out=work.stats n=NN mean=MN std=SD median=MD min=LO max=HI;
run;
data work.a;
  set work.stats(rename=(NN=NA MN=MA SD=SA MD=DA LO=LA HI=HA));
  where TRT01A='Placebo';
  keep NA MA SA DA LA HA;
run;
data work.b;
  set work.stats(rename=(NN=NB MN=MB SD=SB MD=DB LO=LB HI=HB));
  where TRT01A='Active';
  keep NB MB SB DB LB HB;
run;
data work.display;
  length ROW A B $80;
  set work.a;
  set work.b;
  ROW='n'; A=strip(put(NA,8.)); B=strip(put(NB,8.)); output;
  ROW='Mean (SD)';
  A=cats(put(MA,8.1),' (',put(SA,8.1),')');
  B=cats(put(MB,8.1),' (',put(SB,8.1),')');
  A=tranwrd(A,'(', ' ('); B=tranwrd(B,'(', ' ('); output;
  ROW='Median'; A=strip(put(DA,8.1)); B=strip(put(DB,8.1)); output;
  ROW='Min, Max';
  A=catx(', ',put(LA,8.),put(HA,8.)); B=catx(', ',put(LB,8.),put(HB,8.)); output;
  keep ROW A B NA NB;
run;
libname first xport '/work/output/data/final.xpt';
data first.final; set work.display; run;
libname second xport '/work/output/data/copy.xpt';
data second.final; set work.display; run;
""".strip(), "sas")


def run(directory):
    import pyreadstat
    from pypdf import PdfReader

    root = create_demo(directory)
    data_path = root / "data/adsl.xpt"
    data, _ = pyreadstat.read_xport(data_path)
    pyreadstat.write_xport(data, data_path, table_name="PILOT", file_format_version=5)
    tfl_id = "01_14_1_1"

    def call(operation, **payload):
        return dispatch(str(root), operation, payload)

    call("preprocess")
    parsed = call("get-task", tfl_id=tfl_id)
    assert parsed["task"]["schemas"]["ADSL"]["sas_member"] == "PILOT"
    spec = read_json(root / "demo-shell_annotation.json")
    saved = call("save-spec", tfl_id=tfl_id, spec=spec)
    call("approve-spec", tfl_id=tfl_id, spec_hash=saved["spec_hash"], actor="synthetic-regression-fixture")
    fixture = {"header_n": {"A": 4, "B": 4}, "rows": [
        {"where": {"ROW": row}, "cells": {"A": a, "B": b}} for row, a, b in [
            ("n", "4", "4"), ("Mean (SD)", "55.0 (12.9)", "45.0 (12.9)"),
            ("Median", "55.0", "45.0"), ("Min, Max", "40, 70", "30, 60"),
        ]
    ]}
    acceptance = {"schema_version": 1, "reference": "Independent synthetic fixture", "reports": {
        "primary": fixture, "copy": fixture,
    }}
    path = root / "intermediate" / "analysis_acceptance" / f"{tfl_id}.json"
    atomic_json(path, acceptance)
    report_spec = {
        "title": spec["display"]["title"], "orientation": "landscape", "footnotes": spec["display"]["footnotes"],
        "columns": [{"name": "ROW", "label": "Statistic"},
                    {"name": "A", "label": "Placebo (N = {N})", "header_n": {"column": "NA"}},
                    {"name": "B", "label": "Active (N = {N})", "header_n": {"column": "NB"}}],
    }
    config = dict(tfl_id=tfl_id, spec_hash=saved["spec_hash"], language="sas", report_spec=report_spec,
                  additional_reports=[{"id": "copy", "xpt": "copy.xpt", "title": "Demographics - Age (copy)"}])
    incomplete = call("submit", code=PROGRAM.split("libname second")[0], **config)
    assert incomplete["status"] == "AUTO_CHECK_FAILED" and incomplete["failure_stage"] == "outputs", incomplete
    passed = call("submit", code=PROGRAM, **config)
    assert passed["status"] == "AUTO_VALIDATED", passed
    stats = passed["output_check"]["statistical_acceptance"]
    assert stats["status"] == "passed" and (stats["cells"], stats["headers"]) == (16, 4), stats
    assert set(passed["artifacts"]) == {"sas", "pdf", "xpt"}
    assert passed["section_order"] == ["primary", "copy"]
    pages = PdfReader(passed["artifacts"]["pdf"]["path"]).pages
    assert len(pages) == 2
    for page in pages:
        assert page.mediabox.width > page.mediabox.height
        text = " ".join(page.extract_text().split())
        assert "55.0 (12.9)" in text and "45.0 (12.9)" in text, text
    table, _ = pyreadstat.read_xport(passed["artifacts"]["xpt"]["path"])
    assert table["RPTID"].tolist() == ["primary"] * 4 + ["copy"] * 4
    bundle = call("merge", language="sas")
    assert [entry["report_id"] for entry in bundle["entries"]] == ["primary"]
    assert bundle["entries"][0]["pages"] == 2
    acceptance["reports"]["copy"] = {**fixture, "header_n": {"A": 5}}
    atomic_json(path, acceptance)
    failed = call("revalidate", tfl_id=tfl_id, language="sas")
    assert failed["status"] == "AUTO_CHECK_FAILED" and failed["failure_stage"] == "outputs", failed
    assert failed["source_run_id"] == passed["attempt_id"] == failed["validated_attempt"]
    assert all(file_hash(Path(a["path"])) == a["sha256"] for a in passed["artifacts"].values())
    try:
        call("merge", language="sas")
    except HarnessError as error:
        assert error.code == "BUNDLE_QC_CHANGED"
    else:
        raise AssertionError("A stale version bypassed the updated QC manifest")
    acceptance["reports"]["copy"] = fixture
    atomic_json(path, acceptance)
    revalidated = call("revalidate", tfl_id=tfl_id, language="sas")
    assert revalidated["status"] == "AUTO_VALIDATED" and revalidated["source_run_id"] == passed["attempt_id"], revalidated
    print(json.dumps({"passed": True, "study": str(root), "statistical_checks": stats,
                      "verified_run": revalidated["attempt_id"], "merged_reports": len(bundle["entries"])}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path, help="New or empty synthetic study directory")
    run(parser.parse_args().directory)
