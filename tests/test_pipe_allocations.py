"""Test resolving default and explicit pipe-set allocation rows.

The cases check precedence, overlap, missing IDs or sets, default-row
requirements, Existing flags and reconstruction from a mapping.
Dependencies: pytest and the core allocation/pipe-selection logic.
"""

import pytest

from epanet_opl.core.pipe_allocations import (
    PipeSetAllocationRow,
    allocation_rows_from_mapping,
    resolve_pipe_set_allocations,
)

PIPES = ("P1", "P2", "P3", "P4", "P5")
SETS = ("PVC", "DI")


def test_default_and_explicit_allocations_resolve_for_all_pipes() -> None:
    rows = (
        PipeSetAllocationRow("", "PVC", True),
        PipeSetAllocationRow("P2-P3, P5", "DI"),
    )

    # Pipes not named by an explicit row retain the default set.
    assert resolve_pipe_set_allocations(PIPES, rows, SETS) == {
        "P1": "PVC",
        "P2": "DI",
        "P3": "DI",
        "P4": "PVC",
        "P5": "DI",
    }


def test_overlapping_rows_are_reported() -> None:
    rows = (
        PipeSetAllocationRow("", "PVC", True),
        PipeSetAllocationRow("P1-P3", "DI"),
        PipeSetAllocationRow("P3, P4", "PVC"),
    )

    with pytest.raises(ValueError, match="P3 is assigned more than once"):
        resolve_pipe_set_allocations(PIPES, rows, SETS)


def test_invalid_pipe_ids_and_sets_are_reported() -> None:
    rows = (
        PipeSetAllocationRow("", "missing", True),
        PipeSetAllocationRow("P99", "DI"),
    )

    with pytest.raises(ValueError) as error:
        resolve_pipe_set_allocations(PIPES, rows, SETS)

    assert "unavailable" in str(error.value)
    assert "P99: no such pipe" in str(error.value)


def test_allocation_requires_one_default_and_nonempty_explicit_rows() -> None:
    with pytest.raises(ValueError, match="exactly one"):
        resolve_pipe_set_allocations(PIPES, (), SETS)
    with pytest.raises(ValueError, match="enter pipe IDs"):
        resolve_pipe_set_allocations(
            PIPES,
            (PipeSetAllocationRow("", "PVC", True), PipeSetAllocationRow("", "DI")),
            SETS,
        )


def test_existing_flag_must_match_selected_existing_set() -> None:
    rows = (
        PipeSetAllocationRow("", "design:PVC", True),
        PipeSetAllocationRow("P1", "design:DI", False, True),
    )
    with pytest.raises(ValueError, match="Existing checkbox must match"):
        resolve_pipe_set_allocations(PIPES, rows, ("design:PVC", "design:DI"))


def test_mapping_can_be_turned_back_into_default_and_explicit_rows() -> None:
    rows = allocation_rows_from_mapping(
        {"P1": "PVC", "P2": "DI", "P3": "PVC", "P4": "DI"}, "PVC"
    )

    assert rows == (
        PipeSetAllocationRow("", "PVC", True),
        PipeSetAllocationRow("P2, P4", "DI"),
    )
