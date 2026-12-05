"""Test catalog rules, discrete design spaces and hydraulic feasibility.

Small networks and a fake solver exercise catalog validation, cost and unit
conversion, fixed/forced pipes, constraints, solver failures and result
completeness. The fake records pipe settings, making solver inputs observable
without calling a native DLL. Dependencies: pytest and core/INP reader modules.
"""

import json
import math
from collections.abc import Mapping
from pathlib import Path

import pytest

from epanet_opl.core.catalog import (
    CatalogEntry,
    PipeCatalog,
    catalog_problems,
    load_catalog,
    save_catalog,
)
from epanet_opl.core.contracts import HydraulicResult, PipeSetting
from epanet_opl.core.design import DesignConstraints, DesignSpace, length_in_metres
from epanet_opl.core.evaluation import CandidateEvaluator, EvaluationStatus
from epanet_opl.core.existing_pipe_sets import ExistingPipeSet
from epanet_opl.core.network import Network
from epanet_opl.epanet.inp_reader import parse_inp_text

INP = """\
[JUNCTIONS]
 J1  0  10
 J2  0  5

[RESERVOIRS]
 R1  50

[PIPES]
 P1  R1  J1  100  200  130  0  Open
 P2  J1  J2  200  150  130  0  Open
 P3  R1  J2  300  150  130  0  Closed

[OPTIONS]
 Units {units}
 Headloss H-W

[END]
"""


def network(units: str = "LPS") -> Network:
    result = parse_inp_text(INP.format(units=units))
    assert result.network is not None, [str(i) for i in result.report.errors]
    return result.network


CATALOG = PipeCatalog(
    "USD",
    (
        CatalogEntry("PVC", 100, 140, 10.0),
        CatalogEntry("PVC", 200, 140, 25.0),
    ),
)


class FakeSolver:
    # Return controlled hydraulic values and retain inputs for assertions.
    def __init__(self, result: HydraulicResult) -> None:
        self.result = result
        self.calls: list[Mapping[str, PipeSetting]] = []

    def evaluate(self, network, pipe_settings, demand_multiplier):
        self.calls.append(dict(pipe_settings))
        return self.result


def hydraulics(p1: float, p2: float, v1: float = 1.0, v2: float = 1.0, converged: bool = True):
    return HydraulicResult(
        {"J1": p1, "J2": p2}, {"P1": v1, "P2": v2, "P3": 0.0}, converged, "" if converged else "failed"
    )


def test_catalog_validation_lists_problems() -> None:
    problems = catalog_problems(
        " ", [CatalogEntry("", 0, -1, -5), CatalogEntry("A", 100, 1, 1), CatalogEntry("a", 100, 1, 1)]
    )
    assert any("currency" in p for p in problems)
    assert any("material" in p for p in problems)
    assert any("diameter" in p for p in problems)
    assert any("roughness" in p for p in problems)
    assert any("cost" in p for p in problems)
    assert any("duplicate" in p for p in problems)
    with pytest.raises(ValueError):
        PipeCatalog("USD", ())


def test_catalog_round_trips_through_json(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    save_catalog(CATALOG, path)
    assert load_catalog(path) == CATALOG


def test_catalog_load_rejects_bad_files(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        load_catalog(path)
    path.write_text(json.dumps({"version": 99, "entries": []}), encoding="utf-8")
    with pytest.raises(ValueError):
        load_catalog(path)
    path.write_text(
        json.dumps({"version": 1, "currency": "USD", "entries": [{"material": "x"}]}), encoding="utf-8"
    )
    with pytest.raises(ValueError):
        load_catalog(path)


def test_design_space_rejects_bad_selection() -> None:
    net = network()
    with pytest.raises(ValueError):
        DesignSpace(net, CATALOG, [])
    with pytest.raises(ValueError):
        DesignSpace(net, CATALOG, ["NOPE"])
    with pytest.raises(ValueError, match="closed"):
        DesignSpace(net, CATALOG, ["P3"])


def test_cost_uses_length_times_cost_per_metre_for_resizable_pipes_only() -> None:
    space = DesignSpace(network(), CATALOG, ["P1", "P2"])
    assert space.total_cost({"P1": 0, "P2": 1}) == pytest.approx(100 * 10.0 + 200 * 25.0)
    settings = space.pipe_settings({"P1": 0, "P2": 1})
    assert settings == {"P1": PipeSetting(100, 140), "P2": PipeSetting(200, 140)}


def test_forced_pipes_are_costed_and_fixed_but_not_optimized() -> None:
    space = DesignSpace(network(), CATALOG, ["P1"], forced_entries={"P2": CATALOG.entries[1]})
    assert space.resizable_pipe_ids == ("P1",)
    assert space.forced_costs() == {"P2": pytest.approx(200 * 25.0)}
    assert space.total_cost({"P1": 0}) == pytest.approx(100 * 10.0 + 200 * 25.0)
    assert space.pipe_settings({"P1": 0})["P2"] == PipeSetting(200, 140)
    with pytest.raises(ValueError, match="forced"):
        DesignSpace(network(), CATALOG, ["P1"], forced_entries={"P1": CATALOG.entries[0]})


def test_cost_converts_us_lengths_to_metres() -> None:
    assert length_in_metres(100, "GPM") == pytest.approx(30.48)
    space = DesignSpace(network("GPM"), CATALOG, ["P1"])
    assert space.total_cost({"P1": 0}) == pytest.approx(30.48 * 10.0)


def test_us_dw_catalog_converts_roughness_and_prices_only_at_use() -> None:
    result = parse_inp_text(INP.format(units="GPM").replace("Headloss H-W", "Headloss D-W"))
    assert result.network is not None
    catalog = PipeCatalog(
        "USD", (CatalogEntry("Steel", 4, 0.1524, 12 / 0.3048),), "in", "D-W", "ft"
    )
    space = DesignSpace(result.network, catalog, ["P1"], forced_entries={"P2": catalog.entries[0]})
    assert catalog.entries[0].roughness == 0.1524
    assert space.pipe_settings({"P1": 0}) == {
        "P1": PipeSetting(4, pytest.approx(0.5)),
        "P2": PipeSetting(4, pytest.approx(0.5)),
    }
    assert space.total_cost({"P1": 0}) == pytest.approx((100 + 200) * 12)
    with pytest.raises(ValueError, match="roughness formula"):
        DesignSpace(result.network, CATALOG, ["P1"])


def test_design_space_uses_each_pipes_assigned_catalog() -> None:
    second_catalog = PipeCatalog(
        "USD",
        (
            CatalogEntry("DI", 150, 100, 30.0),
            CatalogEntry("DI", 250, 100, 50.0),
        ),
    )
    space = DesignSpace(
        network(),
        CATALOG,
        ["P1", "P2"],
        {"P1": CATALOG, "P2": second_catalog},
    )

    choices = {"P1": 1, "P2": 0}
    assert space.entries_for(choices) == {
        "P1": CATALOG.entries[1],
        "P2": second_catalog.entries[0],
    }
    assert space.pipe_settings(choices) == {
        "P1": PipeSetting(200, 140),
        "P2": PipeSetting(150, 100),
    }
    assert space.total_cost(choices) == pytest.approx(100 * 25 + 200 * 30)


def test_design_space_rejects_missing_or_mixed_currency_pipe_catalogs() -> None:
    net = network()
    with pytest.raises(ValueError, match="cover exactly"):
        DesignSpace(net, CATALOG, ["P1", "P2"], {"P1": CATALOG})

    other_currency = PipeCatalog(
        "EUR", (CatalogEntry("DI", 150, 100, 30.0),)
    )
    with pytest.raises(ValueError, match="same currency"):
        DesignSpace(net, CATALOG, ["P1", "P2"], {"P1": CATALOG, "P2": other_currency})


def test_existing_pipe_settings_are_applied_hydraulically_but_not_costed() -> None:
    fixed = ExistingPipeSet(
        "Old iron",
        (CatalogEntry("Cast iron", 75, 90, 0),),
        "mm",
    )
    space = DesignSpace(
        network(),
        CATALOG,
        ["P1"],
        {"P1": CATALOG},
        {"P1": "Design PVC"},
        {"P2": PipeSetting(75, 90)},
        {"P2": fixed.name},
    )
    solver = FakeSolver(hydraulics(30, 30))
    evaluation = CandidateEvaluator(space, DesignConstraints(20), solver, 1.0).evaluate({"P1": 0})

    assert solver.calls[0] == {
        "P1": PipeSetting(100, 140),
        "P2": PipeSetting(75, 90),
    }
    assert evaluation.total_cost == pytest.approx(100 * 10)
    assert space.resizable_pipe_ids == ("P1",)
    assert space.pipe_settings({"P1": 0})["P2"] == PipeSetting(75, 90)


def test_fixed_pipe_cannot_also_be_in_the_optimizer_chromosome() -> None:
    with pytest.raises(ValueError, match="non-optimizable"):
        DesignSpace(
            network(),
            CATALOG,
            ["P1", "P2"],
            {"P1": CATALOG, "P2": CATALOG},
            fixed_pipe_settings={"P2": PipeSetting(75, 90)},
        )


def test_choices_must_match_resizable_pipes_and_range() -> None:
    space = DesignSpace(network(), CATALOG, ["P1", "P2"])
    with pytest.raises(ValueError):
        space.total_cost({"P1": 0})
    with pytest.raises(ValueError):
        space.total_cost({"P1": 0, "P2": 5})
    with pytest.raises(ValueError):
        space.total_cost({"P1": 0, "P2": 0, "P3": 0})


def test_constraints_validate() -> None:
    with pytest.raises(ValueError):
        DesignConstraints(math.nan)
    with pytest.raises(ValueError):
        DesignConstraints(10, 0)
    assert DesignConstraints(10).max_velocity is None


def evaluator(result: HydraulicResult, constraints: DesignConstraints) -> CandidateEvaluator:
    space = DesignSpace(network(), CATALOG, ["P1", "P2"])
    return CandidateEvaluator(space, constraints, FakeSolver(result), 1.0)


def test_feasible_design() -> None:
    ev = evaluator(hydraulics(30, 25), DesignConstraints(20, 2.0)).evaluate({"P1": 0, "P2": 0})
    assert ev.feasible and ev.status is EvaluationStatus.FEASIBLE
    assert ev.violation == 0
    assert ev.total_cost == pytest.approx(100 * 10 + 200 * 10)
    assert (ev.min_pressure, ev.min_pressure_node) == (25, "J2")


def test_pressure_exactly_at_limit_is_feasible() -> None:
    ev = evaluator(hydraulics(20, 20), DesignConstraints(20)).evaluate({"P1": 0, "P2": 0})
    assert ev.feasible


def test_violation_is_sum_of_pressure_shortfall_and_velocity_excess() -> None:
    constraints = DesignConstraints(20, 1.5)
    ev = evaluator(hydraulics(15, 18, v1=2.0, v2=1.0), constraints).evaluate({"P1": 0, "P2": 0})
    assert ev.status is EvaluationStatus.CONSTRAINT_VIOLATION and not ev.feasible
    assert ev.pressure_shortfalls == {"J1": 5, "J2": 2}
    assert ev.velocity_excesses == {"P1": 0.5}
    assert ev.violation == pytest.approx(7.5)
    assert ev.max_velocity_pipe == "P1"


def test_velocity_is_ignored_when_no_limit() -> None:
    ev = evaluator(hydraulics(30, 30, v1=9.0), DesignConstraints(20)).evaluate({"P1": 0, "P2": 0})
    assert ev.feasible and ev.max_velocity == 9.0


def test_non_convergence_is_never_feasible() -> None:
    ev = evaluator(hydraulics(99, 99, converged=False), DesignConstraints(20)).evaluate({"P1": 0, "P2": 0})
    assert ev.status is EvaluationStatus.SOLVER_FAILED and not ev.feasible
    assert math.isinf(ev.violation)
    assert "failed" in ev.message


def test_missing_results_count_as_solver_failure() -> None:
    partial = HydraulicResult({"J1": 30}, {"P1": 1, "P2": 1, "P3": 0}, True)
    ev = evaluator(partial, DesignConstraints(20)).evaluate({"P1": 0, "P2": 0})
    assert ev.status is EvaluationStatus.SOLVER_FAILED
    assert "J2" in ev.message


def test_solver_receives_catalog_diameters() -> None:
    solver = FakeSolver(hydraulics(30, 30))
    space = DesignSpace(network(), CATALOG, ["P1", "P2"])
    CandidateEvaluator(space, DesignConstraints(20), solver, 1.0).evaluate({"P1": 1, "P2": 0})
    assert solver.calls[0] == {"P1": PipeSetting(200, 140), "P2": PipeSetting(100, 140)}


def test_invalid_multiplier_is_rejected() -> None:
    space = DesignSpace(network(), CATALOG, ["P1"])
    with pytest.raises(ValueError):
        CandidateEvaluator(space, DesignConstraints(20), FakeSolver(hydraulics(1, 1)), 0)
