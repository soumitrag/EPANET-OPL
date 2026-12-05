"""Serialize and validate EPANET-OPL project settings as versioned JSON.

``ProjectData`` records a network path, allocation rows, selected diameters,
raw hydraulic-limit text and demand mode. Pipe-set definitions remain in the
separate catalog inventory. Version 2 preserves design inputs; version 1 is
read for compatibility but did not contain allocations or diameter choices.
The UI handles file dialogs and restoration after the network is loaded.
Dependencies: standard-library JSON/math/dataclasses/paths and allocation rows.
"""

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path

from epanet_opl.core.pipe_allocations import PipeSetAllocationRow

PROJECT_FILE_VERSION = 2
PROJECT_FILE_EXT = ".eopl"


@dataclass
class ProjectData:
    """Project settings; named pipe sets remain in the catalog inventory."""

    network_file: str = ""
    allocation_rows: tuple[PipeSetAllocationRow, ...] | None = None
    existing_diameters: dict[str, float] = field(default_factory=dict)
    forced_diameters: dict[str, float] = field(default_factory=dict)
    min_pressure_text: str = ""
    max_velocity_text: str = ""
    demand_mode: str = "steady_state"
    confirming_pattern: bool = False
    version: int = PROJECT_FILE_VERSION

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ProjectData":
        version = data.get("version")
        if type(version) is not int or version not in (1, PROJECT_FILE_VERSION):
            raise ValueError(f"Unsupported project file version: {version!r}")

        def text(name: str, default: str | None = None) -> str:
            value = data.get(name, default)
            if not isinstance(value, str):
                raise ValueError(f"Project field {name!r} must be text.")  # noqa: TRY004
            return value

        # JSON booleans are Python integers too; explicitly reject them as diameters.
        def diameters(name: str) -> dict[str, float]:
            value = data.get(name)
            if not isinstance(value, dict):
                raise ValueError(f"Project field {name!r} must be an object.")  # noqa: TRY004
            result: dict[str, float] = {}
            for pipe_id, diameter in value.items():
                if (
                    not isinstance(pipe_id, str)
                    or not pipe_id
                    or isinstance(diameter, bool)
                    or not isinstance(diameter, (int, float))
                    or not math.isfinite(diameter)
                    or diameter <= 0
                ):
                    raise ValueError(f"Invalid diameter in project field {name!r}.")
                result[pipe_id] = float(diameter)
            return result

        demand_mode = text("demand_mode", "steady_state" if version == 1 else None)
        if demand_mode not in ("steady_state", "peak_pattern"):
            raise ValueError(f"Invalid project demand mode: {demand_mode!r}")
        confirming_pattern = data.get("confirming_pattern", False if version == 1 else None)
        if not isinstance(confirming_pattern, bool):
            raise ValueError("Project field 'confirming_pattern' must be true or false.")  # noqa: TRY004

        # Legacy projects contain numeric limits but no saved allocation state.
        if version == 1:
            minimum = data.get("min_pressure")
            maximum = data.get("max_velocity")
            if any(
                value is not None
                and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value))
                for value in (minimum, maximum)
            ):
                raise ValueError("Invalid hydraulic limits in project file.")
            return cls(
                network_file=text("network_file", ""),
                min_pressure_text=str(minimum) if minimum is not None else "",
                max_velocity_text=str(maximum) if maximum is not None else "",
                demand_mode=demand_mode,
                confirming_pattern=confirming_pattern,
                version=version,
            )

        # Preserve text fields as entered, including incomplete draft inputs.
        raw_rows = data.get("allocation_rows")
        if not isinstance(raw_rows, list) or not raw_rows:
            raise ValueError("Project field 'allocation_rows' must be a non-empty list.")
        rows: list[PipeSetAllocationRow] = []
        for row in raw_rows:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("pipe_ids"), str)
                or not isinstance(row.get("pipe_set"), str)
                or not isinstance(row.get("is_default"), bool)
                or not isinstance(row.get("is_existing"), bool)
            ):
                raise ValueError("Invalid pipe-set allocation row in project file.")  # noqa: TRY004
            rows.append(PipeSetAllocationRow(
                row["pipe_ids"], row["pipe_set"], row["is_default"], row["is_existing"]
            ))
        # Validation here protects the UI from malformed persisted types.
        return cls(
            network_file=text("network_file"),
            allocation_rows=tuple(rows),
            existing_diameters=diameters("existing_diameters"),
            forced_diameters=diameters("forced_diameters"),
            min_pressure_text=text("min_pressure_text"),
            max_velocity_text=text("max_velocity_text"),
            demand_mode=demand_mode,
            confirming_pattern=confirming_pattern,
            version=version,
        )


def save_project(path: Path | str, project: ProjectData) -> None:
    """Save project to .eopl file. Raises OSError on write failure."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(project.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")


def load_project(path: Path | str) -> ProjectData:
    """Load project from .eopl file. Raises ValueError or OSError on failure."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid project file format: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Project file must contain a JSON object")  # noqa: TRY004
    return ProjectData.from_dict(data)
