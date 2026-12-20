"""Read CSV/XLSX/XLSM trackers without executing formulas or VBA."""
from __future__ import annotations

import csv
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

EXTENSIONS = {".csv", ".xlsx", ".xlsm"}
MAX_ROWS = 100_000
MAX_COLUMNS = 256
HEADER_SCAN_ROWS = 10


@dataclass
class Tracker:
    headers: list[str]
    rows: list[dict[str, str]]
    sheet: str | None = None


def _value(value: Any, number_format: str = "") -> str:
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        fmt = (number_format or "").split(";")[0].strip()
        if re.fullmatch(r"0+", fmt) and float(value).is_integer():
            return str(int(value)).zfill(len(fmt))
        decimal_match = re.fullmatch(r"0+\.(0+)", fmt)
        if decimal_match:
            decimals = len(decimal_match.group(1))
            return f"{float(value):.{decimals}f}"
        return str(int(value)) if float(value).is_integer() else str(value)
    return str(value).strip()


def _header_row_index(rows_preview: list[list[str]], number_columns: tuple[str, ...]) -> int | None:
    targets = {header_key(c) for c in number_columns}
    for idx, cells in enumerate(rows_preview):
        if any(header_key(cell) in targets for cell in cells):
            return idx
    return None


def header_key(name: str) -> str:
    return " ".join(name.casefold().replace("_", " ").split())


def programming_note(tracker):
    return next((str(v or "") for k, v in (tracker or {}).items() if header_key(k) == "programming note"), "")


def _records(
    headers: list[str],
    values: list[list[str]],
    sheet: str | None = None,
    *,
    number_columns: tuple[str, ...] = ("table number",),
) -> Tracker:
    if len(headers) > MAX_COLUMNS or len(values) > MAX_ROWS:
        raise ValueError("Tracker 超过行列数量上限")
    populated = [h for h in headers if h]
    if len(populated) != len(set(map(header_key, populated))):
        raise ValueError("Tracker 存在重复列名")
    targets = {header_key(c) for c in number_columns}
    number_key = next((h for h in populated if header_key(h) in targets), "Table Number")
    rows = []
    seen = set()
    for index, items in enumerate(values, 2):
        if not any(items):
            continue
        row = {h: (items[i] if i < len(items) else "") for i, h in enumerate(headers) if h}
        number = row.get(number_key, "")
        if number and number in seen:
            raise ValueError(f"Tracker 第 {index} 行存在重复 {number_key}：{number}")
        if number:
            seen.add(number)
        rows.append(row)
    return Tracker(headers, rows, sheet)


def read_tracker(path: Path, sheet: str | None = None, *, number_columns=("table number",)) -> Tracker:
    path = Path(path)
    if path.suffix.lower() not in EXTENSIONS:
        raise ValueError("Tracker 必须是 CSV、XLSX 或 XLSM")
    if path.is_symlink():
        raise ValueError("Tracker 不允许符号链接")
    if path.suffix.lower() == ".csv":
        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.reader(handle)
            all_rows: list[list[str]] = []
            for row in reader:
                all_rows.append([s.strip() for s in row])
                if len(all_rows) > MAX_ROWS + HEADER_SCAN_ROWS:
                    raise ValueError("Tracker 超过行数上限")
        if not all_rows:
            return _records([], [], number_columns=number_columns)
        header_idx = _header_row_index(all_rows[:HEADER_SCAN_ROWS], number_columns)
        if header_idx is None:
            header_idx = 0
        return _records(all_rows[header_idx], all_rows[header_idx + 1 :], number_columns=number_columns)

    from openpyxl import load_workbook

    with zipfile.ZipFile(path) as archive:
        if sum(entry.file_size for entry in archive.infolist()) > 128 * 1024 * 1024:
            raise ValueError("Excel 展开大小超过 128MB")
    workbook = load_workbook(path, read_only=True, data_only=False, keep_links=False)
    cached = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        if sheet and sheet not in workbook.sheetnames:
            raise ValueError(f"工作表不存在：{sheet}")

        def sheet_header_idx(name: str) -> int | None:
            preview = [
                [_value(c.value) for c in row]
                for row in workbook[name].iter_rows(max_row=HEADER_SCAN_ROWS)
            ]
            return _header_row_index(preview, number_columns)

        if sheet:
            candidates = [(sheet, sheet_header_idx(sheet) or 0)]
        else:
            candidates = [
                (name, idx)
                for name in workbook.sheetnames
                if (idx := sheet_header_idx(name)) is not None
            ]
        if len(candidates) != 1:
            names = [name for name, _ in candidates] or workbook.sheetnames
            raise ValueError("请选择一个含 Table Number 的工作表：" + ", ".join(names))
        sheet, header_idx = candidates[0]
        ws, values_ws = workbook[sheet], cached[sheet]
        if (ws.max_row or 0) > MAX_ROWS + HEADER_SCAN_ROWS + 1 or (ws.max_column or 0) > MAX_COLUMNS:
            raise ValueError("Tracker 超过行列数量上限")
        matrix = []
        for cells, cached_cells in zip(ws.iter_rows(), values_ws.iter_rows()):
            if len(matrix) > MAX_ROWS + HEADER_SCAN_ROWS or len(cells) > MAX_COLUMNS:
                raise ValueError("Tracker 超过行列数量上限")
            row = []
            for cell, cached_cell in zip(cells, cached_cells):
                value = cell.value
                if cell.data_type == "f":
                    if cached_cell.value is None:
                        raise ValueError(f"{sheet}!{cell.coordinate} 公式没有缓存值，请在 Excel 保存为值后上传")
                    value = cached_cell.value
                row.append(_value(value, cell.number_format))
            matrix.append(row)
        headers = matrix[header_idx] if header_idx < len(matrix) else []
        body = matrix[header_idx + 1 :] if header_idx + 1 < len(matrix) else []
        return _records(headers, body, sheet, number_columns=number_columns)
    finally:
        workbook.close()
        cached.close()
