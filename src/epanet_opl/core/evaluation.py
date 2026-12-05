"""Evaluate one candidate's cost, hydraulic results and feasibility.

``CandidateEvaluator`` decodes the chosen catalog indices, invokes a solver
through its protocol and checks every junction/pipe against the supplied
limits. A failed or incomplete hydraulic result is never feasible; otherwise
the result records pressure shortfalls, velocity excesses and extrema.
When supported, a solver session can be reused across many candidates.
Dependencies: standard-library math/context managers and core design and
solver-contract types; no particular native solver is required.
"""

import math
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum

from epanet_opl.core.contracts import HydraulicResult, HydraulicSolver, SessionHydraulicSolver
from epanet_opl.core.design import DesignConstraints, DesignSpace


class EvaluationStatus(StrEnum):
    FEASIBLE = "feasible"
    CONSTRAINT_VIOLATION = "constraint_violation"
    SOLVER_FAILED = "solver_failed"


@dataclass(frozen=True)
class DesignEvaluation:
    """Outcome of one candidate design.

    ``violation`` is the sum of every junction's pressure shortfall and every pipe's velocity
    excess, in the model's pressure and velocity units; it is 0 only when feasible and
    ``inf`` when the hydraulic solve failed. A design is a valid result only if ``feasible``.
    """

    choices: Mapping[str, int]
    status: EvaluationStatus
    total_cost: float
    violation: float
    pressure_shortfalls: Mapping[str, float]
    velocity_excesses: Mapping[str, float]
    min_pressure: float | None
    min_pressure_node: str | None
    max_velocity: float | None
    max_velocity_pipe: str | None
    hydraulics: HydraulicResult
    message: str = ""

    @property
    def feasible(self) -> bool:
        return self.status is EvaluationStatus.FEASIBLE


class CandidateEvaluator:
    def __init__(
        self,
        space: DesignSpace,
        constraints: DesignConstraints,
        solver: HydraulicSolver,
        demand_multiplier: float,
    ) -> None:
        if not math.isfinite(demand_multiplier) or demand_multiplier <= 0:
            raise ValueError("demand multiplier must be a positive number")
        self.space = space
        self.constraints = constraints
        self.solver = solver
        self.demand_multiplier = demand_multiplier

    @contextmanager
    def session(self) -> Iterator["CandidateEvaluator"]:
        # Session-capable solvers can avoid reopening the native model per candidate.
        if isinstance(self.solver, SessionHydraulicSolver):
            with self.solver.session(self.space.network, self.demand_multiplier) as solver:
                yield CandidateEvaluator(self.space, self.constraints, solver, self.demand_multiplier)
        else:
            yield self

    def evaluate(self, choices: Mapping[str, int]) -> DesignEvaluation:
        """Invalid choices raise ValueError; hydraulic failures are returned as results."""
        settings = self.space.pipe_settings(choices)
        cost = self.space.total_cost(choices)
        result = self.solver.evaluate(self.space.network, settings, self.demand_multiplier)

        junction_ids = [j.id for j in self.space.network.junctions]
        pipe_ids = [p.id for p in self.space.network.pipes]
        # A converged result is still unusable if required measurements are missing.
        incomplete = [j for j in junction_ids if j not in result.node_pressures] + [
            p for p in pipe_ids if p not in result.pipe_velocities
        ]
        if not result.converged or incomplete:
            reason = result.message or "hydraulic solution did not converge"
            if result.converged:
                reason = f"solver omitted results for: {', '.join(incomplete)}"
            return DesignEvaluation(
                dict(choices), EvaluationStatus.SOLVER_FAILED, cost, math.inf, {}, {},
                None, None, None, None, result, reason,
            )

        # Store only positive shortfalls/excesses; exact limits remain feasible.
        limit = self.constraints.min_pressure
        shortfalls = {
            j: limit - result.node_pressures[j] for j in junction_ids if result.node_pressures[j] < limit
        }
        excesses: dict[str, float] = {}
        if self.constraints.max_velocity is not None:
            cap = self.constraints.max_velocity
            excesses = {
                p: result.pipe_velocities[p] - cap for p in pipe_ids if result.pipe_velocities[p] > cap
            }

        min_node = min(junction_ids, key=lambda j: result.node_pressures[j])
        max_pipe = max(pipe_ids, key=lambda p: result.pipe_velocities[p])
        # The search uses the combined shortfall/excess to rank infeasible designs.
        violation = sum(shortfalls.values()) + sum(excesses.values())
        status = EvaluationStatus.FEASIBLE if not shortfalls and not excesses else EvaluationStatus.CONSTRAINT_VIOLATION
        return DesignEvaluation(
            dict(choices), status, cost, violation, shortfalls, excesses,
            result.node_pressures[min_node], min_node,
            result.pipe_velocities[max_pipe], max_pipe, result,
        )
