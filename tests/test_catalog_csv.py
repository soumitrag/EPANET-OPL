"""Exercise CSV catalog parsing, header aliases and unit metadata.

Cases cover reordered columns, blank lines, a UTF-8 BOM, US-unit headers and
malformed rows. Dependencies: pytest and the core CSV parser; no GUI or DLL.
Run with ``python -m pytest tests/test_catalog_csv.py``.
"""

import pytest

from epanet_opl.core.catalog_csv import catalog_header_metadata, parse_catalog_csv


def test_parses_header_in_any_order_with_units() -> None:
    text = "Cost per metre,Material,Diameter (mm),Roughness\n10,PVC,100,130\n20,PVC,200,130\n"
    assert parse_catalog_csv(text) == [("PVC", "100", "130", "10"), ("PVC", "200", "130", "20")]


def test_ignores_blank_lines_and_bom() -> None:
    assert parse_catalog_csv("\ufeffmaterial,diameter,roughness,cost\n\nDI,150,140,25\n") == [
        ("DI", "150", "140", "25")
    ]


def test_header_metadata_preserves_us_pipe_set_units() -> None:
    headers = ["Material", "Diameter (in)", "Roughness (D-W)", "Cost per foot"]
    assert catalog_header_metadata(headers) == ("in", "D-W", "ft")
    assert parse_catalog_csv(",".join(headers) + "\nPVC,4,0.15,12\n") == [
        ("PVC", "4", "0.15", "12")
    ]
    assert catalog_header_metadata(["Material", "Diameter", "Roughness", "Cost"]) == ("", "H-W", "m")


# Each malformed input should explain the particular reason it was rejected.
@pytest.mark.parametrize(
    "text, fragment",
    [
        ("", "empty"),
        ("a,b,c\n1,2,3\n", "missing"),
        ("material,diameter,roughness,cost\n", "no pipe rows"),
        ("material,diameter,roughness,cost\nPVC,abc,130,10\n", "not a number"),
        ("material,diameter,roughness,cost\nPVC,100\n", "too few"),
    ],
)
def test_rejects_bad_files(text: str, fragment: str) -> None:
    with pytest.raises(ValueError, match=fragment):
        parse_catalog_csv(text)
