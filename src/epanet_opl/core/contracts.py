"""Define the boundary between pipe-sizing logic and a hydraulic solver.

``PipeSetting`` describes the candidate diameter and optional roughness.
``HydraulicResult`` carries pressures, velocities, convergence and diagnostics.
``HydraulicSolver`` is the protocol for evaluating one candidate, while
``SessionHydraulicSolver`` optionally supports reuse of an initialized project.
The evaluator uses these contracts, allowing tests to provide fake solvers
without loading the native DLL. Dependencies: standard-library typing and
context managers plus the project's ``Network`` model.
"""

from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from epanet_opl.core.network import Network


@dataclass(frozen=True)
class PipeSetting:
    """Candidate diameter and optional roughness, in the source model's units."""

    diameter: float
    roughness: float | None = None


@dataclass(frozen=True)
class HydraulicResult:
    """Hydraulic values required to assess a candidate design.

    Pressures, velocities and flow units follow the source model's unit conventions
    (see ``epanet_opl.core.units.unit_labels``). When ``converged`` is False the design
    must be treated as infeasible; any values present are diagnostic only.
    """

    node_pressures: dict[str, float]
    pipe_velocities: dict[str, float]
    converged: bool
    message: str = ""
    warnings: tuple[str, ...] = ()
    solver_code: int = 0
    flow_units: str = ""


class HydraulicSolver(Protocol):
    """Interface for running steady-state hydraulics on a candidate pipe sizing."""

    def evaluate(
        self,
        network: Network,
        pipe_settings: Mapping[str, PipeSetting],
        demand_multiplier: float,
    ) -> HydraulicResult:
        """Solve one candidate; hydraulic failures are returned, not raised."""
        ...


@runtime_checkable
class SessionHydraulicSolver(Protocol):
    """Solver that can reuse one initialized project for a series of candidates."""

    # The returned context manager owns solver-session cleanup.
    def session(
        self, network: Network, demand_multiplier: float
    ) -> AbstractContextManager[HydraulicSolver]:
        ...
