"""Legacy/shared validation helpers.

RowTableModel now performs its hot-path validation internally so bulk unit
edits do not repeatedly call the old row-by-row validator.  This module remains
for legacy item-sheet callers and as a simple validation reference.
"""

VALIDATORS_PATCH_VERSION = "v53_legacy_label"

from typing import Any

class CellError:
    def __init__(self, row: int, key: str, message: str):
        self.row = row
        self.key = key
        self.message = message

def validate_cell(key: str, value: Any, row_values: dict, all_rows: list[dict]) -> str | None:
    # Required and uniqueness for ID
    if key == "type":
        if not value or not str(value).strip():
            return "ID (type) is required."
        for r in all_rows:
            if r is row_values:
                continue
            if r.get("type") == value:
                return "ID must be unique."

    # Accuracy fields: integers only (no range guard)
    if key in ("accuracy.auto", "accuracy.snap", "accuracy.aimed"):
        if value in ("", None):
            return None
        try:
            int(value)
        except Exception:
            return "Must be an integer."

    # Common numeric fields: integers only (no range guard)
    if key in ("weight", "costBuy"):
        if value in ("", None):
            return None
        try:
            int(value)
        except Exception:
            return "Must be an integer."

    return None

def row_errors(row_index: int, row: dict, all_rows: list[dict]) -> list[CellError]:
    errs: list[CellError] = []
    for key, value in row.items():
        if key.startswith("_"):
            continue
        msg = validate_cell(key, value, row, all_rows)
        if msg:
            errs.append(CellError(row_index, key, msg))
    if not row.get("type"):
        errs.append(CellError(row_index, "type", "ID (type) is required."))
    return errs
