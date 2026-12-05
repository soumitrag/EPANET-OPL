"""Define the typed network objects produced by the EPANET input reader.

The immutable records represent junctions, the reservoir, pipes, demands,
patterns and hydraulic options. ``Network`` also retains the source text and
raw sections for safe output generation. ``effective_demands`` reflects the
EPANET rule that [DEMANDS] entries replace a junction's original demand.
Lengths, diameters, roughness, elevations, heads and demands remain in the
source model's unit conventions (see ``HydraulicOptions.flow_units``).
Dependencies: standard-library dataclasses, enums and paths.
"""

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

# EPANET falls back to a pattern named "1" for demands without their own pattern.
EPANET_DEFAULT_PATTERN_ID = "1"


class PipeStatus(StrEnum):
    OPEN = "OPEN"
    CLOSED = "CLOSED"


@dataclass(frozen=True)
class Junction:
    id: str
    elevation: float
    base_demand: float
    pattern_id: str | None


@dataclass(frozen=True)
class Reservoir:
    id: str
    head: float


@dataclass(frozen=True)
class DemandEntry:
    junction_id: str
    demand: float
    pattern_id: str | None


@dataclass(frozen=True)
class Pipe:
    id: str
    start_node: str
    end_node: str
    length: float
    diameter: float
    roughness: float
    minor_loss: float
    status: PipeStatus


@dataclass(frozen=True)
class DemandPattern:
    id: str
    multipliers: tuple[float, ...]


@dataclass(frozen=True)
class HydraulicOptions:
    flow_units: str
    headloss_formula: str
    demand_multiplier: float
    default_pattern_id: str | None
    demand_model: str

    @property
    def effective_default_pattern_id(self) -> str:
        return self.default_pattern_id or EPANET_DEFAULT_PATTERN_ID


@dataclass(frozen=True)
class Network:
    junctions: tuple[Junction, ...]
    reservoir: Reservoir
    pipes: tuple[Pipe, ...]
    demand_entries: tuple[DemandEntry, ...]
    patterns: tuple[DemandPattern, ...]
    options: HydraulicOptions
    # Original text of every section, kept so a later writer can preserve the source model.
    raw_sections: dict[str, tuple[str, ...]] = field(default_factory=dict)
    source_path: Path | None = None
    source_text: str = ""

    def effective_demands(self) -> list[DemandEntry]:
        """Demands applied to junctions; [DEMANDS] entries replace the [JUNCTIONS] demand."""
        # Do not count the junction-level demand again when [DEMANDS] replaces it.
        with_entries = {entry.junction_id for entry in self.demand_entries}
        demands = [
            DemandEntry(j.id, j.base_demand, j.pattern_id)
            for j in self.junctions
            if j.id not in with_entries
        ]
        demands.extend(self.demand_entries)
        return demands
