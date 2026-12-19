"""Stable, bounded repair hints shared by direct, rendered and batch checks."""


class ValidationIssue(ValueError):
    def __init__(self, code, message, *, causes=(), target="program", **details):
        super().__init__(message)
        self.details = dict(code=code, repair_target=target, possible_causes=list(causes), **details)


def output_issue(exc, *, report_id=None, listing=False):
    from .runner import _redact_diagnostic
    cells = getattr(exc, "cells", None)
    check = "display_cell_format" if cells else "report_validation" if report_id else "OUTPUT_CHECK_ERROR"
    detail = getattr(exc, "details", {})
    message = _redact_diagnostic(str(exc))
    if cells and listing:
        cells = [{k: v for k, v in cell.items() if k in {"output_row", "column", "row_id", "expected"}}
                 for cell in cells]
        message = "Listing 格式不符，按 cells 的行列和格式检查。为保护受试者，已省略原值。"
    return {"check": check, "severity": "error", "message": message,
            "code": check.upper(), "repair_target": "program_or_report",
            **({"report_id": report_id} if report_id else {}),
            **({"cells": cells} if cells else {}), **detail}
