"""Regression tests covering harness bugs uncovered in the 2026-12-21 OpenCode benchmark forensics."""
from pathlib import Path

import pandas as pd
import pyreadstat
import pytest

from harness import rule_checks
from harness.common import HarnessError
from harness.launcher import prepare_for_agent
from harness.reused.display_diagnostics import check_parameter_digits
from harness.reused.sas_data_steps import data_step_errors
from harness.reused.sas_reports import static_sas, validate_display_row_labels
from harness.reused.shell_parser import (
    SHELL_LAYOUT_VERSION,
    ShellTable,
    column_header_parts,
    column_header_row_groups,
    column_identity,
    record_to_dict,
)
from harness.reused.statistical_checks import check_statistical_relationships
from harness.diagnostics import ValidationIssue
from scripts.create_demo import create_demo


def test_shell_parser_joins_same_cell_multiline_treatment_headers():
    assert SHELL_LAYOUT_VERSION >= 6
    matrix = [
        [
            "Characteristic",
            "Pembrolizumab +\nPemetrexed + Platinum\n(N=xxx)\nn (%)",
            "Placebo +\nPemetrexed + Platinum\n(N=xxx)\nn (%)",
            "Overall\n(N=xxx)\nn (%)",
        ],
        ["Age", "xx (xx.x)", "xx (xx.x)", "xx (xx.x)"],
    ]
    record = ShellTable(
        sequence=1,
        table_number="14.1.1",
        raw_title="Table 14.1.1 Baseline Characteristics",
        title_text="Baseline Characteristics",
        part=None,
        population="ITT",
        matrix=matrix,
        header_rows=1,
        row_label_columns=1,
    )
    assert record.treatment_groups == [
        "Pembrolizumab + Pemetrexed + Platinum",
        "Placebo + Pemetrexed + Platinum",
        "Overall",
    ]
    payload = record_to_dict(record)
    assert [c["validation_label"] for c in payload["table"]["columns"][1:]] == [
        "Pembrolizumab + Pemetrexed + Platinum",
        "Placebo + Pemetrexed + Platinum",
        "Overall",
    ]
    # Also verify fallback flat-parts continuation joining when row_groups=None.
    flat_parts = column_header_parts(matrix, 1)
    assert column_identity(flat_parts[1])[0] == "Pembrolizumab + Pemetrexed + Platinum"
    assert column_identity(flat_parts[2])[0] == "Placebo + Pemetrexed + Platinum"
    # Multi-row header with spanner above group must still keep only nearest group.
    grouped_matrix = [
        ["", "Baseline", "Baseline"],
        ["Visit", "Control", "Active"],
        ["", "(N = xx)", "(N = xx)"],
        ["", "Low", "Low"],
    ]
    parts = column_header_parts(grouped_matrix, 4)
    rg = column_header_row_groups(grouped_matrix, 4)
    assert column_identity(parts[1], row_groups=rg[1]) == ("Control", "Control Low")
    assert column_identity(parts[2], row_groups=rg[2]) == ("Active", "Active Low")


def test_opencode_permissions_allow_tool_output_and_deny_web(tmp_path, monkeypatch):
    root = create_demo(tmp_path / "study")
    custom_xdg = tmp_path / "xdg-data"
    monkeypatch.setenv("XDG_DATA_HOME", str(custom_xdg))
    prepare_for_agent("opencode", root)
    import json

    cfg = json.loads((root / "opencode.json").read_text(encoding="utf-8"))
    perms = cfg["permission"]
    assert perms["grep"] == "deny"
    assert perms["glob"] == "deny"
    assert perms["websearch"] == "deny"
    assert perms["webfetch"] == "deny"
    ext = perms["external_directory"]
    assert isinstance(ext, dict)
    assert ext["*"] == "deny"
    default_out = str(Path.home() / ".local" / "share" / "opencode" / "tool-output") + "/**"
    xdg_out = str(custom_xdg / "opencode" / "tool-output") + "/**"
    assert ext[default_out] == "allow"
    assert ext[xdg_out] == "allow"
    assert perms["read"][default_out] == "allow"
    assert perms["read"][xdg_out] == "allow"
    assert perms["read"]["data/**"] == "deny"
    assert perms["read"][".tfl/**"] == "deny"


def _base_payload(rows=None, header_spans=None, define=None, schemas=None, col_count=3):
    rows = rows or [{"cells": ["Any AE"] + ["xx (xx.x)"] * (col_count - 1)}]
    table = {"column_count": col_count, "row_label_columns": 1, "rows": rows}
    if header_spans is not None:
        table["header_spans"] = header_spans
    schemas = schemas or {"ADSL": {"variables": [{"name": "USUBJID"}, {"name": "SAFFL"}, {"name": "TRT01A"}]}}
    return {"shell": {"table": table}, "schemas": schemas, "define": define or {}}


def test_qc_rules_reject_shared_numerator_and_non_spanning_denom():
    spec = {
        "analysis": {
            "datasets": ["ADSL"],
            "subject_key": "USUBJID",
            "qc_rules": {
                "cohorts": {"overall": {"dataset": "ADSL"}},
                "cells": [
                    {"row_id": "row_0", "column": 1, "numerator": "overall", "denominator_ref": "overall", "format": "n_pct"},
                    {"row_id": "row_0", "column": 2, "numerator": "overall", "denominator_ref": "overall", "format": "n_pct"},
                ],
            },
        }
    }
    with pytest.raises(HarnessError, match="不能共用同一 numerator"):
        rule_checks.rules_for(spec, _base_payload())

    spec["analysis"]["qc_rules"]["cells"] = [
        {"column": 1, "denominator_ref": "overall", "format": "header_n"},
        {"column": 2, "denominator_ref": "overall", "format": "header_n"},
    ]
    with pytest.raises(HarnessError, match="非跨列分母"):
        rule_checks.rules_for(spec, _base_payload())

    # Inside a spanning N= header (colspan=2), sharing denominator_ref IS allowed.
    spans = [{"row": 0, "col": 1, "colspan": 2, "rowspan": 1, "text": "Control (N=xx)"}]
    rules = rule_checks.rules_for(spec, _base_payload(header_spans=spans))
    assert len(rules.cells) == 2


def test_qc_rules_reject_repeating_template_prefix_and_unmapped_coded_categories(tmp_path):
    rows = [
        {"cells": ["Negative – n (%)", "xx", "xx"]},
        {"cells": ["Grade 3", "xx", "xx"]},
        {"cells": ["Negative – n (%)", "xx", "xx"]},
        {"cells": ["Grade 3", "xx", "xx"]},
    ]
    spec = {
        "analysis": {
            "datasets": ["ADSL"],
            "subject_key": "USUBJID",
            "qc_rules": {
                "cohorts": {"c": {"dataset": "ADSL"}},
                "cells": [
                    {
                        "row_id": "row_1",
                        "column": 1,
                        "numerator": "c",
                        "format": "count_only",
                        "preceding_labels": ["Negative – n (%)"],
                    }
                ],
            },
        }
    }
    with pytest.raises(HarnessError, match="重复出现 2 次"):
        rule_checks.rules_for(spec, _base_payload(rows=rows))

    # Coded variable paired with description variable (*CD + non-CD) must reject without label_map.
    define = {
        "datasets": [{
            "name": "ADLB",
            "variables": [{
                "name": "PARAMCD",
                "codelist_items": [{"code": "ALT", "decode": "Alanine Aminotransferase"}],
            }],
        }]
    }
    schemas = {"ADLB": {"variables": [{"name": "USUBJID"}, {"name": "PARAMCD"}, {"name": "PARAM"}]}}
    cat_spec = {
        "analysis": {
            "datasets": ["ADLB"],
            "subject_key": "USUBJID",
            "qc_rules": {
                "cohorts": {"c": {"dataset": "ADLB"}},
                "categories": [{"cohort": "c", "variable": "PARAMCD", "stub": 1}],
            },
        }
    }
    with pytest.raises(HarnessError, match="编码变量"):
        rule_checks.rules_for(cat_spec, _base_payload(define=define, schemas=schemas, col_count=2))

    # Non-*CD coded variable (SEX) whose decodes appear in Shell stub while codes do not.
    sex_define = {
        "datasets": [{
            "name": "ADSL",
            "variables": [{
                "name": "SEX",
                "codelist_items": [
                    {"code": "F", "decode": "Female"},
                    {"code": "M", "decode": "Male"},
                ],
            }],
        }]
    }
    sex_rows = [{"cells": ["Female", "xx"]}, {"cells": ["Male", "xx"]}]
    sex_spec = {
        "analysis": {
            "datasets": ["ADSL"],
            "subject_key": "USUBJID",
            "qc_rules": {
                "cohorts": {"c": {"dataset": "ADSL"}},
                "categories": [{"cohort": "c", "variable": "SEX", "stub": 1}],
            },
        }
    }
    sex_schemas = {"ADSL": {"variables": [{"name": "USUBJID"}, {"name": "SEX"}]}}
    with pytest.raises(HarnessError, match="label_map"):
        rule_checks.rules_for(sex_spec, _base_payload(rows=sex_rows, define=sex_define, schemas=sex_schemas, col_count=2))

    # Adding label_map resolves the error and maps raw codes during compute().
    sex_spec["analysis"]["qc_rules"]["categories"][0]["label_map"] = {"F": "Female", "M": "Male"}
    rules = rule_checks.rules_for(sex_spec, _base_payload(rows=sex_rows, define=sex_define, schemas=sex_schemas, col_count=2))
    xpt = tmp_path / "adsl.xpt"
    pyreadstat.write_xport(pd.DataFrame({"USUBJID": ["1", "2", "3"], "SEX": ["F", "M", "F"]}), xpt, file_format_version=5)
    counts = rule_checks.compute(rules, "USUBJID", {"ADSL": xpt})
    assert counts["categories", 0] == {"Female": 2, "Male": 1}


def test_qc_positions_and_verify_actionable_messages():
    payload = _base_payload(rows=[{"cells": ["n", "xx"]}], col_count=2)
    # 0 hits
    raw = {
        "cohorts": {"c": {"dataset": "ADSL"}},
        "cells": [{"format": "count_only", "column": 1, "row_id": "row_0", "numerator": "c", "preceding_labels": ["Missing"]}],
    }
    spec = {"analysis": {"datasets": ["ADSL"], "subject_key": "USUBJID", "qc_rules": raw}}
    rules = rule_checks.rules_for(spec, payload)
    frame = {"ROW": ["Day 1", "n", "Day 2", "n"], "C": ["", "1", "", "2"]}
    with pytest.raises(ValueError, match="无法唯一定位展开行.*0 命中"):
        rule_checks.verify(rules, {"c": (1, 1)}, "primary", frame, list(frame), {}, payload["shell"])

    # Missing preceding_labels
    rules.cells[0].preceding_labels = []
    with pytest.raises(ValueError, match="无法唯一定位展开行.*未提供 preceding_labels"):
        rule_checks.verify(rules, {"c": (1, 1)}, "primary", frame, list(frame), {}, payload["shell"])

    # >1 hits
    rules.cells[0].preceding_labels = ["Day 1"]
    frame2 = {"ROW": ["Day 1", "n", "Day 1", "n"], "C": ["", "1", "", "2"]}
    with pytest.raises(ValueError, match="无法唯一定位展开行.*命中了 2 处"):
        rule_checks.verify(rules, {"c": (1, 1)}, "primary", frame2, list(frame2), {}, payload["shell"])

    # 100% missing categories hints coded variable without leaking values
    cat_rules = rule_checks.RuleSet.model_validate({
        "cohorts": {"c": {"dataset": "ADSL"}},
        "categories": [{"cohort": "c", "variable": "SEX", "stub": 1}],
    })
    out = {"ROW": ["Female", "Male"], "C": ["1", "2"]}
    with pytest.raises(ValueError, match="编码变量"):
        rule_checks.verify(cat_rules, {("categories", 0): {"F": 1, "M": 2}}, "primary", out, list(out), {}, payload["shell"])


def test_sas_static_guards_retain_truncation_and_many_to_many_merge():
    bad_retain = """
    data wide;
      retain g1 g2;
      g1 = '';
      g2 = '';
      if grp = 1 then g1 = catx(' ', '0.1', '(0.2)');
      if grp = 2 then g2 = '1.23';
    run;
    """
    errs = static_sas(bad_retain)
    assert any("RETAIN" in e and "$1" in e for e in errs), errs

    good_retain = """
    data wide;
      length g1 g2 $200;
      retain g1 g2;
      g1 = '';
      g2 = '';
      if grp = 1 then g1 = catx(' ', '0.1', '(0.2)');
      if grp = 2 then g2 = '1.23';
    run;
    """
    assert not any("$1" in e for e in static_sas(good_retain))

    bad_merge = """
    data popg;
      set work.adsl;
      grp = 1; output;
      grp = 3; output;
    run;
    proc sort data=work.adae out=ae0; by studyid usubjid; run;
    proc sort data=popg; by studyid usubjid; run;
    data ae_all;
      merge popg(in=a) ae0(in=b);
      by studyid usubjid;
      if a;
    run;
    """
    m_errs = static_sas(bad_merge)
    assert any("多对多 MERGE" in e for e in m_errs), m_errs

    # Mutually exclusive if/else output must NOT trigger multi_out.
    safe_branch = """
    data popg;
      set work.adsl;
      if trt = 'A' then output;
      else output;
    run;
    proc sort data=work.adae out=ae0; by studyid usubjid; run;
    data ae_all;
      merge popg(in=a) ae0(in=b);
      by studyid usubjid;
      if a;
    run;
    """
    assert not any("多对多 MERGE" in e for e in data_step_errors(safe_branch.lower()))


def test_diagnostics_show_actual_value_and_nearby_labels():
    with pytest.raises(ValueError, match=r"实际值='0'.*\$1"):
        check_parameter_digits(
            {"ROW": ["ALT", "  Mean (SD)"], "C1": ["", "0"]},
            ["ROW", "C1"],
            1,
            "Use d = 1 for ALT.",
            [("ALT", "ALT (U/L)")],
            {"mean (sd)"},
        )

    shell = {
        "table": {
            "column_count": 2,
            "row_label_columns": 1,
            "rows": [
                {"is_header": True, "cells": ["Row", "Arm"]},
                {"is_header": False, "cells": ["Baseline", "xx"]},
                {"is_header": False, "cells": ["Alanine Aminotransferase - change from baseline", "xx"]},
            ],
        }
    }
    with pytest.raises(ValidationIssue) as exc_info:
        validate_display_row_labels(
            {"ROW": ["Baseline", ",  - change from baseline"], "C1": ["1", "2"]},
            ["ROW", "C1"],
            shell,
            annotation={},
        )
    assert exc_info.value.details["code"] == "ROW_MISSING"
    assert ", - change from baseline" in exc_info.value.details["nearby_labels"]


def test_statistical_checks_bounded_unassigned_arm_vs_overall():
    shell = {
        "title": {"text": "Summary of Adverse Events"},
        "table": {
            "row_label_columns": 1,
            "columns": [
                {"header": "Row"},
                {"header": "Pembrolizumab (N=421)"},
                {"header": "Placebo (N=189)"},
                {"header": "Overall (N=616)"},
            ],
        },
    }
    display = {"check_subject_counts": True, "check_group_totals": True}
    group_limits = {"A1": 421, "A2": 189, "OV": 616}

    # Valid case: gap = 6 == unassigned_bound (616 - 421 - 189 = 6).
    valid_data = {"ROW": ["Any AE"], "A1": ["350 (83.1)"], "A2": ["135 (71.4)"], "OV": ["491 (79.7)"]}
    check_statistical_relationships(valid_data, list(valid_data), shell, display, group_limits=group_limits)

    # Broken case mimicking Study D SAS many-to-many merge drop (140 + 87 = 227 vs Overall 491).
    broken_data = {"ROW": ["Any AE"], "A1": ["140 (33.3)"], "A2": ["87 (46.0)"], "OV": ["491 (79.7)"]}
    with pytest.raises(ValidationIssue) as exc_info:
        check_statistical_relationships(broken_data, list(broken_data), shell, display, group_limits=group_limits)
    assert exc_info.value.details["code"] == "GROUP_TOTAL_MISMATCH"

    # Crossover context disables bounded-unassigned enforcement.
    crossover_shell = {**shell, "title": {"text": "Crossover Period 1 Summary"}}
    check_statistical_relationships(broken_data, list(broken_data), crossover_shell, display, group_limits=group_limits)


def test_sas_note_diagnostics_surfaces_invalid_argument_without_leaking_values():
    from harness.runner import sas_note_diagnostics

    log = (
        "NOTE: Invalid argument to function INPUT.\n"
        "NOTE: COL0=01-701-1023 COL3=ERYTHEMA _ERROR_=1 _N_=1\n"
    )
    notes = sas_note_diagnostics(log)
    by_code = {n["code"]: n for n in notes}
    assert "SAS_INVALID_ARGUMENT" in by_code
    assert by_code["SAS_INVALID_ARGUMENT"]["severity"] == "error"
    assert "Invalid argument to function INPUT" in by_code["SAS_INVALID_ARGUMENT"]["message"]
    assert "SAS_DATA_STEP_ERROR" in by_code
    assert "Invalid argument to function INPUT" in by_code["SAS_DATA_STEP_ERROR"]["message"]
    rendered = str(notes)
    assert "01-701-1023" not in rendered
    assert "ERYTHEMA" not in rendered


def test_sas_static_guards_dead_post_output_assign_and_set_point():
    bad_post_out = """
    data work.popg;
      set adam.adsl;
      if TRT01A = 'Pembrolizumab' then GRPC = 1;
      else GRPC = 2;
      output;
      GRPC = 3;
      output;
      ONE = 1;
      keep USUBJID GRPC ONE;
    run;
    """
    errs = static_sas(bad_post_out)
    assert any("ONE" in e and "OUTPUT" in e for e in errs), errs

    good_pre_out = """
    data work.popg;
      set adam.adsl;
      ONE = 1;
      if TRT01A = 'Pembrolizumab' then GRPC = 1;
      else GRPC = 2;
      output;
      GRPC = 3;
      output;
      keep USUBJID GRPC ONE;
    run;
    """
    assert not any("OUTPUT" in e for e in static_sas(good_pre_out))

    retained_after_out = """
    data work.acc;
      set adam.adsl;
      retain cnt;
      output;
      cnt = 1;
    run;
    """
    assert not any("OUTPUT" in e for e in static_sas(retained_after_out))

    bad_point = """
    data work.final;
      set work.dnwide;
      do i = 1 to 10;
        set work.wide point=i;
        output;
      end;
      stop;
    run;
    """
    p_errs = static_sas(bad_point)
    assert any("POINT=" in e for e in p_errs), p_errs

    good_merge = """
    data work.final;
      merge work.shell_rows work.wide;
      by ROWID;
    run;
    """
    assert not any("POINT=" in e for e in static_sas(good_merge))


def test_validate_programming_note_parameters_rejects_dummy_empty_headers():
    from harness.reused.sas_reports import validate_programming_note_parameters

    schemas = {
        "ADLB": {
            "analysis_catalog": {
                "parameters": {
                    "values": [
                        {"PARAMCD": "HGB", "PARAM": "Hemoglobin"},
                        {"PARAMCD": "WBC", "PARAM": "Leukocytes"},
                        {"PARAMCD": "ANC", "PARAM": "Neutrophils"},
                        {"PARAMCD": "LYMPH", "PARAM": "Lymphocytes"},
                        {"PARAMCD": "PLT", "PARAM": "Platelets"},
                    ]
                }
            }
        }
    }
    shell = {
        "programming_note": "Select ADLB PARAMCD in this order (HGB, WBC, ANC, LYMPH, PLT).",
        "table": {
            "row_label_columns": 1,
            "rows": [
                {"is_header": True, "cells": ["Parameter", "Arm"]},
                {"cells": ["Hemoglobin at baseline", "xx"]},
                {"cells": ["  n", "xx"]},
            ],
        },
    }
    dummy_data = {
        "col0": [
            "Hemoglobin at baseline",
            "  n",
            "Leukocytes at baseline",
            "Neutrophils at baseline",
            "Lymphocytes at baseline",
            "Platelets at baseline",
        ],
        "col1": ["", "421", "", "", "", ""],
    }
    with pytest.raises(ValueError, match="空标题行"):
        validate_programming_note_parameters(dummy_data, ["col0", "col1"], shell, schemas)

    complete_zero_ok = {
        "col0": [
            "Hemoglobin at baseline", "  n",
            "Leukocytes at baseline", "  n",
            "Neutrophils at baseline", "  n",
            "Lymphocytes at baseline", "  n",
            "Platelets at baseline", "  n",
        ],
        "col1": ["", "421", "", "0", "", "0", "", "0", "", "0"],
    }
    assert validate_programming_note_parameters(complete_zero_ok, ["col0", "col1"], shell, schemas) == 5


def test_sas_macros_invalid_count_categories():
    text = Path("SAS/tfl_macros.sas").read_text(encoding="utf-8")
    for reason in (
        "missing_n",
        "negative_or_nonint_n",
        "nonint_dn",
        "n_exceeds_dn",
    ):
        assert f"TFL_INVALID_COUNT out=&out reason={reason}" in text
    for reason in (
        "missing_e",
        "nonint_e",
        "nonzero_e_when_n_zero",
        "e_lt_n",
    ):
        assert f"TFL_INVALID_EVENT_COUNT out=&out reason={reason}" in text
    for line in text.splitlines():
        if "TFL_INVALID_COUNT" in line or "TFL_INVALID_EVENT_COUNT" in line:
            assert "&n" not in line and "&dn" not in line and "&e" not in line, line
