"""Test design-catalog serialization and the named on-disk inventory.

The cases cover metadata/legacy round trips, replacement and temporary-file
cleanup, corrupted data and safe names. Pytest's ``tmp_path`` isolates writes
from the real user inventory. Dependencies: pytest and core catalog/store
modules; neither the GUI nor the native solver is needed.
"""

from pathlib import Path

import pytest

from epanet_opl.core.catalog import CatalogEntry, PipeCatalog, catalog_from_dict, catalog_to_dict
from epanet_opl.core.catalog_store import CatalogStore, clean_set_name

CATALOG = PipeCatalog("USD", (CatalogEntry("PVC", 100, 140, 10.0), CatalogEntry("PVC", 200, 140, 20.0)), "mm")


def test_diameter_unit_round_trips_and_is_optional() -> None:
    assert catalog_from_dict(catalog_to_dict(CATALOG)) == CATALOG
    data = catalog_to_dict(PipeCatalog("USD", CATALOG.entries))
    assert "diameter_unit" not in data
    assert catalog_from_dict(data).diameter_unit == ""


def test_catalog_metadata_round_trips_and_legacy_defaults() -> None:
    catalog = PipeCatalog("USD", CATALOG.entries, "in", "D-W", "ft")
    assert catalog_from_dict(catalog_to_dict(catalog)) == catalog
    data = catalog_to_dict(catalog)
    # Simulate the older format, which did not record these metadata fields.
    data["version"] = 1
    del data["roughness_formula"]
    del data["cost_unit"]
    legacy = catalog_from_dict(data)
    assert legacy.roughness_formula == "H-W"
    assert legacy.cost_unit == "m"


def test_store_saves_lists_loads_and_deletes(tmp_path: Path) -> None:
    store = CatalogStore(tmp_path / "inventory")
    assert store.names() == []
    store.save("Beta set", CATALOG)
    store.save("alpha", CATALOG)
    assert store.names() == ["alpha", "Beta set"]
    assert store.exists("alpha") and store.load("Beta set") == CATALOG
    store.delete("alpha")
    store.delete("alpha")
    assert store.names() == ["Beta set"]


def test_save_replaces_a_set_and_leaves_no_temporary_file(tmp_path: Path) -> None:
    store = CatalogStore(tmp_path)
    store.save("main", CATALOG)
    updated = PipeCatalog("EUR", CATALOG.entries, "mm")
    store.save("main", updated)
    assert store.load("main") == updated
    assert [p.name for p in tmp_path.iterdir()] == ["main.json"]


def test_corrupt_set_raises_value_error(tmp_path: Path) -> None:
    store = CatalogStore(tmp_path)
    (tmp_path / "broken.json").write_text("{nope", encoding="utf-8")
    assert store.names() == ["broken"]
    with pytest.raises(ValueError):
        store.load("broken")


@pytest.mark.parametrize("bad", ["", "  ", "..", "a/b", "a\\b", "..\\x", "x" * 61, "CON", "com1", "name.", "a:b", "a*b"])
def test_unsafe_names_are_rejected(bad: str) -> None:
    with pytest.raises(ValueError):
        clean_set_name(bad)


def test_reasonable_names_are_accepted() -> None:
    assert clean_set_name("  PVC (2026) - main_set.v2 ") == "PVC (2026) - main_set.v2"
