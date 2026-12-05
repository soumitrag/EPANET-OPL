"""Test parsing of pipe IDs and numeric ranges against known pipe IDs.

Cases cover separators, case, gaps, ambiguous hyphenated IDs and invalid
ranges. The same parser supports allocation input. Dependencies: the core
pipe-selection module; no GUI, DLL or filesystem access is needed.
"""

from epanet_opl.core.pipe_selection import parse_pipe_list

PIPES = [f"P{n}" for n in range(1, 36)]


def ids(text: str, known: list[str] = PIPES) -> set[str]:
    return set(parse_pipe_list(text, known).pipe_ids)


def test_empty_text_selects_nothing() -> None:
    result = parse_pipe_list("  ", PIPES)
    assert not result.pipe_ids and not result.errors


def test_single_ids_and_ranges() -> None:
    assert ids("P7-P12, P18, P35") == {"P7", "P8", "P9", "P10", "P11", "P12", "P18", "P35"}
    assert ids("P7-12") == ids("P7-P12")
    assert ids("p3 ; p5 P6") == {"P3", "P5", "P6"}
    assert ids("P1 - P3") == {"P1", "P2", "P3"}


def test_range_tolerates_gaps() -> None:
    known = ["P1", "P2", "P5", "P6"]
    assert ids("P1-P6", known) == set(known)


def test_hyphenated_ids_match_whole_token_first() -> None:
    # A whole existing ID must be matched before the parser tries range syntax.
    known = ["A-1", "A-2", "A-3"]
    assert ids("A-2", known) == {"A-2"}


def test_errors() -> None:
    assert parse_pipe_list("P99", PIPES).errors
    assert parse_pipe_list("P12-P7", PIPES).errors
    assert parse_pipe_list("P1-Q5", PIPES).errors
    assert parse_pipe_list("P100-P200", PIPES).errors
