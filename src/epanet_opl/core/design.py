"""Define the discrete pipe-sizing design space and hydraulic limits.

``DesignSpace`` maps each resizable pipe to its permitted catalog options,
decodes optimizer choices into solver settings, and computes pipe costs. Fixed
existing pipes are applied hydraulically but are not costed; forced New-pipe
diameters are fixed for the search and included in cost. ``DesignConstraints``
validates the user-entered pressure and optional velocity limits.
Dependencies: standard-library math/typing and the core catalog, network,
unit-conversion and solver-contract modules.
"""

import math
from collections.abc import Collection, Mapping
from dataclasses import dataclass

from epanet_opl.core.catalog import METRES_PER_FOOT, CatalogEntry, PipeCatalog
from epanet_opl.core.contracts import PipeSetting
from epanet_opl.core.network import Network, PipeStatus
from epanet_opl.core.units import catalog_roughness_for_model, unit_labels


@dataclass(frozen=True)
class DesignConstraints:
    """Hydraulic limits in the source model's units (see ``unit_labels``).

    ``min_pressure`` applies to every junction; ``max_velocity`` (optional) to every pipe.
    """

    min_pressure: float
    max_velocity: float | None = None

    def __post_init__(self) -> None:
        if not math.isfinite(self.min_pressure):
            raise ValueError("minimum pressure must be a finite number")
        if self.max_velocity is not None and (
            not math.isfinite(self.max_velocity) or self.max_velocity <= 0
        ):
            raise ValueError("maximum velocity must be a positive number")


def length_in_metres(length: float, flow_units: str) -> float:
    """Pipe length from the model's length unit (ft for US flow units, m otherwise) to metres."""
    return length * METRES_PER_FOOT if unit_labels(flow_units).length == "ft" else length


class DesignSpace:
    """Resizable pipes, each free to take any option of one shared catalog."""

    def __init__(
        self,
        network: Network,
        catalog: PipeCatalog,
        resizable_pipe_ids: Collection[str],
        catalogs_by_pipe: Mapping[str, PipeCatalog] | None = None,
        pipe_set_names: Mapping[str, str] | None = None,
        fixed_pipe_settings: Mapping[str, PipeSetting] | None = None,
        fixed_pipe_set_names: Mapping[str, str] | None = None,
        forced_entries: Mapping[str, CatalogEntry] | None = None,
    ) -> None:
        pipes = {p.id: p for p in network.pipes}
        requested = list(dict.fromkeys(resizable_pipe_ids))
        if not requested:
            raise ValueError("select at least one pipe to resize")
        unknown = [pid for pid in requested if pid not in pipes]
        if unknown:
            raise ValueError(f"unknown pipes: {', '.join(unknown)}")
        closed = [pid for pid in requested if pipes[pid].status is PipeStatus.CLOSED]
        if closed:
            raise ValueError(f"closed pipes cannot be resized: {', '.join(closed)}")
        self.network = network
        self.catalog = catalog
        # Keep network order so a design always lists pipes the same way.
        selected = set(requested)
        self.resizable_pipe_ids: tuple[str, ...] = tuple(p.id for p in network.pipes if p.id in selected)
        self.catalogs_by_pipe = dict(catalogs_by_pipe or {})
        self.pipe_set_names = dict(pipe_set_names or {})
        self.fixed_pipe_settings = dict(fixed_pipe_settings or {})
        self.fixed_pipe_set_names = dict(fixed_pipe_set_names or {})
        # New pipes whose diameter the user forced: costed, but not part of the GA chromosome.
        self.forced_entries = dict(forced_entries or {})
        # Forced New pipes are fixed hydraulically and also remain in cost totals.
        for pipe_id, entry in self.forced_entries.items():
            if pipe_id not in pipes or pipe_id in selected:
                raise ValueError(f"forced pipe {pipe_id} must be a known non-optimized pipe")
            self.fixed_pipe_settings[pipe_id] = PipeSetting(
                entry.diameter,
                catalog_roughness_for_model(
                    entry.roughness, network.options.headloss_formula, network.options.flow_units
                ),
            )
        invalid_fixed = [
            pipe_id
            for pipe_id in self.fixed_pipe_settings
            if pipe_id not in pipes or pipe_id in selected
        ]
        if invalid_fixed:
            raise ValueError(
                "fixed pipe settings must reference known non-optimizable pipes: "
                + ", ".join(invalid_fixed)
            )
        # A per-pipe catalog mapping must cover precisely the optimization
        # variables so a chromosome index is interpreted against the right set.
        if self.catalogs_by_pipe:
            missing_catalogs = [pid for pid in self.resizable_pipe_ids if pid not in self.catalogs_by_pipe]
            unexpected_catalogs = [pid for pid in self.catalogs_by_pipe if pid not in selected]
            if missing_catalogs or unexpected_catalogs:
                raise ValueError(
                    "pipe catalogs must cover exactly the resizable pipes"
                    f" (missing: {missing_catalogs}, unexpected: {unexpected_catalogs})"
                )
            currencies = {entry.currency for entry in self.catalogs_by_pipe.values()}
            if len(currencies) != 1 or catalog.currency not in currencies:
                raise ValueError("all allocated pipe sets must use the same currency")
            model_diameter_unit = unit_labels(network.options.flow_units).diameter
            mismatches = [
                f"{pipe_id}: {pipe_catalog.diameter_unit} (model uses {model_diameter_unit})"
                for pipe_id, pipe_catalog in self.catalogs_by_pipe.items()
                if pipe_catalog.diameter_unit and pipe_catalog.diameter_unit != model_diameter_unit
            ]
            if mismatches:
                raise ValueError("pipe-set diameter units do not match the model: " + "; ".join(mismatches))
        used_catalogs = self.catalogs_by_pipe.values() if self.catalogs_by_pipe else (catalog,)
        if any(c.roughness_formula != network.options.headloss_formula for c in used_catalogs):
            raise ValueError("pipe-set roughness formula does not match the model")
        # Cost is stored per metre even when an EPANET model uses feet.
        self._length_m = {
            pid: length_in_metres(pipes[pid].length, network.options.flow_units)
            for pid in (*self.resizable_pipe_ids, *self.forced_entries)
        }

    @property
    def option_count(self) -> int:
        if not self.catalogs_by_pipe:
            return len(self.catalog)
        return max(len(self.catalogs_by_pipe[pid]) for pid in self.resizable_pipe_ids)

    def catalog_for(self, pipe_id: str) -> PipeCatalog:
        """Catalog assigned to a resizable pipe, falling back to the shared catalog."""
        if pipe_id not in self._length_m:
            raise ValueError(f"pipe {pipe_id} is not resizable")
        return self.catalogs_by_pipe.get(pipe_id, self.catalog)

    def option_count_for(self, pipe_id: str) -> int:
        return len(self.catalog_for(pipe_id))

    def entries_for(self, choices: Mapping[str, int]) -> dict[str, CatalogEntry]:
        """Decode catalog indices; raises ValueError unless every resizable pipe has a valid choice."""
        missing = [pid for pid in self.resizable_pipe_ids if pid not in choices]
        extra = [pid for pid in choices if pid not in self._length_m]
        if missing or extra:
            raise ValueError(
                "design choices must cover exactly the resizable pipes"
                f" (missing: {missing}, unexpected: {extra})"
            )
        decoded: dict[str, CatalogEntry] = {}
        # Each index is checked against that specific pipe's assigned catalog.
        for pid in self.resizable_pipe_ids:
            index = choices[pid]
            pipe_catalog = self.catalog_for(pid)
            if not 0 <= index < len(pipe_catalog):
                raise ValueError(f"pipe {pid}: catalog index {index} is out of range")
            decoded[pid] = pipe_catalog.entries[index]
        return decoded

    def pipe_settings(self, choices: Mapping[str, int]) -> dict[str, PipeSetting]:
        settings = {
            pid: PipeSetting(
                entry.diameter,
                catalog_roughness_for_model(
                    entry.roughness, self.network.options.headloss_formula, self.network.options.flow_units
                ),
            )
            for pid, entry in self.entries_for(choices).items()
        }
        # The solver also needs fixed settings, although they have no genes.
        settings.update(self.fixed_pipe_settings)
        return settings

    def pipe_costs(self, choices: Mapping[str, int]) -> dict[str, float]:
        """Cost per resizable pipe: length in metres x catalog cost per metre."""
        return {
            pid: self._length_m[pid] * entry.cost_per_metre
            for pid, entry in self.entries_for(choices).items()
        }

    def forced_costs(self) -> dict[str, float]:
        return {pid: self._length_m[pid] * entry.cost_per_metre for pid, entry in self.forced_entries.items()}

    def total_cost(self, choices: Mapping[str, int]) -> float:
        """Optimized plus forced-diameter new pipes; existing pipes cost nothing."""
        return sum(self.pipe_costs(choices).values()) + sum(self.forced_costs().values())
