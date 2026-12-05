"""Test persisted run records and comparison of equivalent design inputs.

The helper builds a small feasible optimizer run; tests verify stored settings
and pipe data, comparison keys, best-cost selection and invalid history.
Files are written to pytest temporary directories. Dependencies: pytest,
standard-library JSON/dataclasses, core report/history modules, S2OGA and
fake-solver fixtures from ``test_s2oga``.
"""

import json
from dataclasses import replace

import pytest

from epanet_opl.core.catalog import CatalogEntry, PipeCatalog
from epanet_opl.core.contracts import PipeSetting
from epanet_opl.core.design import DesignConstraints, DesignSpace
from epanet_opl.core.report import RunContext
from epanet_opl.core.run_history import RunHistory, build_run_record, comparison_key
from epanet_opl.core.units import unit_labels
from epanet_opl.optimization.ga import GaSettings
from epanet_opl.optimization.s2oga import S2GAOptimizer
from tests.test_s2oga import build


def make_run():
    # A small deterministic search provides a complete feasible history record.
    evaluator, _ = build(min_pressure=0)
    result = S2GAOptimizer(
        evaluator, GaSettings(population_size=5, max_generations=1, seed=7)
    ).run()
    context = RunContext(
        model_name="network.inp",
        flow_units="LPS",
        headloss_formula="H-W",
        units=unit_labels("LPS"),
        roughness_unit="Hazen-Williams C",
        constraints=evaluator.constraints,
        demand_multiplier=1,
        demand_basis="steady",
        space=evaluator.space,
        dll_path="epanet2.dll",
    )
    return context, result


def test_record_persists_parameters_and_complete_pipe_diameters(tmp_path):
    context, result = make_run()
    record = build_run_record(context, result, "S2OGA")
    history = RunHistory(tmp_path / "runs.jsonl")
    assert history.best_cost(comparison_key(context)) is None
    history.append(record)
    restored = json.loads(history.path.read_text(encoding="utf-8"))
    assert restored["engine"] == "S2OGA"
    assert restored["ga_settings"] == {
        "algorithm": "S2OGA",
        "population_size": 5, "max_generations": 1, "tournament_size": 3,
        "crossover_probability": 0.8, "mutation_probability": 0.3,
        "gene_mutation_probability": None, "elite_count": 1,
        "stall_generations": 30, "seed": 7, "seed_largest_design": True,
        "implement_telescoping": True,
    }
    assert restored["model_source_inp"] == context.space.network.source_text
    assert len(restored["pipes"]) == len(context.space.network.pipes)
    expected = context.space.pipe_settings(result.best_feasible.choices)
    assert {pipe["id"]: pipe["diameter"] for pipe in restored["pipes"]} == {
        pipe.id: expected[pipe.id].diameter for pipe in context.space.network.pipes
    }
    assert RunHistory(history.path).best_cost(comparison_key(context)) == result.best_feasible.total_cost


def test_comparison_excludes_different_model_limits_demand_and_pipe_data(tmp_path):
    context, result = make_run()
    history = RunHistory(tmp_path / "runs.jsonl")
    history.append(build_run_record(context, result, "S2OGA"))
    network = context.space.network
    changed_source = replace(network, source_text=network.source_text + "\n; modified")
    changed_catalog = PipeCatalog("USD", (CatalogEntry("PVC", 100, 140, 11),))
    changed_space = DesignSpace(network, changed_catalog, context.space.resizable_pipe_ids)
    fixed_space = DesignSpace(
        network, context.space.catalog, ["P1"], fixed_pipe_settings={"P2": PipeSetting(125, 90)}
    )
    alternatives = [
        replace(context, constraints=DesignConstraints(10)),
        replace(context, demand_multiplier=2),
        replace(context, demand_basis="peak"),
        replace(context, implement_telescoping=False),
        replace(context, space=changed_space),
        replace(context, space=fixed_space),
        replace(context, space=DesignSpace(changed_source, context.space.catalog, ["P1", "P2", "P3"])),
    ]
    assert all(history.best_cost(comparison_key(other)) is None for other in alternatives)
    assert history.best_cost(comparison_key(context)) == result.best_feasible.total_cost


def test_best_uses_lowest_of_all_matching_records_and_reports_bad_history(tmp_path):
    context, result = make_run()
    history = RunHistory(tmp_path / "runs.jsonl")
    record = build_run_record(context, result, "S2OGA")
    for cost in (30, 10, 20):
        record["outcome"]["total_cost"] = cost
        history.append(record)
    assert history.best_cost(comparison_key(context)) == 10
    with history.path.open("a", encoding="utf-8") as file:
        file.write("not json\n")
    with pytest.raises(ValueError, match="line 4"):
        history.best_cost(comparison_key(context))


def test_comparison_keys_include_telescoping_selection_not_engine():
    context, _result = make_run()
    telescoping = comparison_key(context)
    unconstrained = comparison_key(replace(context, implement_telescoping=False))
    assert telescoping != unconstrained
    for algorithm in ("S2OPS", "S2OML"):
        assert comparison_key(replace(context, ga_engine=algorithm)) == telescoping


def test_infeasible_results_are_not_recorded():
    evaluator, _ = build(min_pressure=1000)
    result = S2GAOptimizer(evaluator, GaSettings(population_size=5, max_generations=1)).run()
    context, _ = make_run()
    assert result.best_feasible is None
    with pytest.raises(ValueError, match="feasible"):
        build_run_record(context, result, "S2OGA")
