"""Verify demand-basis calculations using small parsed EPANET networks.

Tests cover steady-state multipliers, peak patterns, unused governing patterns,
unpatterned demands and replacement by [DEMANDS] entries. ``build`` constructs
a compatible network for each case. Dependencies: pytest, core demand/network
types and the INP reader; no native hydraulic solver is required.
"""

import pytest

from epanet_opl.core.demand import DemandMode, resolve_demand_basis
from epanet_opl.core.network import Network
from epanet_opl.epanet.inp_reader import parse_inp_text


def build(junctions: str, patterns: str = "", multiplier: str = "2.0", **extra: str) -> Network:
    sections = {
        "JUNCTIONS": junctions,
        "RESERVOIRS": "R1 50",
        "PIPES": "P1 R1 J1 100 200 130\nP2 J1 J2 100 150 130",
        "PATTERNS": patterns,
        "OPTIONS": f"Units LPS\nHeadloss H-W\nDemand Multiplier {multiplier}",
        **extra,
    }
    # Build actual INP text so tests exercise the reader's demand interpretation too.
    text = "".join(f"[{name}]\n{body}\n" for name, body in sections.items()) + "[END]\n"
    result = parse_inp_text(text)
    assert result.network is not None, [str(i) for i in result.report.errors]
    return result.network


def test_steady_state_uses_source_multiplier_only() -> None:
    network = build("J1 0 10 A\nJ2 0 5", patterns="A 0.5 3")
    basis = resolve_demand_basis(network, DemandMode.STEADY_STATE)
    assert basis.final_multiplier == 2.0
    assert basis.max_pattern_factor is None
    assert not basis.requires_confirmation


def test_peak_pattern_multiplies_maximum_pattern_value_by_source_multiplier() -> None:
    network = build("J1 0 10 A\nJ2 0 5 B", patterns="A 0.5 1.2\nB 0.8 1.6")
    basis = resolve_demand_basis(network, DemandMode.PEAK_PATTERN)
    assert basis.max_pattern_factor == 1.6
    assert basis.governing_pattern_id == "B"
    assert basis.final_multiplier == pytest.approx(3.2)
    assert basis.governing_pattern_is_used is True
    assert not basis.requires_confirmation


def test_unused_governing_pattern_requires_confirmation() -> None:
    network = build("J1 0 10 A\nJ2 0 5", patterns="A 1 2\nUNUSED 4")
    basis = resolve_demand_basis(network, DemandMode.PEAK_PATTERN)
    assert basis.governing_pattern_id == "UNUSED"
    assert basis.governing_pattern_is_used is False
    assert basis.requires_confirmation


def test_no_patterns_gives_factor_of_one() -> None:
    network = build("J1 0 10\nJ2 0 5")
    basis = resolve_demand_basis(network, DemandMode.PEAK_PATTERN)
    assert basis.max_pattern_factor == 1.0
    assert basis.governing_pattern_id is None
    assert basis.final_multiplier == 2.0
    assert basis.has_unpatterned_demands


def test_unpatterned_demand_sets_factor_to_one_when_patterns_peak_below_one() -> None:
    network = build("J1 0 10 A\nJ2 0 5", patterns="A 0.4 0.8")
    basis = resolve_demand_basis(network, DemandMode.PEAK_PATTERN)
    assert basis.max_pattern_factor == 1.0
    assert basis.final_multiplier == 2.0
    assert basis.governing_pattern_id is None
    assert basis.unpatterned_factor_governs
    assert not basis.requires_confirmation


def test_all_demands_patterned_with_low_peak_uses_pattern_maximum() -> None:
    network = build("J1 0 10 A\nJ2 0 5 A", patterns="A 0.4 0.8")
    basis = resolve_demand_basis(network, DemandMode.PEAK_PATTERN)
    assert basis.max_pattern_factor == 0.8
    assert not basis.unpatterned_factor_governs


def test_pattern_replaced_by_demands_section_is_not_used() -> None:
    network = build("J1 0 10 A\nJ2 0 5", patterns="A 9", DEMANDS="J1 10")
    basis = resolve_demand_basis(network, DemandMode.PEAK_PATTERN)
    assert basis.governing_pattern_id == "A"
    assert basis.governing_pattern_is_used is False
    assert basis.requires_confirmation
