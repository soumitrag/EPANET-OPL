"""Validate allocation rows and resolve each network pipe to a pipe-set token.

Explicit rows use the pipe-list parser; one default row supplies the set for
all remaining pipes. The resolver reports missing or unavailable sets, invalid
IDs, overlapping explicit assignments and mismatched Existing flags together.
The reverse helper groups an assignment mapping into displayable rows.
Dependencies: standard-library collections/dataclasses and ``core.pipe_selection``.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass

from epanet_opl.core.pipe_selection import parse_pipe_list


@dataclass(frozen=True)
class PipeSetAllocationRow:
    pipe_ids: str
    pipe_set: str
    is_default: bool = False
    is_existing: bool = False


def resolve_pipe_set_allocations(
    known_pipe_ids: Collection[str],
    rows: Collection[PipeSetAllocationRow],
    available_pipe_sets: Collection[str],
) -> dict[str, str]:
    """Resolve all pipes to one set; raises ValueError with every allocation problem."""
    known = tuple(known_pipe_ids)
    available = set(available_pipe_sets)
    errors: list[str] = []
    defaults = [row for row in rows if row.is_default]
    if len(defaults) != 1:
        errors.append("exactly one allocation row must be marked as the default")

    assigned: dict[str, str] = {}
    for number, row in enumerate(rows, start=1):
        set_name = row.pipe_set.strip()
        if not set_name:
            errors.append(f"allocation row {number}: select a pipe set")
        elif set_name not in available:
            errors.append(f"allocation row {number}: pipe set {set_name!r} is unavailable")
        if row.is_existing != set_name.startswith("existing:"):
            errors.append(
                f"allocation row {number}: the Existing checkbox must match the selected pipe set"
            )

        text = row.pipe_ids.strip()
        if row.is_default:
            if text:
                errors.append(f"allocation row {number}: the default row must not list pipe IDs")
            continue
        if not text:
            errors.append(f"allocation row {number}: enter pipe IDs or remove the empty row")
            continue

        # Report malformed IDs and overlaps before attempting the default fill.
        selection = parse_pipe_list(text, known)
        errors.extend(f"allocation row {number}: {error}" for error in selection.errors)
        for pipe_id in selection.pipe_ids:
            previous = assigned.get(pipe_id)
            if previous is not None:
                errors.append(
                    f"pipe {pipe_id} is assigned more than once "
                    f"({previous!r} and {set_name!r})"
                )
            else:
                assigned[pipe_id] = set_name

    # Explicit assignments win; the default fills only pipes not already listed.
    if len(defaults) == 1:
        default = defaults[0]
        default_name = default.pipe_set.strip()
        if default_name and default_name in available:
            for pipe_id in known:
                assigned.setdefault(pipe_id, default_name)

    if errors:
        raise ValueError("; ".join(errors))
    return assigned


def allocation_rows_from_mapping(
    assignments: Mapping[str, str], default_pipe_set: str
) -> tuple[PipeSetAllocationRow, ...]:
    """Build allocation rows with one default and grouped explicit assignments."""
    by_set: dict[str, list[str]] = {}
    for pipe_id, pipe_set in assignments.items():
        if pipe_set != default_pipe_set:
            by_set.setdefault(pipe_set, []).append(pipe_id)
    return (
        PipeSetAllocationRow("", default_pipe_set, True, default_pipe_set.startswith("existing:")),
        *(
            PipeSetAllocationRow(", ".join(ids), pipe_set, False, pipe_set.startswith("existing:"))
            for pipe_set, ids in by_set.items()
        ),
    )
