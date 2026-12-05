"""Test EPANET INP parsing and the supported-network compatibility contract.

The shared ``make_inp`` helper builds small editable input texts. Tests cover
sections, options, topology, status, demand patterns, invalid values and source
file protection, including a real sample input. Dependencies: pytest,
standard-library paths, the core network model and the INP reader.
"""

from pathlib import Path

import pytest

from epanet_opl.core.network import PipeStatus
from epanet_opl.epanet.inp_reader import parse_inp_text, read_inp_file

SAMPLE = Path(__file__).resolve().parents[1] / "samples" / "GAsample1.inp"

DEFAULT_SECTIONS = {
    "JUNCTIONS": "J1 0 10\nJ2 0 5",
    "RESERVOIRS": "R1 50",
    "PIPES": "P1 R1 J1 100 200 130 0 Open\nP2 J1 J2 100 150 130 0 Open",
    "OPTIONS": "Units LPS\nHeadloss H-W\nDemand Multiplier 1.5",
}


def make_inp(**overrides: str | None) -> str:
    # A None override removes a section, allowing missing-input cases to be tested.
    sections = {**DEFAULT_SECTIONS, **overrides}
    return "\n".join(
        f"[{name}]\n{body}\n" for name, body in sections.items() if body is not None
    ) + "[END]\n"


def codes(result, severity: str) -> set[str]:
    issues = result.report.errors if severity == "error" else result.report.warnings
    return {issue.code for issue in issues}


def test_minimal_model_is_compatible() -> None:
    result = parse_inp_text(make_inp())
    assert result.report.is_compatible
    assert result.network is not None
    assert result.network.options.flow_units == "LPS"
    assert result.network.options.demand_multiplier == 1.5
    assert [p.id for p in result.network.pipes] == ["P1", "P2"]


def test_sample_model_reads_with_warnings_only() -> None:
    result = read_inp_file(SAMPLE)
    assert result.report.is_compatible, [str(i) for i in result.report.errors]
    network = result.network
    assert network is not None
    assert len(network.junctions) == 30
    assert len(network.pipes) == 35
    assert network.reservoir.id == "R1"
    assert network.options.headloss_formula == "H-W"
    assert "SECTION_NOT_EVALUATED" in codes(result, "warning")
    assert "COORDINATES" in network.raw_sections


def test_source_file_is_not_modified() -> None:
    before = SAMPLE.read_bytes()
    read_inp_file(SAMPLE)
    assert SAMPLE.read_bytes() == before


@pytest.mark.parametrize("section", ["TANKS", "PUMPS", "VALVES", "CONTROLS", "EMITTERS", "CURVES"])
def test_populated_unsupported_section_is_rejected(section: str) -> None:
    result = parse_inp_text(make_inp(**{section: "X1 something"}))
    assert result.network is None
    assert "SECTION_UNSUPPORTED" in codes(result, "error")


def test_empty_unsupported_section_is_allowed() -> None:
    result = parse_inp_text(make_inp(TANKS=";ID Elevation", PUMPS=""))
    assert result.report.is_compatible


def test_unknown_section_and_option_are_errors() -> None:
    result = parse_inp_text(make_inp(WIDGETS="a b", OPTIONS="Units LPS\nHeadloss H-W\nFrobnicate 3"))
    assert {"SECTION_UNKNOWN", "OPTION_UNKNOWN"} <= codes(result, "error")


@pytest.mark.parametrize("reservoirs", [None, "R1 50\nR2 40"])
def test_exactly_one_reservoir_required(reservoirs: str | None) -> None:
    result = parse_inp_text(make_inp(RESERVOIRS=reservoirs or ""))
    assert "SOURCE_COUNT" in codes(result, "error")


def test_reservoir_pattern_is_rejected() -> None:
    result = parse_inp_text(make_inp(RESERVOIRS="R1 50 HEADPAT"))
    assert "RESERVOIR_PATTERN_UNSUPPORTED" in codes(result, "error")


def test_pressure_dependent_demand_is_rejected() -> None:
    result = parse_inp_text(make_inp(OPTIONS="Units LPS\nHeadloss H-W\nDemand Model PDA"))
    assert "OPTION_PDA_UNSUPPORTED" in codes(result, "error")


def test_units_and_headloss_must_be_explicit() -> None:
    result = parse_inp_text(make_inp(OPTIONS="Demand Multiplier 1"))
    assert {"OPTION_UNITS_MISSING", "OPTION_HEADLOSS_MISSING"} <= codes(result, "error")


def test_check_valve_pipe_status_is_rejected() -> None:
    result = parse_inp_text(make_inp(PIPES="P1 R1 J1 100 200 130 0 Open\nP2 J1 J2 100 150 130 0 CV"))
    assert "PIPE_STATUS_UNSUPPORTED" in codes(result, "error")


def test_status_section_closes_pipe_and_rejects_other_settings() -> None:
    closed = parse_inp_text(
        make_inp(
            JUNCTIONS="J1 0 10\nJ2 0 5\nJ3 0 5",
            PIPES="P1 R1 J1 100 200 130\nP2 J1 J2 100 150 130\nP3 J2 J3 100 150 130\nP4 J1 J3 100 150 130",
            STATUS="P4 Closed",
        )
    )
    assert closed.network is not None
    assert {p.id: p.status for p in closed.network.pipes}["P4"] is PipeStatus.CLOSED

    rejected = parse_inp_text(make_inp(STATUS="P1 0.5"))
    assert "STATUS_UNSUPPORTED" in codes(rejected, "error")


def test_closed_pipe_does_not_provide_connectivity() -> None:
    result = parse_inp_text(make_inp(STATUS="P2 Closed"))
    assert "NETWORK_DISCONNECTED" in codes(result, "error")


def test_unknown_node_and_duplicate_ids_are_errors() -> None:
    result = parse_inp_text(
        make_inp(
            JUNCTIONS="J1 0 10\nJ1 0 5",
            PIPES="P1 R1 J1 100 200 130\nP1 J1 JX 100 150 130",
        )
    )
    assert {"ID_DUPLICATE", "PIPE_NODE_UNKNOWN"} <= codes(result, "error")


def test_invalid_numbers_and_pipe_values_are_errors() -> None:
    bad_number = parse_inp_text(make_inp(JUNCTIONS="J1 zero 10\nJ2 0 5"))
    assert "VALUE_INVALID" in codes(bad_number, "error")

    bad_pipe = parse_inp_text(make_inp(PIPES="P1 R1 J1 100 0 130\nP2 J1 J2 100 150 130"))
    assert "PIPE_VALUE_INVALID" in codes(bad_pipe, "error")


def test_undefined_pattern_reference_is_error() -> None:
    result = parse_inp_text(make_inp(JUNCTIONS="J1 0 10 MISSING\nJ2 0 5"))
    assert "PATTERN_UNDEFINED" in codes(result, "error")


def test_demands_section_replaces_junction_demand() -> None:
    result = parse_inp_text(make_inp(DEMANDS="J1 20"))
    assert result.network is not None
    demands = {(d.junction_id, d.demand) for d in result.network.effective_demands()}
    assert demands == {("J1", 20.0), ("J2", 5.0)}


def test_default_pattern_that_scales_unpatterned_demand_is_rejected() -> None:
    result = parse_inp_text(
        make_inp(
            PATTERNS="1 0.5 1.5",
            OPTIONS="Units LPS\nHeadloss H-W\nPattern 1",
        )
    )
    assert "DEFAULT_PATTERN_ALTERS_DEMAND" in codes(result, "error")


def test_default_pattern_of_ones_is_accepted() -> None:
    result = parse_inp_text(make_inp(PATTERNS="1 1 1 1"))
    assert result.report.is_compatible


def test_multi_line_patterns_are_joined_and_duplicate_sections_merge() -> None:
    text = make_inp(PATTERNS="A 1 2\nA 3").replace("[END]\n", "[PATTERNS]\nB 4\n[END]\n")
    result = parse_inp_text(text)
    assert result.network is not None
    patterns = {p.id: p.multipliers for p in result.network.patterns}
    assert patterns == {"A": (1.0, 2.0, 3.0), "B": (4.0,)}


def test_content_before_first_section_is_error() -> None:
    result = parse_inp_text("stray text\n" + make_inp())
    assert "CONTENT_OUTSIDE_SECTION" in codes(result, "error")
