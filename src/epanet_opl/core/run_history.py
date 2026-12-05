"""Persist feasible optimization runs and find comparable historical results.

Each JSON-lines record contains a run's inputs, outcome, pipe details, source
INP text and report. ``comparison_key`` hashes the physical design inputs so
only runs with equivalent models, constraints and relevant options are
compared. Invalid records are reported with their line number rather than
silently skipped. History may contain model data and should be handled as
user data. Dependencies: standard-library hashing/JSON/time/path helpers,
``RunContext`` and optimization results.
"""

import hashlib
import json
import math
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from epanet_opl.core.report import RunContext, build_run_report
from epanet_opl.optimization.ga import GaResult

SCHEMA_VERSION = 1


def _design_inputs(context: RunContext) -> dict:
    space = context.space
    network = space.network
    inputs = {
        "source_sha256": hashlib.sha256(network.source_text.encode("utf-8")).hexdigest(),
        "flow_units": context.flow_units,
        "headloss_formula": context.headloss_formula,
        "units": asdict(context.units),
        "roughness_unit": context.roughness_unit,
        "currency": space.catalog.currency,
        "demand_basis": context.demand_basis,
        "demand_multiplier": context.demand_multiplier,
        "constraints": asdict(context.constraints),
        "resizable_pipe_ids": list(space.resizable_pipe_ids),
        "catalogs_by_pipe": {
            pipe_id: {
                "name": space.pipe_set_names.get(pipe_id, "Catalog"),
                **asdict(space.catalog_for(pipe_id)),
            }
            for pipe_id in space.resizable_pipe_ids
        },
        "fixed_pipe_settings": {
            pipe_id: asdict(setting) for pipe_id, setting in space.fixed_pipe_settings.items()
        },
        "fixed_pipe_set_names": space.fixed_pipe_set_names,
        "forced_entries": {
            pipe_id: {
                "name": space.pipe_set_names.get(pipe_id, "Catalog"),
                **asdict(entry),
            }
            for pipe_id, entry in space.forced_entries.items()
        },
    }
    return inputs


def comparison_key(context: RunContext) -> str:
    """Identify equivalent physical models, allocations, costs, demands and constraints."""
    inputs = _design_inputs(context)
    # Different physical constraints must not share a comparable-best record.
    if context.implement_telescoping:
        inputs["telescoping_constraint"] = "baseline-flow-v1"
    # Canonical JSON makes the fingerprint independent of dictionary insertion order.
    data = json.dumps(inputs, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def build_run_record(context: RunContext, result: GaResult, engine: str) -> dict:
    # Infeasible candidates are useful diagnostics but are not saved as best designs.
    best = result.best_feasible
    if best is None:
        raise ValueError("Only runs with a feasible design can be recorded.")
    space = context.space
    entries = {**space.entries_for(best.choices), **space.forced_entries}
    settings = space.pipe_settings(best.choices)
    costs = {**space.pipe_costs(best.choices), **space.forced_costs()}
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": str(uuid4()),
        "created_utc": datetime.now(UTC).isoformat(),
        "comparison_key": comparison_key(context),
        "engine": engine,
        "model_name": context.model_name,
        "model_source_inp": space.network.source_text,
        "inputs": _design_inputs(context),
        "ga_settings": asdict(result.settings),
        "report": build_run_report(context, result, None),
        "effective_gene_mutation_probability": result.gene_mutation_probability,
        "outcome": {
            "status": "feasible",
            "cancelled": result.cancelled,
            "stop_reason": result.stop_reason,
            "evaluations": result.evaluations,
            "generations_run": len(result.history) - 1,
            "total_cost": best.total_cost,
            "minimum_pressure": best.min_pressure,
            "minimum_pressure_node": best.min_pressure_node,
            "maximum_velocity": best.max_velocity,
            "maximum_velocity_pipe": best.max_velocity_pipe,
            "pressures": best.hydraulics.node_pressures,
            "velocities": best.hydraulics.pipe_velocities,
            "warnings": list(result.warnings),
        },
        "pipes": [
            {
                "id": pipe.id,
                "start": pipe.start_node,
                "end": pipe.end_node,
                "length": pipe.length,
                "status": pipe.status.value,
                "original_diameter": pipe.diameter,
                "original_roughness": pipe.roughness,
                "diameter": settings[pipe.id].diameter if pipe.id in settings else pipe.diameter,
                "roughness": (
                    settings[pipe.id].roughness
                    if pipe.id in settings and settings[pipe.id].roughness is not None
                    else pipe.roughness
                ),
                "pipe_set": space.pipe_set_names.get(pipe.id, space.fixed_pipe_set_names.get(pipe.id)),
                "material": entries[pipe.id].material if pipe.id in entries else None,
                "cost": costs.get(pipe.id, 0.0),
                "optimized": pipe.id in space.resizable_pipe_ids,
                "forced": pipe.id in space.forced_entries,
            }
            for pipe in space.network.pipes
        ],
    }


class RunHistory:
    def __init__(self, path: Path) -> None:
        self.path = path

    def best_cost(self, key: str) -> float | None:
        record = self.best_record(key)
        return float(record["outcome"]["total_cost"]) if record is not None else None

    def best_record(self, key: str) -> dict | None:
        if not self.path.exists():
            return None
        best: dict | None = None
        # Validate every line, including runs with a different comparison key.
        with self.path.open(encoding="utf-8") as file:
            for number, line in enumerate(file, start=1):
                try:
                    record = json.loads(line)
                    if (
                        not isinstance(record, dict)
                        or record.get("schema_version") != SCHEMA_VERSION
                        or not isinstance(record.get("comparison_key"), str)
                        or not isinstance(record.get("outcome"), dict)
                        or record["outcome"].get("status") != "feasible"
                    ):
                        raise ValueError("invalid or unsupported run record")
                    cost = record["outcome"].get("total_cost")
                    if isinstance(cost, bool) or not isinstance(cost, (int, float)) or not math.isfinite(cost):
                        raise ValueError("invalid run cost")
                    if record["comparison_key"] == key and (
                        best is None or cost < best["outcome"]["total_cost"]
                    ):
                        best = record
                except (json.JSONDecodeError, ValueError) as exc:
                    raise ValueError(f"Invalid optimization history at line {number}: {exc}") from exc
        return best

    def append(self, record: dict) -> None:
        text = json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as file:
            file.write(text + "\n")
