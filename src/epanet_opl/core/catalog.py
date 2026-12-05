"""Represent, validate and serialize commercial pipe catalogs.

``CatalogEntry`` describes one material/diameter option; ``PipeCatalog`` groups
options with currency, diameter unit, headloss formula and price unit. Validation
rejects invalid numbers and duplicate material/diameter pairs. JSON helpers read
older and current catalog versions and are used by the catalog inventory and UI.

Diameters use the recorded unit; Darcy-Weisbach roughness is stored in mm.
Prices are stored per metre even when displayed per foot. Dependencies are the
Python standard library; the native EPANET solver is not required.
"""

import json
import math
from dataclasses import dataclass
from pathlib import Path

CATALOG_FILE_VERSION = 2
METRES_PER_FOOT = 0.3048


@dataclass(frozen=True)
class CatalogEntry:
    material: str
    diameter: float
    roughness: float
    cost_per_metre: float
    cost_per_foot: float | None = None

    @property
    def label(self) -> str:
        return f"{self.material} {self.diameter:g}"


@dataclass(frozen=True)
class PipeCatalog:
    currency: str
    entries: tuple[CatalogEntry, ...]
    # Unit of every entry's diameter ("mm" or "in"); empty when the set was never tied to a model.
    diameter_unit: str = ""
    roughness_formula: str = "H-W"
    cost_unit: str = "m"

    def __post_init__(self) -> None:
        problems = catalog_problems(self.currency, self.entries)
        if problems:
            raise ValueError("; ".join(problems))
        if self.diameter_unit not in {"", "mm", "in"}:
            raise ValueError("diameter unit must be mm or in")
        if self.roughness_formula not in {"H-W", "D-W", "C-M"}:
            raise ValueError("roughness formula must be H-W, D-W or C-M")
        if self.cost_unit not in {"m", "ft"}:
            raise ValueError("cost unit must be m or ft")

    def __len__(self) -> int:
        return len(self.entries)

    def display_cost(self, entry: CatalogEntry) -> float:
        # Preserve an explicitly entered per-foot value when one was recorded.
        if self.cost_unit == "ft" and entry.cost_per_foot is not None:
            return entry.cost_per_foot
        return entry.cost_per_metre * METRES_PER_FOOT if self.cost_unit == "ft" else entry.cost_per_metre


def catalog_problems(currency: str, entries: tuple[CatalogEntry, ...] | list[CatalogEntry]) -> list[str]:
    """Every reason the catalog is unusable, for display in the UI."""
    problems: list[str] = []
    if not currency.strip():
        problems.append("currency code is required")
    if not entries:
        problems.append("catalog has no entries")
    seen: set[tuple[str, float]] = set()
    for number, entry in enumerate(entries, start=1):
        row = f"entry {number}"
        if not entry.material.strip():
            problems.append(f"{row}: material is required")
        for name, value in (
            ("diameter", entry.diameter),
            ("roughness", entry.roughness),
        ):
            if not math.isfinite(value) or value <= 0:
                problems.append(f"{row}: {name} must be a positive number")
        if not math.isfinite(entry.cost_per_metre) or entry.cost_per_metre < 0:
            problems.append(f"{row}: cost per metre must be zero or positive")
        # If both price representations exist, they must describe the same price.
        if entry.cost_per_foot is not None and (
            not math.isfinite(entry.cost_per_foot)
            or entry.cost_per_foot < 0
            or not math.isclose(
                entry.cost_per_metre * METRES_PER_FOOT, entry.cost_per_foot, rel_tol=1e-12
            )
        ):
            problems.append(f"{row}: cost per foot is invalid or disagrees with cost per metre")
        # Material names compare case-insensitively while diameter remains numeric.
        key = (entry.material.strip().casefold(), entry.diameter)
        if key in seen:
            problems.append(f"{row}: duplicate material and diameter ({entry.label})")
        seen.add(key)
    return problems


def catalog_to_dict(catalog: PipeCatalog) -> dict[str, object]:
    data: dict[str, object] = {
        "version": CATALOG_FILE_VERSION,
        "currency": catalog.currency,
        "roughness_formula": catalog.roughness_formula,
        "cost_unit": catalog.cost_unit,
    }
    if catalog.diameter_unit:
        data["diameter_unit"] = catalog.diameter_unit
    data["entries"] = [
        {
            "material": e.material,
            "diameter": e.diameter,
            "roughness": e.roughness,
            "cost_per_metre": e.cost_per_metre,
            **({"cost_per_foot": e.cost_per_foot} if e.cost_per_foot is not None else {}),
        }
        for e in catalog.entries
    ]
    return data


def catalog_from_dict(data: object) -> PipeCatalog:
    """Raises ValueError for malformed or invalid catalog data."""
    if not isinstance(data, dict):
        raise ValueError("catalog file must contain a JSON object")  # noqa: TRY004
    if data.get("version") not in (1, CATALOG_FILE_VERSION):
        raise ValueError(f"unsupported catalog file version: {data.get('version')!r}")
    # Reconstruct through PipeCatalog so imported data receives the same validation
    # as a catalog entered in the GUI.
    raw_entries = data.get("entries")
    if not isinstance(raw_entries, list):
        raise ValueError("catalog file has no 'entries' list")  # noqa: TRY004
    entries: list[CatalogEntry] = []
    for number, raw in enumerate(raw_entries, start=1):
        try:
            entries.append(
                CatalogEntry(
                    material=str(raw["material"]),
                    diameter=float(raw["diameter"]),
                    roughness=float(raw["roughness"]),
                    cost_per_metre=float(raw["cost_per_metre"]),
                    cost_per_foot=(
                        float(raw["cost_per_foot"]) if raw.get("cost_per_foot") is not None else None
                    ),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"entry {number} is malformed: {exc!r}") from exc
    return PipeCatalog(
        str(data.get("currency", "")), tuple(entries), str(data.get("diameter_unit", "")),
        str(data.get("roughness_formula", "H-W")), str(data.get("cost_unit", "m")),
    )


def save_catalog(catalog: PipeCatalog, path: str | Path) -> None:
    Path(path).write_text(json.dumps(catalog_to_dict(catalog), indent=2), encoding="utf-8")


def load_catalog(path: str | Path) -> PipeCatalog:
    """Raises OSError if unreadable and ValueError if the content is invalid."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"not valid JSON: {exc}") from exc
    return catalog_from_dict(data)
