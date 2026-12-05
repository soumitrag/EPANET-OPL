"""Test fixed existing-pipe-set validation and versioned inventory storage.

Temporary files verify round trips and legacy data, while parametrized cases
reject invalid names, diameters, roughness and nonzero cost. Dependencies:
pytest, standard-library JSON and the core catalog/existing-set modules.
"""

import json

import pytest

from epanet_opl.core.catalog import CatalogEntry
from epanet_opl.core.existing_pipe_sets import ExistingPipeSet, ExistingPipeSetStore


def test_existing_pipe_set_store_round_trips_fixed_specifications(tmp_path) -> None:
    store = ExistingPipeSetStore(tmp_path / "existing")
    pipe_set = ExistingPipeSet(
        "Old cast iron",
        (CatalogEntry("Cast iron", 125, 90, 0), CatalogEntry("Ductile iron", 200, 80, 0)),
        "mm",
    )

    # Use pytest's isolated directory instead of the real catalog inventory.
    store.save(pipe_set)

    assert store.names() == ["Old cast iron"]
    assert store.load("Old cast iron") == pipe_set
    assert store.load("Old cast iron").entry_for_diameter(200).roughness == 80
    assert "cost" not in json.loads(
        (tmp_path / "existing" / "Old cast iron.json").read_text(encoding="utf-8")
    )


@pytest.mark.parametrize(
    ("name", "entries"),
    [
        ("", (CatalogEntry("PVC", 100, 130, 0),)),
        ("PVC", (CatalogEntry("", 100, 130, 0),)),
        ("PVC", (CatalogEntry("PVC", 0, 130, 0),)),
        ("PVC", (CatalogEntry("PVC", 100, float("inf"), 0),)),
        ("PVC", (CatalogEntry("PVC", 100, 130, 1),)),
    ],
)
def test_existing_pipe_set_rejects_invalid_fixed_properties(
    name: str, entries: tuple[CatalogEntry, ...]
) -> None:
    with pytest.raises(ValueError):
        ExistingPipeSet(name, entries, "mm")


def test_existing_pipe_set_requires_unique_diameters() -> None:
    with pytest.raises(ValueError, match="one entry per diameter"):
        ExistingPipeSet(
            "PVC",
            (
                CatalogEntry("PVC", 100, 130, 0),
                CatalogEntry("DI", 100, 90, 0),
            ),
            "mm",
        )


def test_existing_pipe_set_store_rejects_unknown_file_version(tmp_path) -> None:
    store = ExistingPipeSetStore(tmp_path)
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / "Broken.json").write_text(
        json.dumps({"version": 99, "name": "Broken"}), encoding="utf-8"
    )

    with pytest.raises(ValueError, match="unsupported format"):
        store.load("Broken")


def test_existing_pipe_set_store_loads_legacy_single_specification(tmp_path) -> None:
    store = ExistingPipeSetStore(tmp_path)
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / "Legacy.json").write_text(
        json.dumps(
            {
                "version": 1,
                "name": "Legacy",
                "material": "Cast iron",
                "diameter": 125,
                "roughness": 90,
                "diameter_unit": "mm",
            }
        ),
        encoding="utf-8",
    )

    loaded = store.load("Legacy")

    assert loaded.entries == (CatalogEntry("Cast iron", 125, 90, 0),)
