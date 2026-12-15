"""Create synthetic study materials. No real subject data, model, or Docker needed."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def demo_program(code, language="r"):
    """Attach the methodology record for the synthetic age table used in smoke tests."""
    from harness.reused.program_header import program_header_contract

    header = program_header_contract("01_14_1_1", language, title="the age table", population="Safety Set",
                                     host_context={"model": "GPT-6"})
    details = (
        "Select ADSL subjects with SAFFL = 'Y', keyed by USUBJID.",
        "Use distinct ADSL subjects per TRT01A arm (Placebo and Active) for header N.",
        "Summarize AGE with n, mean (SD), median, minimum and maximum.",
        "Use ironclad TFL rounding for the display XPT and landscape PDF.",
    )
    text = header["template"]
    for prompt, detail in zip(header["required_notes"].values(), details):
        text = text.replace(f"<{prompt}>", detail)
    return text + "\n" + code


def create_demo(directory: Path):
    import pandas as pd
    import pyreadstat
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from harness.common import atomic_json
    from harness.project import initialize

    directory = directory.resolve()
    if directory.exists() and any(directory.iterdir()):
        raise ValueError("Demo 目录必须不存在或为空，避免覆盖材料。")
    initialize(str(directory), study_id="synthetic-demo")
    df = pd.DataFrame({"USUBJID": [f"SYN-{i:03d}" for i in range(1, 9)],
                       "SAFFL": ["Y"] * 8, "TRT01A": ["Placebo"] * 4 + ["Active"] * 4,
                       "AGE": [40., 50., 60., 70., 30., 40., 50., 60.],
                       "SEX": ["F", "M", "F", "M", "F", "M", "F", "M"]})
    pyreadstat.write_xport(df, directory / "data/adsl.xpt", table_name="ADSL", file_format_version=5)
    (directory / "tracker/tracker.csv").write_text(
        "Table Number,Table Title,Source,category\n14.1.1,Demographics - Age,ADSL,demography\n")
    doc = Document()
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = section.page_height, section.page_width
    doc.add_paragraph("Table 14.1.1 Demographics - Age")
    table = doc.add_table(rows=1, cols=3)
    for cell, value in zip(table.rows[0].cells, ["Statistic", "Placebo (N = xx)", "Active (N = xx)"]):
        cell.text = value
    for label, fmt in [("n", "xx"), ("Mean (SD)", "xx.x (xx.x)"), ("Median", "xx.x"), ("Min, Max", "xx, xx")]:
        row = table.add_row()
        for cell, value in zip(row.cells, [label, fmt, fmt]):
            cell.text = value
    doc.add_paragraph("Source data: ADSL")
    doc.add_paragraph("Safety population. Age in years.")
    doc.save(directory / "shell/shell.docx")
    variables = "".join(f'<ItemRef ItemOID="IT.{name}" Mandatory="Yes"/>' for name in df.columns)
    definitions = "".join(f'<ItemDef OID="IT.{name}" Name="{name}" DataType="{"float" if name == "AGE" else "text"}" Length="40"><Description><TranslatedText>{name}</TranslatedText></Description></ItemDef>' for name in df.columns)
    (directory / "define/define.xml").write_text(
        '<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" xmlns:def="http://www.cdisc.org/ns/def/v2.1">'
        '<Study OID="SYN"><MetaDataVersion OID="MDV.SYN">'
        f'<ItemGroupDef OID="IG.ADSL" Name="ADSL">{variables}</ItemGroupDef>{definitions}'
        '</MetaDataVersion></Study></ODM>')
    spec = {"schema_version": "1.0", "tfl_id": "01_14_1_1", "family": "demography",
            "analysis": {"datasets": ["ADSL"], "subject_key": "USUBJID", "count_unit": "distinct_subject",
                         "population": {"dataset": "ADSL", "variable": "SAFFL", "values": ["Y"]},
                         "treatment": {"dataset": "ADSL", "variable": "TRT01A"},
                         "denominator": "Unique safety subjects by actual treatment",
                         "methods": "AGE nonmissing n, mean (sample SD), median, min and max; one decimal for mean/SD/median",
                         "missing_rule": "Exclude missing AGE from each age statistic; NE when unavailable",
                         "total_rule": "No total column"},
            "display": {"title": "Demographics - Age", "orientation": "landscape",
                        "footnotes": ["Safety population. Age in years."], "allow_all_zero": False},
            "sources": [{"field": k, "source": "SYNTHETIC_DEMO_SPEC", "location": "demo-shell_annotation.json: analysis." + k}
                        for k in ["population", "treatment", "denominator", "methods", "missing_rule", "total_rule"]],
            "questions": []}
    spec.update(
        table_summary="按实际治疗组汇总安全人群的年龄。",
        source_datasets=[{"file_name":"adsl.xpt", "sas_member":"ADSL", "role":"analysis"}],
        column_variables=[{"variable":"TRT01A", "dataset":"ADSL", "label":"实际治疗组", "usage":"按实际治疗组分列"}],
        row_definitions=[{"row_label":label, "variables":["AGE"], "condition":{"op":"not_missing","variable":"AGE"}}
                         for label in ("n","Mean (SD)","Median","Min, Max")],
        filter_variables=[{"variable":"SAFFL","dataset":"ADSL","condition":{"op":"eq","variable":"SAFFL","value":"Y"},
                           "reason":"纳入安全人群"}],
        counting_method={"subject_key":"USUBJID","numerator":"各组年龄非缺失的唯一受试者人数",
                         "denominator":spec["analysis"]["denominator"],"overall":spec["analysis"]["total_rule"]},
        uncertainties=[],
    )
    atomic_json(directory / "demo-shell_annotation.json", spec)
    print(directory)
    return directory


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    create_demo(parser.parse_args().directory)
