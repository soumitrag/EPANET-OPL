"""Import design and existing pipe sets from Excel workbook worksheets.

Each populated sheet supplies metadata and a Material/Diameter/Roughness/Cost
table. ``read_catalog_workbook`` validates all sheets, rejects duplicate names
within a set type, and returns ``ImportedPipeSet`` records only after checking
the whole workbook. Blank sheets and instruction sheets are skipped.

The workbook is opened both with cached values and with formulas: the latter
identifies the template's dynamic roughness header even without a cached value.
Prices and Darcy-Weisbach roughness are converted into catalog storage units.
Dependencies: openpyxl, standard-library path/ZIP tools, and the project's
catalog, CSV metadata, inventory-name and existing-pipe-set modules.
"""

from dataclasses import dataclass
from pathlib import Path
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet.worksheet import Worksheet

from epanet_opl.core.catalog import METRES_PER_FOOT, CatalogEntry, PipeCatalog
from epanet_opl.core.catalog_csv import catalog_header_metadata
from epanet_opl.core.catalog_store import clean_set_name
from epanet_opl.core.existing_pipe_sets import ExistingPipeSet

ROUGHNESS_HEADER_FORMULA = (
    '=IF($B$5="H-W","Roughness H-W C",'
    'IF($B$3="in","Roughness D-W (millifeet)","Roughness D-W (mm)"))'
)

_REQUIRED = ("material", "diameter", "roughness", "cost")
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


@dataclass(frozen=True)
class ImportedPipeSet:
    name: str
    catalog: PipeCatalog | ExistingPipeSet
    effective_date: str = ""


def _column_name(value: object) -> str:
    if value == ROUGHNESS_HEADER_FORMULA:
        return "roughness"
    text = str(value or "").split("(")[0]
    key = "".join(char for char in text.casefold() if char.isalpha())
    if key in {"roughnesshwc", "roughnessdw"}:
        return "roughness"
    return _ALIASES.get(key, "")


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _parse_sheet(sheet: Worksheet, formula_sheet: Worksheet) -> ImportedPipeSet | None:
    title = sheet.title
    rows = list(sheet.iter_rows(values_only=True))
    formula_rows = list(formula_sheet.iter_rows(values_only=True))
    metadata: dict[str, str] = {}
    header_row: int | None = None
    columns: dict[str, int] = {}
    # Metadata precedes the table; find the header instead of assuming a fixed row.
    for row_number, row in enumerate(rows, start=1):
        key = "".join(char for char in _cell_text(row[0] if row else "").casefold() if char.isalpha())
        if key in {"setname", "currencycode", "currency", "diameterunit", "priceeffectivedate",
                   "roughnessformula", "costunit", "settype"}:
            metadata[key] = _cell_text(row[1] if len(row) > 1 else "")
        found: dict[str, int] = {}
        for index, value in enumerate(row):
            if (
                row_number <= len(formula_rows)
                and index < len(formula_rows[row_number - 1])
                and formula_rows[row_number - 1][index] == ROUGHNESS_HEADER_FORMULA
            ):
                value = ROUGHNESS_HEADER_FORMULA
            name = _column_name(value)
            if name and name not in found:
                found[name] = index
        if all(name in found for name in _REQUIRED):
            header_row = row_number
            columns = found
            break
    if header_row is None:
        if not any(any(value is not None for value in row) for row in rows):
            return None
        raise ValueError(f"sheet {title!r}: could not find Material, Diameter, Roughness and Cost headers")

    # Existing sets contain hydraulic specifications, not purchase costs.
    set_type = (metadata.get("settype") or "New").casefold()
    if set_type not in {"new", "existing"}:
        raise ValueError(f"sheet {title!r}: set type must be New or Existing")
    is_existing = set_type == "existing"
    entries: list[CatalogEntry] = []
    errors: list[str] = []
    for row_number, row in enumerate(rows[header_row:], start=header_row + 1):
        values = [_cell_text(row[columns[name]] if columns[name] < len(row) else "") for name in _REQUIRED]
        if not any(values[:3]) and (is_existing or not values[3]):
            continue
        material, diameter_text, roughness_text, cost_text = values
        try:
            entries.append(
                CatalogEntry(
                    material, float(diameter_text), float(roughness_text),
                    0.0 if is_existing else float(cost_text),
                )
            )
        except ValueError:
            errors.append(f"row {row_number}: diameter, roughness and cost must be numbers")
    if errors:
        raise ValueError(f"sheet {title!r}: " + "; ".join(errors))
    if not entries:
        return None
    currency = metadata.get("currencycode", metadata.get("currency", "")).strip()
    diameter_unit = metadata.get("diameterunit", "").strip()
    if not currency and not is_existing:
        raise ValueError(f"sheet {title!r}: enter a currency code in the workbook metadata")
    if diameter_unit.casefold() not in {"mm", "in"}:
        raise ValueError(f"sheet {title!r}: diameter unit must be mm or in")
    header = [_cell_text(value) for value in rows[header_row - 1]]
    formula_header = formula_rows[header_row - 1][columns["roughness"]]
    dynamic_header = formula_header == ROUGHNESS_HEADER_FORMULA
    roughness_header = header[columns["roughness"]].casefold().replace(" ", "")
    # A cached formula value can describe a previously selected unit, so use
    # the current metadata rather than treating that cached text as authoritative.
    if dynamic_header:
        header[columns["roughness"]] = "Roughness"
        roughness_header = ""
    elif _column_name(header[columns["roughness"]]) == "roughness":
        if "d-w" in roughness_header:
            header[columns["roughness"]] = "Roughness (D-W)"
        elif "h-w" in roughness_header:
            header[columns["roughness"]] = "Roughness (H-W)"
    header_diameter_unit, header_formula, header_cost_unit = catalog_header_metadata(header)
    formula = (metadata.get("roughnessformula") or header_formula).strip().upper()
    cost_unit = (metadata.get("costunit") or header_cost_unit).strip().casefold()
    cost_header = header[columns["cost"]].casefold().replace(" ", "")
    # Explicit header units and sheet metadata must not contradict each other.
    if header_diameter_unit and header_diameter_unit != diameter_unit.casefold():
        raise ValueError(f"sheet {title!r}: diameter header and metadata units disagree")
    if (
        metadata.get("roughnessformula")
        and any(part in roughness_header for part in ("h-w", "hazen", "d-w", "darcy", "c-m", "manning", "(mm)"))
        and formula != header_formula
    ):
        raise ValueError(f"sheet {title!r}: roughness header and metadata formulas disagree")
    if (
        metadata.get("costunit")
        and any(part in cost_header for part in ("per", "/m", "/ft", "/foot"))
        and cost_unit != header_cost_unit
    ):
        raise ValueError(f"sheet {title!r}: cost header and metadata units disagree")
    if ("millifeet" in roughness_header or "millifoot" in roughness_header) and (
        formula != "D-W" or diameter_unit.casefold() != "in"
    ):
        raise ValueError(f"sheet {title!r}: millifeet roughness requires D-W and inch diameters")
    # Internal prices use metres; retain the entered per-foot value for display.
    if cost_unit == "ft":
        entries = [
            CatalogEntry(
                e.material, e.diameter, e.roughness, e.cost_per_metre / METRES_PER_FOOT,
                e.cost_per_metre,
            )
            for e in entries
        ]
    # The US template expresses D-W roughness in thousandths of a foot;
    # the catalog model stores that roughness in millimetres.
    if formula == "D-W" and diameter_unit.casefold() == "in" and (
        dynamic_header or "millifeet" in roughness_header or "millifoot" in roughness_header
    ):
        entries = [
            CatalogEntry(e.material, e.diameter, e.roughness * METRES_PER_FOOT,
                         e.cost_per_metre, e.cost_per_foot)
            for e in entries
        ]
    name = clean_set_name(metadata.get("setname") or title)
    try:
        if is_existing:
            catalog = ExistingPipeSet(name, tuple(entries), diameter_unit.casefold(), formula, cost_unit)
        else:
            catalog = PipeCatalog(currency, tuple(entries), diameter_unit.casefold(), formula, cost_unit)
    except ValueError as exc:
        raise ValueError(f"sheet {title!r}: {exc}") from exc

    return ImportedPipeSet(name, catalog, metadata.get("priceeffectivedate", ""))


def read_catalog_workbook(path: str | Path) -> list[ImportedPipeSet]:
    """Read each populated worksheet as a pipe set; the workbook is fully validated before return."""
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, OSError, ValueError) as exc:
        raise ValueError(f"could not read Excel workbook: {exc}") from exc
    try:
        # Open a second view because cached values alone cannot identify formulas.
        formula_workbook = load_workbook(path, read_only=True, data_only=False)
    except (BadZipFile, InvalidFileException, OSError, ValueError) as exc:
        workbook.close()
        raise ValueError(f"could not read Excel workbook: {exc}") from exc
    try:
        # Aggregate sheet errors before returning any imported sets.
        imported: list[ImportedPipeSet] = []
        seen: set[tuple[bool, str]] = set()
        errors: list[str] = []
        for sheet in workbook.worksheets:
            if sheet.title.casefold() in {"instructions", "readme"}:
                continue
            try:
                pipe_set = _parse_sheet(sheet, formula_workbook[sheet.title])
            except ValueError as exc:
                errors.append(str(exc))
                continue
            if pipe_set is None:
                continue
            key = (isinstance(pipe_set.catalog, ExistingPipeSet), pipe_set.name.casefold())
            if key in seen:
                errors.append(f"duplicate pipe set name {pipe_set.name!r} in workbook")
            else:
                seen.add(key)
                imported.append(pipe_set)
        if errors:
            raise ValueError("; ".join(errors))
        if not imported:
            raise ValueError("the workbook contains no populated pipe-set sheets")
        return imported
    finally:
        workbook.close()
        formula_workbook.close()
