"""Test the genetic optimizer, baseline topology and telescoping repair.

The fake flow solver supplies a deterministic topology without a DLL.
Tests compare small results with brute force and cover reproducibility, failure,
stopping, caching, heterogeneous catalogs and topology/repair edge cases.
Dependencies: pytest, NumPy, core design/evaluation/reader modules, S2OGA,
topology helpers and shared fake fixtures from ``test_ga``.
"""

import random
from itertools import product

import numpy as np
import pytest

from epanet_opl.core.catalog import CatalogEntry, PipeCatalog
from epanet_opl.core.contracts import PipeSetting
from epanet_opl.core.design import DesignConstraints, DesignSpace
from epanet_opl.core.evaluation import CandidateEvaluator
from epanet_opl.epanet.inp_reader import parse_inp_text
from epanet_opl.optimization.ga import GaSettings, StopReason
from epanet_opl.optimization.s2oga import S2Optimizer
from epanet_opl.optimization.topology import NetworkTopologyAnalyzer
from tests.test_ga import CATALOG, SMALL, FakeSolver, brute_force_cost
from tests.test_ga import build as build_ga


class FlowFakeSolver(FakeSolver):
    # Extend the shared fake with the baseline-flow topology protocol.
    def __init__(self, converge=True, edges=None):
        super().__init__(converge)
        self.edges = edges or [(1, 1, 2, 1), (2, 2, 3, 1), (3, 1, 3, 1)]
        self.baseline_calls = 0

    def topology_pipe_indices(self, pipe_ids):
        return tuple(int(pipe_id[1:]) for pipe_id in pipe_ids)

    def baseline_flow_topology(self, pipe_indices, baseline_diameter, fixed_settings):
        self.baseline_calls += 1
        return 1, self.edges, ()


def build(min_pressure=50.0, pipes=None, solver=None):
    return build_ga(min_pressure, pipes, solver or FlowFakeSolver())


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_finds_small_brute_force_optimum(seed):
    evaluator, solver = build()
    expected = brute_force_cost(evaluator)
    solver.calls = 0
    result = S2Optimizer(evaluator, GaSettings(seed=seed, **SMALL)).run()
    assert result.best_feasible is not None
    assert result.best_feasible.total_cost == pytest.approx(expected)
    assert solver.calls == result.evaluations <= 4**3


def test_reproducibility_and_does_not_change_global_random_state():
    random.seed(123)
    state = random.getstate()
    first = S2Optimizer(build()[0], GaSettings(seed=7, **SMALL)).run()
    assert random.getstate() == state
    second = S2Optimizer(build()[0], GaSettings(seed=7, **SMALL)).run()
    assert first.history == second.history
    assert first.best_feasible.choices == second.best_feasible.choices


def test_infeasible_and_solver_failure_are_not_reported_as_optimal():
    result = S2Optimizer(build(min_pressure=1000)[0], GaSettings(seed=1, **SMALL)).run()
    assert result.best_feasible is None
    assert result.least_violating is not None and not result.least_violating.feasible
    assert any("not a valid optimum" in warning for warning in result.warnings)
    result = S2Optimizer(build(solver=FlowFakeSolver(converge=False))[0], GaSettings(seed=1, **SMALL)).run()
    assert result.best_feasible is None
    assert any("failed hydraulically" in warning for warning in result.warnings)


def test_stop_stall_progress_and_single_pipe():
    evaluator, _ = build(min_pressure=0, pipes=["P1"])
    seen = []
    result = S2Optimizer(evaluator, GaSettings(population_size=5, max_generations=4)).run(
        on_generation=seen.append, should_stop=lambda: True
    )
    assert result.cancelled and result.stop_reason == StopReason.CANCELLED
    assert seen == list(result.history) and len(seen) == 1
    result = S2Optimizer(
        build()[0], GaSettings(population_size=10, max_generations=50, stall_generations=2)
    ).run()
    assert result.stop_reason == StopReason.STALLED and len(result.history) < 51


def test_heterogeneous_catalog_sizes_and_elitism():
    evaluator, _ = build()
    small = PipeCatalog("USD", (CATALOG.entries[0],))
    space = DesignSpace(
        evaluator.space.network, CATALOG, ["P1", "P2"],
        {"P1": small, "P2": CATALOG},
    )
    evaluator = CandidateEvaluator(space, DesignConstraints(0), FlowFakeSolver(), 1)
    result = S2Optimizer(
        evaluator, GaSettings(population_size=9, max_generations=10, elite_count=2, seed=4)
    ).run()
    assert result.best_feasible is not None
    assert result.best_feasible.choices["P1"] == 0
    assert 0 <= result.best_feasible.choices["P2"] < 4
    ranks = [(row.best_violation, row.best_cost) for row in result.history]
    assert ranks == sorted(ranks, reverse=True)


def test_uses_largest_design_seed():
    evaluator, _ = build()
    settings = GaSettings(population_size=2, max_generations=1, seed_largest_design=True)
    optimizer = S2Optimizer(evaluator, settings)
    optimizer.run(should_stop=lambda: True)
    assert tuple(optimizer._largest_design()) in optimizer._cache


def test_cache_eviction_preserves_best_and_counts_repeated_evaluations():
    evaluator, solver = build(min_pressure=0)
    optimizer = S2Optimizer(evaluator, GaSettings(population_size=3))
    optimizer._prepare_telescoping()
    optimizer._cache_limit = 2
    best = optimizer._evaluate((0, 0, 0))
    optimizer._evaluate((3, 0, 0))
    optimizer._evaluate((3, 3, 0))

    assert len(optimizer._cache) == 2
    assert optimizer._best_feasible() == best
    history = []
    optimizer._record(0, history, None)
    assert history[0].evaluations == 3
    assert history[0].best_feasible_cost == best.total_cost

    optimizer._evaluate((0, 0, 0))
    assert optimizer._evaluation_count() == solver.calls == 4
    assert optimizer._best_feasible() == best


def test_graded_low_cost_seed_does_not_require_largest_seed():
    evaluator, _ = build(min_pressure=0)
    optimizer = S2Optimizer(
        evaluator, GaSettings(population_size=6, seed_largest_design=False, seed=3)
    )
    result = optimizer.run(should_stop=lambda: True)
    assert result.history[0].best_feasible_cost == pytest.approx(6000)


def test_polish_is_bounded_and_preserves_telescoping():
    evaluator, solver = build(min_pressure=0)
    optimizer = S2Optimizer(evaluator, GaSettings())
    optimizer._prepare_telescoping()
    initial = optimizer._evaluate((3, 3, 3))
    calls = solver.calls

    optimizer._polish_cost()

    assert solver.calls - calls <= 2 * len(optimizer._pipe_ids)
    best = optimizer._best_feasible()
    assert best is not None and best.total_cost < initial.total_cost
    genes = [best.choices[pipe_id] for pipe_id in optimizer._pipe_ids]
    assert optimizer.enforce_telescoping(genes.copy()) == genes


def test_stop_requested_after_last_generation_cancels_polish():
    evaluator, _ = build(min_pressure=0)
    stop = False

    def on_generation(stats):
        nonlocal stop
        if stats.generation == 1:
            stop = True

    result = S2Optimizer(
        evaluator, GaSettings(population_size=6, max_generations=1, stall_generations=0)
    ).run(on_generation=on_generation, should_stop=lambda: stop)

    assert result.cancelled and result.stop_reason == StopReason.CANCELLED
    assert result.evaluations == result.history[-1].evaluations


def test_progress_retains_current_design_without_retaining_all_hydraulic_snapshots():
    evaluator, _ = build(min_pressure=0)
    seen = []
    result = S2Optimizer(
        evaluator, GaSettings(population_size=6, max_generations=3, stall_generations=0)
    ).run(on_generation=seen.append)

    assert all(stats.best_feasible is not None for stats in seen)
    assert all(stats.best_feasible is None for stats in result.history)
    assert result.best_feasible is not None
    assert result.history[-1].best_feasible_cost == seen[-1].best_feasible_cost


def test_topology_branches_reverse_flow_loops_and_pair_order():
    # Pipe order intentionally differs from hydraulic order. The 5 -> 2 edge is feedback.
    edges = [
        (4, 3, 5, 1), (1, 2, 1, -1), (5, 5, 2, 1),
        (3, 2, 4, 1), (2, 2, 3, 1), (6, 3, 6, 1),
        (7, 3, 7, 1), (8, 3, 8, 1),
    ]
    analyzer = NetworkTopologyAnalyzer({})
    pairs = analyzer.extract_directed_pairs(FlowFakeSolver(edges=edges), tuple(range(1, 9)), 400)
    assert pairs.dtype == np.int32 and pairs.shape == (8, 2)
    assert pairs.tolist() == [
        [0, 2], [0, 1], [4, 2], [4, 1],
        [1, 3], [1, 5], [1, 6], [1, 7],
    ]


def test_empty_topology_and_unreachable_pipes():
    analyzer = NetworkTopologyAnalyzer({})
    edges = [(1, 1, 2, 1), (2, 3, 4, 1)]
    pairs = analyzer.extract_directed_pairs(FlowFakeSolver(edges=edges), (1, 2), 400)
    assert pairs.shape == (0, 2) and pairs.dtype == np.int32
    assert analyzer.unreachable_pipes == (2,)


def test_unreachable_pipes_and_baseline_warnings_are_reported():
    class WarningSolver(FlowFakeSolver):
        def baseline_flow_topology(self, pipe_indices, baseline_diameter, fixed_settings):
            source, edges, _ = super().baseline_flow_topology(
                pipe_indices, baseline_diameter, fixed_settings
            )
            return source, edges, ("baseline warning",)

    solver = WarningSolver(edges=[(1, 1, 2, 1), (2, 3, 4, 1), (3, 5, 6, 1)])
    evaluator, _ = build(min_pressure=0, solver=solver)
    result = S2Optimizer(evaluator, GaSettings(population_size=2, max_generations=1)).run()
    assert any("baseline warning" in warning for warning in result.warnings)
    assert any("P2, P3" in warning for warning in result.warnings)


def test_nonfinite_baseline_flow_is_rejected():
    analyzer = NetworkTopologyAnalyzer({})
    with pytest.raises(RuntimeError, match="Non-finite baseline flow"):
        analyzer.extract_directed_pairs(FlowFakeSolver(edges=[(1, 1, 2, float("nan"))]), (1,), 200)


def _catalog(*diameters):
    return PipeCatalog("USD", tuple(CatalogEntry("PVC", d, 140, d) for d in diameters))


def _fixed_chain_optimizer(forced, resizable, existing=None, catalogs=None, settings=None):
    evaluator, _ = build()
    space = DesignSpace(
        evaluator.space.network, CATALOG, resizable,
        catalogs_by_pipe=catalogs,
        fixed_pipe_settings=existing,
        forced_entries={pipe_id: CatalogEntry("PVC", diameter, 140, 1)
                        for pipe_id, diameter in forced.items()},
    )
    solver = FlowFakeSolver(edges=[(1, 1, 2, 1), (2, 2, 3, 1), (3, 3, 4, 1)])
    return S2Optimizer(
        CandidateEvaluator(space, DesignConstraints(0), solver, 1),
        settings or GaSettings(),
    )


def test_set_diameter_constrains_upstream_across_existing_pipe():
    optimizer = _fixed_chain_optimizer(
        {"P3": 300}, ["P1"], existing={"P2": PipeSetting(400, 90)}
    )
    optimizer._prepare_telescoping()
    assert optimizer.enforce_telescoping([0]) == [2]
    result = optimizer._evaluate((0,))
    assert result.choices["P1"] == 2
    assert optimizer.evaluator.space.fixed_pipe_settings["P2"].diameter == 400
    assert optimizer.evaluator.space.fixed_pipe_settings["P3"].diameter == 300


def test_set_diameter_constrains_downstream_across_existing_pipe():
    optimizer = _fixed_chain_optimizer(
        {"P1": 200}, ["P3"], existing={"P2": PipeSetting(100, 90)}
    )
    optimizer._prepare_telescoping()
    assert optimizer.enforce_telescoping([3]) == [1]


def test_set_diameter_is_ignored_when_telescoping_is_disabled():
    optimizer = _fixed_chain_optimizer(
        {"P3": 300}, ["P1"], existing={"P2": PipeSetting(400, 90)},
        settings=GaSettings(implement_telescoping=False),
    )
    result = optimizer.run()
    assert result.best_feasible is not None
    assert result.best_feasible.choices["P1"] == 0


def test_set_diameter_fails_when_upstream_catalog_is_too_small():
    optimizer = _fixed_chain_optimizer(
        {"P3": 300}, ["P1"], existing={"P2": PipeSetting(400, 90)},
        catalogs={"P1": _catalog(200, 100)},
    )
    with pytest.raises(ValueError, match="Telescoping is impossible.*P1.*P3"):
        optimizer._prepare_telescoping()


def test_conflicting_set_diameters_fail_without_changing_either_pipe():
    optimizer = _fixed_chain_optimizer({"P1": 100, "P2": 300}, ["P3"])
    with pytest.raises(ValueError, match="Telescoping is impossible.*P1.*P2"):
        optimizer._prepare_telescoping()


def test_set_diameter_constrains_all_upstream_branches_with_distinct_catalogs():
    evaluator, _ = build()
    catalogs = {"P1": _catalog(400, 100, 300), "P2": _catalog(200, 400)}
    space = DesignSpace(
        evaluator.space.network, CATALOG, ["P1", "P2"], catalogs,
        forced_entries={"P3": CatalogEntry("PVC", 300, 140, 1)},
    )
    solver = FlowFakeSolver(edges=[(1, 1, 2, 1), (2, 1, 2, 1), (3, 2, 3, 1)])
    optimizer = S2Optimizer(
        CandidateEvaluator(space, DesignConstraints(0), solver, 1),
        GaSettings(population_size=6, max_generations=2, seed=2),
    )
    optimizer.run()
    for first, second in optimizer._cache:
        assert catalogs["P1"].entries[first].diameter >= 300
        assert catalogs["P2"].entries[second].diameter >= 300


def test_set_diameters_constrain_optimizable_pipe_between_them():
    optimizer = _fixed_chain_optimizer({"P1": 300, "P3": 200}, ["P2"])
    optimizer._prepare_telescoping()
    assert optimizer.enforce_telescoping([0]) == [1]
    assert optimizer.enforce_telescoping([3]) == [2]


def test_set_diameters_fail_when_intermediate_catalog_cannot_satisfy_both():
    optimizer = _fixed_chain_optimizer(
        {"P1": 300, "P3": 200}, ["P2"], catalogs={"P2": _catalog(100, 400)}
    )
    with pytest.raises(ValueError, match="Telescoping is impossible.*P2"):
        optimizer._prepare_telescoping()


def test_unreachable_fixed_new_pipe_reports_omitted_constraints():
    optimizer = _fixed_chain_optimizer({"P3": 300}, ["P1"])
    optimizer.evaluator.solver.edges = [(1, 1, 2, 1), (2, 2, 3, 1), (3, 4, 5, 1)]
    optimizer._prepare_telescoping()
    assert optimizer.enforce_telescoping([0]) == [0]
    assert any("fixed New pipes" in warning and "P3" in warning
               for warning in optimizer._topology_warnings)


def test_repairs_unsorted_heterogeneous_catalogs_before_every_evaluation():
    evaluator, _ = build()
    upstream, downstream = _catalog(300, 100), _catalog(200, 400)
    space = DesignSpace(
        evaluator.space.network, upstream, ["P1", "P2"],
        {"P1": upstream, "P2": downstream},
    )
    solver = FlowFakeSolver(edges=[(1, 1, 2, 1), (2, 2, 3, 1), (3, 3, 1, 1)])
    optimizer = S2Optimizer(
        CandidateEvaluator(space, DesignConstraints(0), solver, 1),
        GaSettings(population_size=20, max_generations=4, stall_generations=0, seed=2),
    )
    optimizer.run()
    assert solver.baseline_calls == 1
    assert optimizer.repair_pairs.tolist() == [[0, 1]]
    assert optimizer.enforce_telescoping([1, 1]) == [0, 0]
    for up, down in optimizer._cache:
        assert upstream.entries[up].diameter >= downstream.entries[down].diameter


def test_impossible_catalogs_fail_explicitly():
    evaluator, _ = build()
    upstream, downstream = _catalog(100), _catalog(200)
    space = DesignSpace(
        evaluator.space.network, upstream, ["P1", "P2"],
        {"P1": upstream, "P2": downstream},
    )
    solver = FlowFakeSolver(edges=[(1, 1, 2, 1), (2, 2, 3, 1), (3, 3, 1, 1)])
    optimizer = S2Optimizer(
        CandidateEvaluator(space, DesignConstraints(0), solver, 1), GaSettings()
    )
    with pytest.raises(ValueError, match="Telescoping is impossible.*P1.*P2"):
        optimizer.run()
    assert solver.calls == 0


def test_solver_without_flow_topology_is_rejected():
    evaluator, _ = build_ga()
    with pytest.raises(TypeError, match="flow topology capable"):
        S2Optimizer(evaluator, GaSettings()).run()


def test_exhaustive_multilevel_branch_and_merge_repairs():
    text = """\
[JUNCTIONS]
 J1 0 1
 J2 0 1
 J3 0 1
 J4 0 1
 J5 0 1
[RESERVOIRS]
 R1 50
[PIPES]
 P1 R1 J1 100 200 130 0 Open
 P2 J1 J2 100 200 130 0 Open
 P3 J1 J3 100 200 130 0 Open
 P4 J2 J4 100 200 130 0 Open
 P5 J3 J4 100 200 130 0 Open
 P6 J4 J5 100 200 130 0 Open
[OPTIONS]
 Units LPS
 Headloss H-W
[END]
"""
    network = parse_inp_text(text).network
    assert network is not None
    catalogs = {
        "P1": _catalog(300, 100, 200),
        "P2": _catalog(100, 300),
        "P3": _catalog(200, 300),
        "P4": _catalog(100, 200),
        "P5": _catalog(300, 200),
        "P6": _catalog(200, 100),
    }
    edges = [(1, 1, 2, 1), (2, 2, 3, 1), (3, 2, 4, 1),
             (4, 3, 5, 1), (5, 4, 5, 1), (6, 5, 6, 1)]
    solver = FlowFakeSolver(edges=edges)
    space = DesignSpace(network, catalogs["P1"], list(catalogs), catalogs)
    optimizer = S2Optimizer(CandidateEvaluator(space, DesignConstraints(0), solver, 1), GaSettings())
    optimizer._prepare_telescoping()
    assert optimizer.repair_pairs.tolist() == [[0, 1], [0, 2], [1, 3], [2, 4], [3, 5], [4, 5]]
    for genes in product(*(range(len(catalog)) for catalog in catalogs.values())):
        chromosome = np.array(genes, dtype=np.int32)
        assert optimizer.enforce_telescoping(chromosome) is chromosome
        diameters = [
            catalog.entries[gene].diameter
            for catalog, gene in zip(catalogs.values(), chromosome, strict=True)
        ]
        assert all(diameters[up] >= diameters[down] for up, down in optimizer.repair_pairs)
        repaired = chromosome.copy()
        optimizer.enforce_telescoping(chromosome)
        np.testing.assert_array_equal(chromosome, repaired)
