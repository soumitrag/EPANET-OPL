"""Provide small optimizer fixtures and test shared search settings.

``FakeSolver`` supplies deterministic pressures, ``build`` creates a candidate
evaluator, and ``brute_force_cost`` exhaustively enumerates the small design
space as a reference for optimizer tests. Other test modules import these
fixtures. Dependencies: pytest and core design/evaluation/reader modules; no
native EPANET DLL is needed.
"""

import itertools

import pytest

from epanet_opl.core.catalog import CatalogEntry, PipeCatalog
from epanet_opl.core.contracts import HydraulicResult
from epanet_opl.core.design import DesignConstraints, DesignSpace
from epanet_opl.core.evaluation import CandidateEvaluator
from epanet_opl.epanet.inp_reader import parse_inp_text
from epanet_opl.optimization.ga import GaSettings

INP = """\
[JUNCTIONS]
 J1  0  10
 J2  0  5

[RESERVOIRS]
 R1  50

[PIPES]
 P1  R1  J1  100  200  130  0  Open
 P2  J1  J2  200  150  130  0  Open
 P3  R1  J2  300  150  130  0  Open

[OPTIONS]
 Units LPS
 Headloss H-W

[END]
"""

CATALOG = PipeCatalog(
    "USD",
    (
        CatalogEntry("PVC", 100, 140, 10.0),
        CatalogEntry("PVC", 200, 140, 20.0),
        CatalogEntry("PVC", 300, 140, 35.0),
        CatalogEntry("PVC", 400, 140, 60.0),
    ),
)


class FakeSolver:
    """Pressure rises with the diameters of the pipes serving each junction."""

    def __init__(self, converge: bool = True) -> None:
        self.calls = 0
        self.converge = converge

    def evaluate(self, network, pipe_settings, demand_multiplier):
        self.calls += 1
        if not self.converge:
            return HydraulicResult({}, {}, False, "no convergence")
        d = {p.id: p.diameter for p in network.pipes}
        d.update({pid: s.diameter for pid, s in pipe_settings.items()})
        return HydraulicResult(
            {"J1": 0.1 * (d["P1"] + d["P2"]), "J2": 0.1 * (d["P2"] + d["P3"])},
            {"P1": 1.0, "P2": 1.0, "P3": 1.0},
            True,
        )


def build(min_pressure: float = 50.0, pipes: list[str] | None = None, solver: FakeSolver | None = None):
    result = parse_inp_text(INP)
    assert result.network is not None
    space = DesignSpace(result.network, CATALOG, pipes or ["P1", "P2", "P3"])
    fake = solver or FakeSolver()
    return CandidateEvaluator(space, DesignConstraints(min_pressure), fake, 1.0), fake


def brute_force_cost(evaluator: CandidateEvaluator) -> float:
    ids = evaluator.space.resizable_pipe_ids
    best = float("inf")
    # Exhaustive enumeration is practical here only because the fixture is tiny.
    for genes in itertools.product(range(evaluator.space.option_count), repeat=len(ids)):
        outcome = evaluator.evaluate(dict(zip(ids, genes, strict=True)))
        if outcome.feasible:
            best = min(best, outcome.total_cost)
    return best


SMALL = {"population_size": 30, "max_generations": 40, "stall_generations": 0}


def test_settings_are_validated() -> None:
    for bad in (
        {"algorithm": "unknown"},
        {"population_size": 1},
        {"max_generations": 0},
        {"tournament_size": 0},
        {"crossover_probability": 1.5},
        {"mutation_probability": -0.1},
        {"gene_mutation_probability": 2.0},
        {"elite_count": 100},
        {"stall_generations": -1},
    ):
        with pytest.raises(ValueError):
            GaSettings(**bad)
    assert GaSettings().population_size == 100
    assert GaSettings().algorithm == "S2OGA"
