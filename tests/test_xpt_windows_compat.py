"""Regression tests for Windows UCRT EINVAL on pre-1970 XPT v5 header timestamps (Issue #1)."""
from __future__ import annotations

import errno
from pathlib import Path

import pandas as pd
import pyreadstat
import pytest

from harness.common import file_hash, read_xport
from harness.diagnostics import output_issue
from harness.materials import dataset_schema
from harness.sas_workflow import consolidate_sections


def _write_opensas_style_xpt(path: Path, df: pd.DataFrame, *, table_name: str = "final") -> Path:
    """Write a valid XPT v5 and rewrite library/member header timestamps to OpenSAS 0.9.1's 01JAN60 pattern."""
    pyreadstat.write_xport(df, str(path), table_name=table_name, file_format_version=5)
    raw = bytearray(path.read_bytes())
    raw[144:160] = b" 01JAN60:00:00:0"
    raw[160:176] = b"01JAN60:00:00:00"
    raw[464:480] = b" 01JAN60:00:00:0"
    raw[480:496] = b"01JAN60:00:00:00"
    path.write_bytes(raw)
    return path


def _install_windows_einval_simulator(monkeypatch) -> list[str]:
    real_read_xport = pyreadstat.read_xport
    seen_paths: list[str] = []

    def simulated_read_xport(filename, **kwargs):
        seen_paths.append(str(filename))
        raw = Path(filename).read_bytes()
        for off in (144, 160, 464, 480):
            if len(raw) >= off + 16 and b"60:" in raw[off:off + 16]:
                raise OSError(errno.EINVAL, "Invalid argument")
        return real_read_xport(filename, **kwargs)

    monkeypatch.setattr(pyreadstat, "read_xport", simulated_read_xport)
    return seen_paths


def test_read_xport_recovers_from_windows_einval_on_pre1970_header(tmp_path, monkeypatch):
    df = pd.DataFrame({"ROW": ["n", "Mean (SD)"], "COL1": ["10", "55.0 (12.3)"]})
    xpt = _write_opensas_style_xpt(tmp_path / "final.xpt", df)
    before_hash = file_hash(xpt)

    seen = _install_windows_einval_simulator(monkeypatch)
    data, meta = read_xport(xpt, output_format="dict", disable_datetime_conversion=True)

    assert len(seen) == 2
    assert data == {"ROW": ["n", "Mean (SD)"], "COL1": ["10", "55.0 (12.3)"]}
    assert meta.creation_time.year == 1970 and meta.creation_time.day == 2
    assert meta.modification_time.year == 1970 and meta.modification_time.day == 2
    assert file_hash(xpt) == before_hash


def test_materials_dataset_schema_and_consolidate_sections_recover_under_windows_einval(tmp_path, monkeypatch):
    df_meta = pd.DataFrame({"SAFFL": ["Y", "Y"], "AGE": [40.0, 50.0]})
    meta_xpt = _write_opensas_style_xpt(tmp_path / "adsl.xpt", df_meta, table_name="adsl")
    df1 = pd.DataFrame({"ROW": ["n", "Mean"], "A": ["4", "55.0"]})
    df2 = pd.DataFrame({"ROW": ["n", "Mean"], "A": ["4", "54.0"]})
    primary = _write_opensas_style_xpt(tmp_path / "final.xpt", df1)
    locf = _write_opensas_style_xpt(tmp_path / "locf.xpt", df2, table_name="locf")

    _install_windows_einval_simulator(monkeypatch)

    schema = dataset_schema(meta_xpt, file_hash(meta_xpt))
    assert schema["sas_member"] == "adsl"
    assert schema["row_count"] == 2
    assert [v["name"] for v in schema["variables"]] == ["SAFFL", "AGE"]

    from reportlab.pdfgen.canvas import Canvas

    pdf1 = tmp_path / "primary.pdf"
    pdf2 = tmp_path / "locf.pdf"
    for pdf in (pdf1, pdf2):
        c = Canvas(str(pdf))
        c.drawString(72, 720, pdf.stem)
        c.save()

    render_dir = tmp_path / "rendered"
    render_dir.mkdir()
    out = consolidate_sections(render_dir, [("primary", pdf1, primary), ("locf", pdf2, locf)])
    assert out["pdf"].is_file() and out["xpt"].is_file()
    merged, _ = read_xport(out["xpt"], output_format="dict", disable_datetime_conversion=True)
    assert merged["RPTID"] == ["primary", "primary", "locf", "locf"]


def test_read_xport_preserves_non_xpt_and_non_einval_oserrors(tmp_path, monkeypatch):
    bogus = tmp_path / "not_xpt.bin"
    bogus.write_bytes(b"plain text, not an xpt header")
    monkeypatch.setattr(
        pyreadstat, "read_xport",
        lambda filename, **kwargs: (_ for _ in ()).throw(OSError(errno.EINVAL, "Invalid argument")),
    )
    with pytest.raises(OSError) as exc_einval:
        read_xport(bogus)
    assert exc_einval.value.errno == errno.EINVAL

    xpt = _write_opensas_style_xpt(tmp_path / "locked.xpt", pd.DataFrame({"A": [1]}))
    monkeypatch.setattr(
        pyreadstat, "read_xport",
        lambda filename, **kwargs: (_ for _ in ()).throw(OSError(errno.EACCES, "Permission denied")),
    )
    with pytest.raises(OSError) as exc_eacces:
        read_xport(xpt)
    assert exc_eacces.value.errno == errno.EACCES


def test_output_issue_classifies_oserror_as_environment_io_error():
    issue = output_issue(OSError(errno.EINVAL, "Invalid argument"), report_id="primary")
    assert issue["check"] == "output_io_error"
    assert issue["code"] == "OUTPUT_IO_ERROR"
    assert issue["repair_target"] == "environment"
    assert issue["report_id"] == "primary"
    assert "OSError" in issue["message"]
