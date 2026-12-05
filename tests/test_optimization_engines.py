"""Exercise the supported S2OGA optimizer and shared worker behavior.

Small fake solvers avoid native hydraulics; a subprocess checks the
application's imports.
Dependencies: pytest, PySide6 via the main window, optimizer modules
and test helpers from ``test_ga`` and ``test_s2oga``.
"""

import subprocess
import sys
import threading

import pytest

from epanet_opl.optimization.ga import GaResult, GaSettings
from epanet_opl.optimization.s2oga import S2GAOptimizer
from epanet_opl.ui.main_window import _OPTIMIZERS
from tests.test_ga import build
from tests.test_s2oga import FlowFakeSolver


def test_application_import_registers_only_s2oga() -> None:
    code = """
import builtins
original_import = builtins.__import__
def guarded_import(name, *args, **kwargs):
    if name == "deap" or name.startswith("deap."):
        raise AssertionError("Application attempted to import DEAP")
    return original_import(name, *args, **kwargs)
builtins.__import__ = guarded_import
from epanet_opl.ui.main_window import _OPTIMIZERS
assert set(_OPTIMIZERS) == {"S2OGA"}
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def test_only_s2oga_runs_and_other_engine_settings_are_rejected() -> None:
    assert _OPTIMIZERS == {"S2OGA": S2GAOptimizer}
    evaluator, _ = build(min_pressure=0, solver=FlowFakeSolver())
    settings = GaSettings(
        population_size=8,
        max_generations=1,
        stall_generations=0,
        seed=1,
        seed_largest_design=False,
    )

    result = _OPTIMIZERS["S2OGA"](evaluator, settings).run()

    assert isinstance(result, GaResult)
    assert result.settings.algorithm == "S2OGA"
    assert result.history
    with pytest.raises(ValueError, match="algorithm must be S2OGA"):
        GaSettings(algorithm="S2ODE")


def test_telescoping_is_applied_before_hydraulic_evaluation() -> None:
    evaluator, solver = build(min_pressure=0, solver=FlowFakeSolver())
    optimizer = S2GAOptimizer(evaluator, GaSettings(implement_telescoping=True))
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


def test_telescoping_can_be_disabled_without_topology_solver() -> None:
    evaluator, _ = build(min_pressure=0)
    result = S2GAOptimizer(
        evaluator,
        GaSettings(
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
