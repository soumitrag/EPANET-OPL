"""Exercise common behavior across all four optimization engines.

Tests check engine registration, shared settings, caching, telescoping,
feasible cost reduction and worker pause/stop behavior. Small fake solvers
avoid native hydraulics; a subprocess checks the application's imports.
Dependencies: pytest, NumPy, PySide6 via the main window, optimizer modules
and test helpers from ``test_ga`` and ``test_s2oga``.
"""

import subprocess
import sys
import threading

import numpy as np
import pytest

from epanet_opl.optimization.ga import GaResult, GaSettings
from epanet_opl.optimization.s2ode import S2DEOptimizer
from epanet_opl.optimization.s2oga import S2GAOptimizer
from epanet_opl.optimization.s2oml import S2MLOptimizer
from epanet_opl.optimization.s2ops import S2PSOptimizer
from epanet_opl.ui.main_window import _OPTIMIZERS
from tests.test_ga import build
from tests.test_s2oga import FlowFakeSolver


def test_application_import_does_not_load_deap() -> None:
    # A separate interpreter prevents already-imported modules masking a dependency.
    code = """
import builtins
original_import = builtins.__import__
def guarded_import(name, *args, **kwargs):
    if name == "deap" or name.startswith("deap."):
        raise AssertionError("Application attempted to import DEAP")
    return original_import(name, *args, **kwargs)
builtins.__import__ = guarded_import
from epanet_opl.ui.main_window import _OPTIMIZERS
assert set(_OPTIMIZERS) == {"S2OGA", "S2ODE", "S2OPS", "S2OML"}
"""
    subprocess.run([sys.executable, "-c", code], check=True)


@pytest.mark.parametrize(
    ("algorithm", "optimizer_type"),
    (
        ("S2OGA", S2GAOptimizer),
        ("S2ODE", S2DEOptimizer),
        ("S2OPS", S2PSOptimizer),
        ("S2OML", S2MLOptimizer),
    ),
)
def test_selected_optimizer_runs_with_shared_settings(
    algorithm: str,
    optimizer_type: type[S2GAOptimizer | S2DEOptimizer | S2PSOptimizer | S2MLOptimizer],
) -> None:
    assert _OPTIMIZERS[algorithm] is optimizer_type
    evaluator, _ = build(min_pressure=0, solver=FlowFakeSolver())
    settings = GaSettings(
        algorithm=algorithm,
        population_size=8,
        max_generations=1,
        stall_generations=0,
        seed=1,
        seed_largest_design=False,
    )

    result = _OPTIMIZERS[algorithm](evaluator, settings).run()

    assert isinstance(result, GaResult)
    assert result.settings.algorithm == algorithm
    assert result.history


@pytest.mark.parametrize(
    "optimizer_type", (S2DEOptimizer, S2PSOptimizer, S2MLOptimizer)
)
def test_non_ga_optimizer_cache_is_bounded_and_best_is_retained(optimizer_type) -> None:
    evaluator, solver = build(min_pressure=0)
    optimizer = optimizer_type(evaluator, GaSettings(population_size=2))
    optimizer._cache_limit = 2

    best = optimizer._evaluate((0, 0, 0))
    optimizer._evaluate((1, 0, 0))
    optimizer._evaluate((2, 0, 0))

    assert len(optimizer._cache) == 2
    assert optimizer._best_feasible() == best
    assert optimizer._evaluation_count() == solver.calls == 3


def test_s2oml_cost_estimates_match_catalog_cost_model() -> None:
    evaluator, _ = build(min_pressure=0)
    optimizer = S2MLOptimizer(evaluator, GaSettings(algorithm="S2OML"))

    ranks = np.array([[0, 1, 2], [3, 0, 1]], dtype=np.int32)
    estimated = optimizer._estimate_batch_costs(ranks)
    expected = []
    for row in ranks:
        choices = {
            pipe_id: optimizer._rank_to_choice[gene][int(rank)]
            for gene, (pipe_id, rank) in enumerate(zip(optimizer._pipe_ids, row, strict=True))
        }
        expected.append(evaluator.space.total_cost(choices))

    np.testing.assert_allclose(estimated, expected)


def test_batch_cost_reduction_splits_infeasible_changes_and_keeps_feasibility() -> None:
    evaluator, _ = build(min_pressure=60)
    optimizer = S2DEOptimizer(evaluator, GaSettings(algorithm="S2ODE"))
    largest = optimizer._evaluate((3, 3, 3))

    improved = optimizer._batch_cost_reduction(max_evaluations=100, group_size=3)

    assert improved is not None and improved.feasible
    assert improved.total_cost < largest.total_cost


@pytest.mark.parametrize(
    "optimizer_type", (S2GAOptimizer, S2DEOptimizer, S2PSOptimizer, S2MLOptimizer)
)
def test_telescoping_is_applied_before_hydraulic_evaluation(optimizer_type) -> None:
    evaluator, solver = build(min_pressure=0, solver=FlowFakeSolver())
    optimizer = optimizer_type(
        evaluator, GaSettings(algorithm="S2OGA", implement_telescoping=True)
    )
    with evaluator.session() as live:
        optimizer.evaluator = live
        optimizer._prepare_telescoping()
        evaluation = optimizer._evaluate((0, 3, 3))

    diameters = [
        evaluator.space.catalog.entries[evaluation.choices[pipe_id]].diameter
        for pipe_id in optimizer._pipe_ids
    ]
    assert solver.baseline_calls == 1
    assert all(diameters[int(up)] >= diameters[int(down)] for up, down in optimizer.repair_pairs)


@pytest.mark.parametrize(
    ("algorithm", "optimizer_type"),
    (
        ("S2OGA", S2GAOptimizer),
        ("S2ODE", S2DEOptimizer),
        ("S2OPS", S2PSOptimizer),
        ("S2OML", S2MLOptimizer),
    ),
)
def test_telescoping_can_be_disabled_without_topology_solver(algorithm, optimizer_type) -> None:
    evaluator, _ = build(min_pressure=0)
    result = optimizer_type(
        evaluator,
        GaSettings(
            algorithm=algorithm,
            population_size=8,
            max_generations=1,
            stall_generations=0,
            implement_telescoping=False,
        ),
    ).run()

    assert result.best_feasible is not None


def test_pause_waits_at_progress_and_start_resumes_it() -> None:
    from epanet_opl.ui.workers import OptimizationWorker

    worker = OptimizationWorker(None)  # type: ignore[arg-type]
    worker.set_paused(True)
    progress_returned = threading.Event()
    thread = threading.Thread(
        target=lambda: (worker._on_progress(object()), progress_returned.set())
    )

    thread.start()
    assert not progress_returned.wait(0.05)
    worker.set_paused(False)
    assert progress_returned.wait(1)
    thread.join(timeout=1)
    assert not thread.is_alive()


def test_stop_releases_pause_wait() -> None:
    from epanet_opl.ui.workers import OptimizationWorker

    worker = OptimizationWorker(None)  # type: ignore[arg-type]
    worker.set_paused(True)
    progress_returned = threading.Event()
    thread = threading.Thread(
        target=lambda: (worker._on_progress(object()), progress_returned.set())
    )

    thread.start()
    assert not progress_returned.wait(0.05)
    worker.request_stop()
    assert progress_returned.wait(1)
    thread.join(timeout=1)
    assert not thread.is_alive()
