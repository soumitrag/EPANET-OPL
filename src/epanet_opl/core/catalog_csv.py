"""Read pipe-catalog rows and optional unit metadata from CSV headers.

Header aliases allow columns in any order. Numeric fields are checked during
parsing; the catalog model later enforces engineering constraints such as
positive diameters and duplicate options. The metadata helper interprets
diameter, roughness and price units without changing the source file.
Dependencies: Python's ``csv``, ``io`` and ``pathlib`` modules.
"""

import csv
import io
from pathlib import Path

_ALIASES = {
    "material": "material",
    "diameter": "diameter",
    "dia": "diameter",
    "roughness": "roughness",
    "cost": "cost",
    "costpermetre": "cost",
    "costpermeter": "cost",
    "costperm": "cost",
    "costperfoot": "cost",
    "costperfeet": "cost",
    "costperft": "cost",
}
_REQUIRED = ("material", "diameter", "roughness", "cost")


def _key(header: str) -> str:
    # "Diameter (mm)" -> "diameter"; "Cost per metre" -> "costpermetre"
    base = header.split("(")[0]
    return _ALIASES.get("".join(ch for ch in base.lower() if ch.isalpha()), "")


def parse_catalog_csv(text: str) -> list[tuple[str, str, str, str]]:
    """Return (material, diameter, roughness, cost) text rows. Raises ValueError listing every problem.

    The first row must name Material, Diameter, Roughness and Cost; column order is free.
    Numbers are validated here, but the
    catalog rules (positive values, no duplicates) are applied when the rows are loaded as a catalog.
    """
    rows = [row for row in csv.reader(io.StringIO(text.lstrip("﻿"))) if any(c.strip() for c in row)]
    if not rows:
        raise ValueError("the file is empty")
    # Resolve the first occurrence of each recognized header to its actual index.
    columns: dict[str, int] = {}
    for index, header in enumerate(rows[0]):
        name = _key(header)
        if name and name not in columns:
            columns[name] = index
    missing = [name for name in _REQUIRED if name not in columns]
    if missing:
        raise ValueError(
            "the first row must be a header with columns Material, Diameter, Roughness and Cost "
            f"(missing: {', '.join(missing)})"
        )
    # Collect row errors together so the user can repair the CSV in one pass.
    result: list[tuple[str, str, str, str]] = []
    errors: list[str] = []
    for number, row in enumerate(rows[1:], start=2):
        try:
            cells = [row[columns[name]].strip() for name in _REQUIRED]
        except IndexError:
            errors.append(f"line {number}: too few columns")
            continue
        # Keep the original text for the editor; verify numeric fields are parseable.
        for name, cell in zip(_REQUIRED[1:], cells[1:], strict=True):
            try:
                float(cell)
            except ValueError:
                errors.append(f"line {number}: {name} {cell!r} is not a number")
        result.append((cells[0], cells[1], cells[2], cells[3]))
    if errors:
        raise ValueError("; ".join(errors))
    if not result:
        raise ValueError("the file has a header but no pipe rows")
    return result


def read_catalog_csv(path: str | Path) -> list[tuple[str, str, str, str]]:
    return parse_catalog_csv(Path(path).read_text(encoding="utf-8-sig"))


def catalog_header_metadata(headers: list[str]) -> tuple[str, str, str]:
    """Extract optional units and formula from column headers, with legacy defaults."""
    # Historical CSV files may omit unit metadata; retain their legacy defaults.
    diameter_unit = ""
    formula = "H-W"
    cost_unit = "m"
    for header in headers:
        key = _key(header)
        text = header.casefold().replace(" ", "")
        if key == "diameter":
            if "(mm)" in text:
                diameter_unit = "mm"
            elif "(in)" in text or "(inch)" in text or "(inches)" in text:
                diameter_unit = "in"
        elif key == "roughness":
            if "d-w" in text or "darcy-weisbach" in text or "(mm)" in text:
                formula = "D-W"
            elif "c-m" in text or "manning" in text:
                formula = "C-M"
        elif key == "cost" and any(part in text for part in ("perfoot", "perfeet", "perft", "/ft", "/foot")):
            cost_unit = "ft"
    return diameter_unit, formula, cost_unit


def read_catalog_csv_metadata(path: str | Path) -> tuple[str, str, str]:
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream)
        for row in rows:
            if any(cell.strip() for cell in row):
                return catalog_header_metadata(row)
    raise ValueError("the file is empty")
