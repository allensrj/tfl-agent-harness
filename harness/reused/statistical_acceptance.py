"""Compare display outputs against independently calculated expectations."""

from __future__ import annotations

import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, StrictStr

Cell = StrictStr | StrictInt | StrictFloat | None


class ExpectedRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    where: dict[str, Cell] = Field(min_length=1)
    cells: dict[str, Cell] = Field(min_length=1)


class ExpectedReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    analysis_method: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
    parameter: str | None = None
    header_n: dict[str, int] = Field(default_factory=dict)
    rows: list[ExpectedRow] = Field(default_factory=list)


class StatisticalAcceptance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1]
    reference: str = Field(min_length=1, max_length=256)
    reports: dict[str, ExpectedReport] = Field(min_length=1)


def same_cell(actual, expected: Cell) -> bool:
    if expected is None:
        return actual is None or isinstance(actual, float) and math.isnan(actual)
    if isinstance(expected, str):
        return isinstance(actual, str) and actual.strip() == expected.strip()
    return isinstance(actual, (int, float)) and math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-12)


def verify_expected_values(data: dict, headers: dict[str, str], expected: ExpectedReport) -> dict[str, int]:
    for column, count in expected.header_n.items():
        header = headers.get(column, "")
        match = re.search(r"\bN\s*=\s*(\d+)\b", header, re.I)
        if count < 0 or match is None or int(match[1]) != count:
            raise ValueError(f"独立数值验收的表头分母不符：{column}")

    checked_cells = set()
    number_of_rows = len(next(iter(data.values()))) if data else 0
    for ordinal, row in enumerate(expected.rows, 1):
        missing = (row.where.keys() | row.cells.keys()) - data.keys()
        if missing:
            raise ValueError(f"独立数值验收引用不存在的列：{sorted(missing)}")
        matches = [
            i for i in range(number_of_rows)
            if all(same_cell(data[column][i], value) for column, value in row.where.items())
        ]
        if len(matches) != 1:
            raise ValueError(f"独立数值验收的第 {ordinal} 项须唯一定位一行")
        for column, value in row.cells.items():
            if not same_cell(data[column][matches[0]], value):
                raise ValueError(f"独立数值验收的第 {ordinal} 项数据格不符：{column}")
            checked_cells.add((matches[0], column))
    return {"cells": len(checked_cells), "headers": len(expected.header_n)}
