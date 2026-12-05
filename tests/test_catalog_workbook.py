"""Test importing design and existing pipe sets from Excel workbooks.

Tests create temporary worksheets with openpyxl and check sheet naming,
metadata, units, duplicate names, formulas and invalid entries. They exercise
the importer without changing the catalog inventory. Dependencies: pytest,
openpyxl and the core workbook/existing-set modules.
"""

from pathlib import Path

import pytest
from openpyxl import Workbook

from epanet_opl.core.catalog_workbook import read_catalog_workbook
from epanet_opl.core.existing_pipe_sets import ExistingPipeSet


def _add_set(workbook: Workbook, sheet_name: str, set_name: str, cost: int) -> None:
    sheet = workbook.create_sheet(sheet_name)
    sheet.append(["Set name", set_name])
    sheet.append(["Currency code", "USD"])
    sheet.append(["Diameter unit", "mm"])
    sheet.append(["Price effective date", "June 2027"])
    sheet.append([])
    sheet.append(["Material", "Diameter (mm)", "Roughness", "Cost per metre"])
    sheet.append(["DI", 100, 130, cost])
    sheet.append(["DI", 150, 130, cost + 5])


def test_reads_multiple_named_sheets_and_skips_blank_template(tmp_path: Path) -> None:
    workbook = Workbook()
    # A blank template and an instructions sheet are not imported as sets.
    workbook.active.title = "PipeSetTemplate"
    workbook.active.append(["Set name", ""])
    workbook.active.append(["Currency code", ""])
    workbook.active.append(["Diameter unit", ""])
    workbook.active.append(["Price effective date", ""])
    workbook.active.append([])
    workbook.active.append(["Material", "Diameter", "Roughness", "Cost per metre"])
    workbook.create_sheet("Instructions")
    _add_set(workbook, "HDPE-PE60", "HDPE-PE60", 10)
    _add_set(workbook, "AC50", "AC50", 20)
    path = tmp_path / "sets.xlsx"
    workbook.save(path)

    sets = read_catalog_workbook(path)

    assert [pipe_set.name for pipe_set in sets] == ["HDPE-PE60", "AC50"]
    assert sets[0].catalog.diameter_unit == "mm"
    assert sets[0].catalog.entries[0].cost_per_metre == 10
    assert sets[0].effective_date == "June 2027"
    assert sets[1].catalog.entries[0].diameter == 100


def test_rejects_duplicate_set_names_even_on_different_sheets(tmp_path: Path) -> None:
    workbook = Workbook()
    _add_set(workbook, "DIK9-A", "DIK9", 10)
    _add_set(workbook, "DIK9-B", "dik9", 20)
    path = tmp_path / "duplicate.xlsx"
    workbook.save(path)

    with pytest.raises(ValueError, match="duplicate pipe set name"):
        read_catalog_workbook(path)


def test_rejects_missing_unit_or_bad_catalog_row(tmp_path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "DIK9"
    sheet.append(["Set name", "DIK9"])
    sheet.append(["Currency code", "USD"])
    sheet.append(["Diameter unit", ""])
    sheet.append([])
    sheet.append(["Material", "Diameter", "Roughness", "Cost per metre"])
    sheet.append(["DI", 100, 130, "not a cost"])
    path = tmp_path / "invalid.xlsx"
    workbook.save(path)

    with pytest.raises(ValueError, match="cost must be numbers"):
        read_catalog_workbook(path)

    sheet["D6"] = 10
    workbook.save(path)
    with pytest.raises(ValueError, match="diameter unit must be mm or in"):
        read_catalog_workbook(path)


def test_rejects_workbook_with_no_populated_sheets(tmp_path: Path) -> None:
    workbook = Workbook()
    workbook.active.title = "PipeSetTemplate"
    workbook.active.append(["Material", "Diameter", "Roughness", "Cost"])
    path = tmp_path / "empty.xlsx"
    workbook.save(path)

    with pytest.raises(ValueError, match="no populated pipe-set sheets"):
        read_catalog_workbook(path)


def test_reads_dw_and_per_foot_metadata(tmp_path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Set name", "US set"])
    sheet.append(["Currency code", "USD"])
    sheet.append(["Diameter unit", "in"])
    sheet.append(["Roughness formula", "D-W"])
    sheet.append(["Cost unit", "ft"])
    sheet.append(["Material", "Diameter", "Roughness", "Cost"])
    sheet.append(["Steel", 4, 0.15, 12])
    path = tmp_path / "us.xlsx"
    workbook.save(path)
    catalog = read_catalog_workbook(path)[0].catalog
    assert (catalog.diameter_unit, catalog.roughness_formula, catalog.cost_unit) == ("in", "D-W", "ft")
    assert catalog.display_cost(catalog.entries[0]) == pytest.approx(12)
    assert catalog.entries[0].cost_per_metre == pytest.approx(12 / 0.3048)


def test_rejects_conflicting_workbook_metadata(tmp_path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Currency code", "USD"])
    sheet.append(["Diameter unit", "in"])
    sheet.append(["Cost unit", "ft"])
    sheet.append(["Material", "Diameter (mm)", "Roughness", "Cost per metre"])
    sheet.append(["PVC", 4, 130, 12])
    path = tmp_path / "conflict.xlsx"
    workbook.save(path)
    with pytest.raises(ValueError, match="diameter header and metadata units disagree"):
        read_catalog_workbook(path)
    sheet["B4"] = "Diameter (in)"
    workbook.save(path)
    with pytest.raises(ValueError, match="cost header and metadata units disagree"):
        read_catalog_workbook(path)


@pytest.mark.parametrize(
    ("diameter_unit", "formula", "roughness", "expected"),
    [("mm", "D-W", 0.15, 0.15), ("in", "D-W", 0.5, 0.1524), ("in", "H-W", 130, 130)],
)
def test_template_imports_roughness_in_selected_units(
    tmp_path: Path, diameter_unit: str, formula: str, roughness: float, expected: float
) -> None:
    from openpyxl import load_workbook

    template = Path(__file__).parents[1] / "src" / "epanet_opl" / "templates" / "pipe_catalog_template.xlsx"
    workbook = load_workbook(template)
    sheet = workbook["PipeSetTemplate"]
    sheet["B1"] = "Example"
    sheet["B2"] = "USD"
    sheet["B3"] = diameter_unit
    sheet["B5"] = formula
    sheet["A9"], sheet["B9"], sheet["C9"], sheet["D9"] = "Steel", 4, roughness, 12
    path = tmp_path / "template.xlsx"
    workbook.save(path)
    workbook.close()

    imported = read_catalog_workbook(path)[0]
    assert imported.catalog.roughness_formula == formula
    assert imported.catalog.entries[0].roughness == pytest.approx(expected)


def test_imports_existing_without_currency_and_ignores_cost(tmp_path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Set name", "Old"])
    sheet.append(["Diameter unit", "in"])
    sheet.append(["Roughness formula", "D-W"])
    sheet.append(["Set type", "Existing"])
    sheet.append(["Material", "Diameter", "Roughness D-W (millifeet)", "Cost"])
    sheet.append(["Steel", 4, 0.5, 99])
    sheet.append(["Steel", 6, 1, None])
    path = tmp_path / "existing.xlsx"
    workbook.save(path)

    imported = read_catalog_workbook(path)[0]
    assert isinstance(imported.catalog, ExistingPipeSet)
    assert [entry.roughness for entry in imported.catalog.entries] == pytest.approx([0.1524, 0.3048])
    assert all(entry.cost_per_metre == 0 for entry in imported.catalog.entries)


def test_template_existing_cost_formulas_import_as_zero_without_cached_values(tmp_path: Path) -> None:
    from openpyxl import load_workbook

    template = Path(__file__).parents[1] / "src" / "epanet_opl" / "templates" / "pipe_catalog_template.xlsx"
    workbook = load_workbook(template)
    sheet = workbook.active
    sheet["B1"], sheet["B3"], sheet["B5"], sheet["B7"] = "Old", "in", "D-W", "Existing"
    sheet["A9"], sheet["B9"], sheet["C9"] = "Steel", 4, 0.5
    path = tmp_path / "existing-template.xlsx"
    workbook.save(path)
    workbook.close()

    catalog = read_catalog_workbook(path)[0].catalog
    assert isinstance(catalog, ExistingPipeSet)
    assert len(catalog.entries) == 1
    assert catalog.entries[0].cost_per_metre == 0
    assert catalog.entries[0].roughness == pytest.approx(0.1524)


def test_rejects_invalid_set_type_and_duplicate_existing_diameters(tmp_path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Diameter unit", "mm"])
    sheet.append(["Set type", "Old"])
    sheet.append(["Material", "Diameter", "Roughness", "Cost"])
    sheet.append(["PVC", 100, 130, None])
    path = tmp_path / "invalid.xlsx"
    workbook.save(path)
    with pytest.raises(ValueError, match="set type must be New or Existing"):
        read_catalog_workbook(path)

    sheet["B2"] = "Existing"
    sheet.append(["DI", 100, 100, 0])
    workbook.save(path)
    with pytest.raises(ValueError, match="one entry per diameter"):
        read_catalog_workbook(path)


def test_cached_template_header_does_not_override_selected_formula(tmp_path: Path) -> None:
    from zipfile import ZIP_DEFLATED, ZipFile

    from openpyxl import load_workbook

    template = Path(__file__).parents[1] / "src" / "epanet_opl" / "templates" / "pipe_catalog_template.xlsx"
    workbook = load_workbook(template)
    sheet = workbook.active
    sheet["B1"], sheet["B2"], sheet["B3"], sheet["B5"] = "Example", "USD", "in", "D-W"
    sheet["A9"], sheet["B9"], sheet["C9"], sheet["D9"] = "Steel", 4, 0.5, 10
    original = tmp_path / "original.xlsx"
    path = tmp_path / "stale.xlsx"
    workbook.save(original)
    workbook.close()
    with ZipFile(original) as source, ZipFile(path, "w", ZIP_DEFLATED) as target:
        for item in source.infolist():
            contents = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                contents = contents.replace(
                    b'<c r="C8" s="2"><f>',
                    b'<c r="C8" s="2" t="str"><f>',
                ).replace(
                    b'</f><v /></c><c r="D8"',
                    b'</f><v>Roughness H-W C</v></c><c r="D8"',
                    1,
                )
            target.writestr(item, contents)

    cached = load_workbook(path, data_only=True)
    assert cached.active["C8"].value == "Roughness H-W C"
    cached.close()
    catalog = read_catalog_workbook(path)[0].catalog
    assert catalog.roughness_formula == "D-W"
    assert catalog.entries[0].roughness == pytest.approx(0.1524)


def test_same_name_can_be_used_for_new_and_existing_sets(tmp_path: Path) -> None:
    workbook = Workbook()
    _add_set(workbook, "New", "Shared", 10)
    sheet = workbook.create_sheet("Existing")
    sheet.append(["Set name", "Shared"])
    sheet.append(["Diameter unit", "mm"])
    sheet.append(["Set type", "Existing"])
    sheet.append(["Material", "Diameter", "Roughness", "Cost"])
    sheet.append(["CI", 100, 100, None])
    path = tmp_path / "both.xlsx"
    workbook.save(path)

    imported = read_catalog_workbook(path)
    assert len(imported) == 2
    assert isinstance(imported[1].catalog, ExistingPipeSet)
