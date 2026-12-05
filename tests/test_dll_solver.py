"""Integration tests for the native EPANET 2.2 hydraulic solver.

Tests check version detection, a hand-calculated single-pipe case, pattern
neutralization, candidate updates, reusable sessions and cleanup. Tests marked
``requires_dll`` skip when a DLL is unavailable; configuration-error tests can
still run. Set ``EPANET_OPL_DLL`` or provide the development DLL at the
path below. Dependencies: pytest, the core/EPANET/optimizer modules and, for
marked cases, a compatible 64-bit Windows EPANET 2.2 DLL.
"""

import math
import os
from pathlib import Path

import pytest

import epanet_opl.epanet.dll_solver as dll_solver_module
from epanet_opl.core.catalog import CatalogEntry, PipeCatalog
from epanet_opl.core.contracts import PipeSetting
from epanet_opl.core.demand import DemandMode, resolve_demand_basis
from epanet_opl.core.design import DesignConstraints, DesignSpace
from epanet_opl.core.evaluation import CandidateEvaluator
from epanet_opl.epanet.dll_solver import Epanet22Solver, SolverConfigurationError
from epanet_opl.epanet.inp_reader import parse_inp_text, read_inp_file
from epanet_opl.epanet.inp_writer import write_candidate_inp
from epanet_opl.optimization.ga import GaSettings
from epanet_opl.optimization.s2oga import S2Optimizer
from epanet_opl.optimization.topology import NetworkTopologyAnalyzer

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "samples" / "GAsample1.inp"
DEV_DLL = ROOT / ".epanet-dev" / "release" / "64bit" / "epanet2.dll"


def _dll_path() -> Path | None:
    configured = os.environ.get("EPANET_OPL_DLL")
    if configured:
        return Path(configured)
    return DEV_DLL if DEV_DLL.is_file() else None


# Only tests that actually call the DLL need to be skipped when it is absent.
requires_dll = pytest.mark.skipif(_dll_path() is None, reason="EPANET 2.2 64-bit DLL not configured")


@pytest.fixture(scope="module")
def solver() -> Epanet22Solver:
    return Epanet22Solver(_dll_path())


SINGLE_PIPE = """\
[JUNCTIONS]
 J1  0  10 {pattern}

[RESERVOIRS]
 R1  50

[PIPES]
 P1  R1  J1  1000  200  130  0  Open

[PATTERNS]
 PAT1  0.5  2.0

[TIMES]
 Duration 0:00

[OPTIONS]
 Units LPS
 Headloss H-W
 Demand Multiplier 1.0

[END]
"""


def single_pipe(pattern: str = ""):
    result = parse_inp_text(SINGLE_PIPE.format(pattern=pattern))
    assert result.network is not None, [str(i) for i in result.report.errors]
    return result.network


def hazen_williams_headloss_m(flow_lps: float, length_m: float, diameter_mm: float, c: float) -> float:
    q = flow_lps / 1000.0
    d = diameter_mm / 1000.0
    return 10.67 * length_m * q**1.852 / (c**1.852 * d**4.871)


@requires_dll
def test_reports_epanet_2_2(solver: Epanet22Solver) -> None:
    assert 20200 <= solver.version_code < 20300


@requires_dll
def test_single_pipe_matches_hand_calculation(solver: Epanet22Solver) -> None:
    result = solver.evaluate(single_pipe(), {}, 1.0)
    assert result.converged, result.message
    expected_pressure = 50 - hazen_williams_headloss_m(10, 1000, 200, 130)
    assert result.node_pressures["J1"] == pytest.approx(expected_pressure, rel=0.005)
    area = math.pi * 0.2**2 / 4
    assert result.pipe_velocities["P1"] == pytest.approx(0.01 / area, rel=0.005)
    assert result.flow_units == "LPS"


@requires_dll
def test_candidate_diameter_and_multiplier_are_applied(solver: Epanet22Solver) -> None:
    result = solver.evaluate(single_pipe(), {"P1": PipeSetting(150, 120)}, 2.0)
    assert result.converged, result.message
    expected = 50 - hazen_williams_headloss_m(20, 1000, 150, 120)
    assert result.node_pressures["J1"] == pytest.approx(expected, rel=0.005)


@requires_dll
def test_pattern_is_neutralized_so_multiplier_applies_once(solver: Epanet22Solver) -> None:
    network = single_pipe(pattern="PAT1")
    patterned = solver.evaluate(network, {}, 1.5)
    plain = solver.evaluate(single_pipe(), {}, 1.5)
    assert patterned.converged and plain.converged
    assert patterned.node_pressures["J1"] == pytest.approx(plain.node_pressures["J1"], rel=1e-6)


@requires_dll
def test_peak_pattern_mode_uses_final_multiplier(solver: Epanet22Solver) -> None:
    network = single_pipe(pattern="PAT1")
    basis = resolve_demand_basis(network, DemandMode.PEAK_PATTERN)
    assert basis.final_multiplier == 2.0
    result = solver.evaluate(network, {}, basis.final_multiplier)
    expected = 50 - hazen_williams_headloss_m(20, 1000, 200, 130)
    assert result.node_pressures["J1"] == pytest.approx(expected, rel=0.005)


@requires_dll
def test_sample_network_solves(solver: Epanet22Solver) -> None:
    network = read_inp_file(SAMPLE).network
    assert network is not None
    result = solver.evaluate(network, {}, network.options.demand_multiplier)
    assert result.converged, result.message
    assert set(result.node_pressures) == {j.id for j in network.junctions}
    assert set(result.pipe_velocities) == {p.id for p in network.pipes}


@requires_dll
def test_solver_does_not_modify_source_file(solver: Epanet22Solver) -> None:
    network = read_inp_file(SAMPLE).network
    assert network is not None
    before = SAMPLE.read_bytes()
    solver.evaluate(network, {"P2": PipeSetting(200)}, 1.0)
    assert SAMPLE.read_bytes() == before


def _fresh_file_solution(solver, network, settings, multiplier, tmp_path):
    inp = write_candidate_inp(network, settings, multiplier, tmp_path / "reference.inp")
    dll = solver._dll
    handle = dll.create_project()
    opened = False
    hydraulics_open = False
    try:
        assert dll.open(handle, inp, tmp_path / "reference.rpt") == 0
        opened = True
        assert dll.open_hydraulics(handle) == 0
        hydraulics_open = True
        assert dll.init_hydraulics(handle) == 0
        assert dll.run_hydraulics(handle) in (0, 6)
        return (
            {node.id: dll.node_pressure(handle, node.id) for node in network.junctions},
            {pipe.id: dll.link_velocity(handle, pipe.id) for pipe in network.pipes},
        )
    finally:
        if hydraulics_open:
            dll.close_hydraulics(handle)
        if opened:
            dll.close(handle)
        dll.delete_project(handle)


@requires_dll
def test_reused_project_matches_independent_candidate_files(
    solver: Epanet22Solver, tmp_path: Path
) -> None:
    network = read_inp_file(SAMPLE).network
    assert network is not None
    candidates = [
        {"P1": PipeSetting(150, 100), "P2": PipeSetting(200, 110)},
        {"P1": PipeSetting(350, 140), "P3": PipeSetting(250, 120)},
        {"P1": PipeSetting(150), "P2": PipeSetting(200, 110)},
        {},
        {"P1": PipeSetting(150, 100), "P2": PipeSetting(200, 110)},
    ]
    expected = [_fresh_file_solution(solver, network, item, 1.3, tmp_path) for item in candidates]
    with solver.session(network, 1.3) as session:
        for item, (pressures, velocities) in zip(candidates, expected, strict=True):
            result = session.evaluate(network, item, 1.3)
            assert result.converged, result.message
            assert result.node_pressures == pytest.approx(pressures, rel=1e-5, abs=1e-4)
            assert result.pipe_velocities == pytest.approx(velocities, rel=1e-5, abs=1e-4)


@requires_dll
@pytest.mark.parametrize("formula,roughness", [("H-W", 120), ("D-W", 0.1), ("C-M", 0.012)])
def test_repeated_diameter_and_roughness_updates_match_file_solves(
    solver: Epanet22Solver, tmp_path: Path, formula: str, roughness: float
) -> None:
    text = SINGLE_PIPE.format(pattern="").replace("Headloss H-W", f"Headloss {formula}")
    text = text.replace("200  130", f"200  {roughness}")
    network = parse_inp_text(text).network
    assert network is not None
    candidates = [
        {"P1": PipeSetting(150, roughness * 1.2)},
        {"P1": PipeSetting(250, roughness * 0.8)},
        {"P1": PipeSetting(150)},
        {},
    ]
    expected = [_fresh_file_solution(solver, network, item, 1.5, tmp_path) for item in candidates]
    with solver.session(network, 1.5) as session:
        for item, (pressures, velocities) in zip(candidates, expected, strict=True):
            actual = session.evaluate(network, item, 1.5)
            assert actual.converged, actual.message
            assert actual.node_pressures == pytest.approx(pressures, rel=1e-5, abs=1e-4)
            assert actual.pipe_velocities == pytest.approx(velocities, rel=1e-5, abs=1e-4)


@requires_dll
def test_optimizer_opens_one_project_and_closes_it_after_cancellation(
    solver: Epanet22Solver, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = single_pipe(pattern="PAT1")
    catalog = PipeCatalog("USD", (
        CatalogEntry("PVC", 150, 120, 10), CatalogEntry("PVC", 200, 130, 20),
    ))
    evaluator = CandidateEvaluator(
        DesignSpace(network, catalog, ["P1"]), DesignConstraints(0), solver, 2.0
    )
    calls = {"open": 0, "init": 0, "close": 0, "delete": 0, "set": 0}
    written = []
    writer = dll_solver_module.write_candidate_inp

    def capture_file(*args):
        path = writer(*args)
        written.append(path)
        return path

    monkeypatch.setattr(dll_solver_module, "write_candidate_inp", capture_file)
    for name in calls:
        target = {"init": "init_hydraulics", "delete": "delete_project", "set": "set_link_value"}.get(
            name, name
        )
        original = getattr(solver._dll, target)

        def count(*args, _name=name, _original=original):
            calls[_name] += 1
            return _original(*args)

        monkeypatch.setattr(solver._dll, target, count)
    result = S2Optimizer(
        evaluator, GaSettings(population_size=10, max_generations=4, seed=3)
    ).run(should_stop=lambda: True)
    assert result.cancelled and result.evaluations == 2
    assert calls["open"] == calls["close"] == calls["delete"] == 1
    assert calls["init"] == result.evaluations + 1  # S2OGA's baseline topology solve
    assert calls["set"] >= 2
    assert len(written) == 1 and not written[0].exists()
    assert result.best_feasible is not None
    assert result.best_feasible.hydraulics.node_pressures["J1"] == pytest.approx(
        50 - hazen_williams_headloss_m(
            20, 1000, result.best_feasible.choices["P1"] * 50 + 150,
            result.best_feasible.choices["P1"] * 10 + 120,
        ), rel=0.005
    )


@requires_dll
def test_project_is_closed_when_optimization_callback_fails(
    solver: Epanet22Solver, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = single_pipe()
    catalog = PipeCatalog("USD", (CatalogEntry("PVC", 150, 120, 10),))
    evaluator = CandidateEvaluator(DesignSpace(network, catalog, ["P1"]), DesignConstraints(0), solver, 1.0)
    closed = []
    original = solver._dll.delete_project

    def delete(handle):
        closed.append(True)
        original(handle)

    monkeypatch.setattr(solver._dll, "delete_project", delete)
    optimizer = S2Optimizer(evaluator, GaSettings(population_size=2, max_generations=1))
    def fail(_stats):
        raise RuntimeError("progress failed")

    with pytest.raises(RuntimeError, match="progress failed"):
        optimizer.run(on_generation=fail)
    assert closed == [True]
    assert optimizer.evaluator is evaluator


@requires_dll
def test_session_recovers_after_a_partially_applied_candidate(
    solver: Epanet22Solver, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = single_pipe()
    original = solver._dll.set_link_value

    def fail_roughness(handle, index, prop, value):
        if prop == 2:
            raise RuntimeError("roughness update failed")
        original(handle, index, prop, value)

    with solver.session(network, 1.0) as session:
        with monkeypatch.context() as patch:
            patch.setattr(solver._dll, "set_link_value", fail_roughness)
            failed = session.evaluate(network, {"P1": PipeSetting(150, 120)}, 1.0)
            assert not failed.converged and "roughness update failed" in failed.message
        restored = session.evaluate(network, {}, 1.0)
        assert restored.converged
        assert restored.node_pressures["J1"] == pytest.approx(
            50 - hazen_williams_headloss_m(10, 1000, 200, 130), rel=0.005
        )
    with pytest.raises(RuntimeError, match="session is closed"):
        session.evaluate(network, {}, 1.0)


@requires_dll
def test_insufficient_head_is_reported_as_negative_pressure_not_exception(solver: Epanet22Solver) -> None:
    network = single_pipe()
    result = solver.evaluate(network, {"P1": PipeSetting(25, 100)}, 5.0)
    assert result.node_pressures["J1"] < 0 or not result.converged


def test_missing_dll_is_a_configuration_error(tmp_path: Path) -> None:
    with pytest.raises(SolverConfigurationError):
        Epanet22Solver(tmp_path / "missing.dll")


CHAIN = """\
[JUNCTIONS]
 J1 0 1
 J2 0 2
 J3 0 3
[RESERVOIRS]
 R1 50
[PIPES]
 P1 J1 R1 100 200 130 0 Open
 P2 J1 J2 100 200 130 0 Open
 P3 J2 J3 100 200 130 0 Open
[OPTIONS]
 Units LPS
 Headloss H-W
[END]
"""


@requires_dll
def test_s2oga_runs_a_2000_pipe_network(solver: Epanet22Solver) -> None:
    count = 2000
    junctions = "\n".join(f"J{i} 0 0.03" for i in range(1, count + 1))
    pipes = "\n".join(
        f"P{i} {'R1' if i == 1 else 'J' + str(i // 2)} J{i} 30 100 130 0 Open"
        for i in range(1, count + 1)
    )
    network = parse_inp_text(
        f"[JUNCTIONS]\n{junctions}\n[RESERVOIRS]\nR1 75\n[PIPES]\n{pipes}\n"
        "[OPTIONS]\nUnits LPS\nHeadloss H-W\n[END]\n"
    ).network
    assert network is not None
    catalog = PipeCatalog("USD", tuple(
        CatalogEntry("PVC", diameter, 130, diameter)
        for diameter in (50, 100, 150, 200, 300)
    ))
    space = DesignSpace(network, catalog, [pipe.id for pipe in network.pipes])
    optimizer = S2Optimizer(
        CandidateEvaluator(space, DesignConstraints(7), solver, 1),
        GaSettings(population_size=12, max_generations=5, stall_generations=0, seed=5),
    )

    result = optimizer.run()

    assert result.best_feasible is not None
    assert result.best_feasible.min_pressure >= 7
    choices = [result.best_feasible.choices[pipe_id] for pipe_id in space.resizable_pipe_ids]
    assert len(optimizer.repair_pairs) == count - 1
    assert optimizer.enforce_telescoping(choices.copy()) == choices
    assert len(optimizer._cache) <= optimizer._cache_limit


@requires_dll
def test_s2oga_reuses_one_project_for_baseline_and_candidate_solves(
    solver: Epanet22Solver, monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = parse_inp_text(CHAIN).network
    assert network is not None
    catalog = PipeCatalog("USD", (
        CatalogEntry("PVC", 100, 130, 10),
        CatalogEntry("PVC", 200, 130, 20),
        CatalogEntry("PVC", 300, 130, 30),
    ))
    evaluator = CandidateEvaluator(
        DesignSpace(network, catalog, ["P1", "P2", "P3"]),
        DesignConstraints(0), solver, 1,
    )
    calls = {"open": 0, "init": 0, "write": 0}
    for name, target in (("open", "open"), ("init", "init_hydraulics")):
        original = getattr(solver._dll, target)

        def count(*args, _name=name, _original=original):
            calls[_name] += 1
            return _original(*args)

        monkeypatch.setattr(solver._dll, target, count)
    original_writer = dll_solver_module.write_candidate_inp

    def write(*args):
        calls["write"] += 1
        return original_writer(*args)

    monkeypatch.setattr(dll_solver_module, "write_candidate_inp", write)
    optimizer = S2Optimizer(evaluator, GaSettings(
        population_size=15, max_generations=4, stall_generations=0, seed=3,
    ))
    result = optimizer.run()
    assert calls == {"open": 1, "init": result.evaluations + 1, "write": 1}
    assert optimizer.repair_pairs.tolist() == [[0, 1], [1, 2]]
    for genes in optimizer._cache:
        assert genes[0] >= genes[1] >= genes[2]
    assert result.best_feasible is not None


@requires_dll
def test_s2oga_fixed_new_diameter_across_existing_pipe_with_real_flow(
    solver: Epanet22Solver,
) -> None:
    network = parse_inp_text(CHAIN).network
    assert network is not None
    catalog = PipeCatalog("USD", tuple(
        CatalogEntry("PVC", diameter, 130, diameter)
        for diameter in (100, 200, 300)
    ))
    space = DesignSpace(
        network, catalog, ["P1"],
        fixed_pipe_settings={"P2": PipeSetting(100, 100)},
        forced_entries={"P3": catalog.entries[1]},
    )
    optimizer = S2Optimizer(
        CandidateEvaluator(space, DesignConstraints(0), solver, 1),
        GaSettings(population_size=6, max_generations=2, seed=3),
    )
    result = optimizer.run()

    assert result.best_feasible is not None
    assert result.best_feasible.choices["P1"] >= 1
    assert all(genes[0] >= 1 for genes in optimizer._cache)
    assert space.fixed_pipe_settings["P2"].diameter == 100
    assert space.fixed_pipe_settings["P3"].diameter == 200


@requires_dll
def test_baseline_uses_fixed_pipes_and_session_recovers(
    solver: Epanet22Solver,
) -> None:
    network = parse_inp_text(CHAIN).network
    assert network is not None
    fixed = {"P1": PipeSetting(150, 100)}
    with solver.session(network, 1.0) as session:
        indices = session.topology_pipe_indices(("P2", "P3"))
        pairs = NetworkTopologyAnalyzer(fixed).extract_directed_pairs(session, indices, 300)
        assert pairs.tolist() == [[0, 1]]
        assert session._dll.link_value(session._handle, session._pipes["P1"], 0) == 150
        assert session._dll.link_value(session._handle, session._pipes["P1"], 2) == 100
        assert session._dll.link_value(session._handle, session._pipes["P2"], 0) == 300
        result = session.evaluate(network, {}, 1.0)
        assert result.converged
        for pipe_id in ("P1", "P2", "P3"):
            assert session._dll.link_value(session._handle, session._pipes[pipe_id], 0) == 200


@requires_dll
def test_s2oga_reports_baseline_solve_failure_and_closes_project(
    solver: Epanet22Solver, monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = single_pipe()
    catalog = PipeCatalog("USD", (CatalogEntry("PVC", 200, 130, 10),))
    evaluator = CandidateEvaluator(
        DesignSpace(network, catalog, ["P1"]), DesignConstraints(0), solver, 1
    )
    deleted = []
    original_delete = solver._dll.delete_project

    def delete(handle):
        deleted.append(True)
        original_delete(handle)

    monkeypatch.setattr(solver._dll, "delete_project", delete)
    monkeypatch.setattr(solver._dll, "run_hydraulics", lambda _handle: 110)
    optimizer = S2Optimizer(evaluator, GaSettings(population_size=2, max_generations=1))
    with pytest.raises(RuntimeError, match="Telescoping baseline hydraulic solve failed"):
        optimizer.run()
    assert deleted == [True]
    assert optimizer.evaluator is evaluator
    assert not optimizer._cache
