"""Model and persist existing-pipe sets used as fixed hydraulic specifications.

An ``ExistingPipeSet`` contains diameter/roughness options but no pipe cost;
diameters must be unique within the set. ``ExistingPipeSetStore`` stores one
versioned JSON file per name and reads supported older formats. The allocation
and design UI uses these sets to select installed pipe diameters.
Dependencies: standard-library JSON/math/path helpers and the core catalog and
catalog-name validation modules.
"""

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

from epanet_opl.core.catalog import CatalogEntry, catalog_problems
from epanet_opl.core.catalog_store import clean_set_name

EXISTING_PIPE_SET_VERSION = 3


@dataclass(frozen=True)
class ExistingPipeSet:
    name: str
    entries: tuple[CatalogEntry, ...]
    diameter_unit: str = ""
    roughness_formula: str = "H-W"
    cost_unit: str = "m"

    def __post_init__(self) -> None:
        clean_set_name(self.name)
        if not self.entries:
            raise ValueError("existing pipe set has no entries")
        problems = catalog_problems("existing", self.entries)
        if problems:
            raise ValueError("; ".join(problems))
        if any(entry.cost_per_metre != 0 for entry in self.entries):
            raise ValueError("existing pipe cost must be zero")
        diameters = [entry.diameter for entry in self.entries]
        if len(set(diameters)) != len(diameters):
            raise ValueError("existing pipe set must have only one entry per diameter")
        if self.diameter_unit not in {"", "mm", "in"}:
            raise ValueError("existing pipe diameter unit must be mm or in")
        if self.roughness_formula not in {"H-W", "D-W", "C-M"}:
            raise ValueError("roughness formula must be H-W, D-W or C-M")
        if self.cost_unit not in {"m", "ft"}:
            raise ValueError("cost unit must be m or ft")

    def entry_for_diameter(self, diameter: float) -> CatalogEntry:
        matches = [
            entry for entry in self.entries
            if math.isclose(entry.diameter, diameter, rel_tol=1e-9, abs_tol=1e-9)
        ]
        if not matches:
            raise ValueError(
                f"existing pipe set {self.name!r} has no entry for diameter {diameter:g}"
            )
        return matches[0]


class ExistingPipeSetStore:
    """Persistent named inventory of fixed pipe specifications."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _path(self, name: str) -> Path:
        return self.directory / f"{clean_set_name(name)}.json"

    def names(self) -> list[str]:
        if not self.directory.is_dir():
            return []
        return sorted((path.stem for path in self.directory.glob("*.json")), key=str.casefold)

    def load(self, name: str) -> ExistingPipeSet:
        try:
            data = json.loads(self._path(name).read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"existing pipe set {name!r} is not valid JSON: {exc}") from exc
        if not isinstance(data, dict) or data.get("version") not in (1, 2, EXISTING_PIPE_SET_VERSION):
            raise ValueError(f"existing pipe set {name!r} has an unsupported format")
        try:
            # Version 1 stored one specification directly instead of an entries list.
            if data["version"] == 1:
                entries = (
                    CatalogEntry(
                        material=str(data["material"]),
                        diameter=float(data["diameter"]),
                        roughness=float(data["roughness"]),
                        cost_per_metre=0,
                    ),
                )
            else:
                raw_entries = data["entries"]
                if not isinstance(raw_entries, list):
                    raise ValueError("entries must be a list")
                entries = tuple(
                    CatalogEntry(
                        material=str(entry["material"]),
                        diameter=float(entry["diameter"]),
                        roughness=float(entry["roughness"]),
                        cost_per_metre=float(entry["cost_per_metre"]),
                    )
                    for entry in raw_entries
                )
            return ExistingPipeSet(
                name=str(data["name"]),
                entries=entries,
                diameter_unit=str(data.get("diameter_unit", "")),
                roughness_formula=str(data.get("roughness_formula", "H-W")),
                cost_unit=str(data.get("cost_unit", "m")),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"existing pipe set {name!r} is invalid: {exc}") from exc

    def save(self, pipe_set: ExistingPipeSet) -> None:
        path = self._path(pipe_set.name)
        self.directory.mkdir(parents=True, exist_ok=True)
        # Replace an existing inventory file only after the new JSON is complete.
        temporary = path.with_suffix(".tmp")
        try:
            data = {"version": EXISTING_PIPE_SET_VERSION, **asdict(pipe_set)}
            temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def delete(self, name: str) -> None:
        self._path(name).unlink(missing_ok=True)
