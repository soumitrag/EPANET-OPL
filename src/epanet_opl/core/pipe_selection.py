"""Parse user-entered pipe IDs and numeric ranges against a known network.

``parse_pipe_list`` accepts comma, semicolon or whitespace separators,
case-insensitive IDs and ranges such as ``P7-P12`` or ``P7-12``. It returns
the resolved IDs and all parsing errors rather than discarding bad tokens.
An exact hyphenated ID takes precedence over interpreting it as a range.
Dependencies: standard-library regex, collections and dataclasses.
"""

import re
from collections.abc import Collection
from dataclasses import dataclass

_SEPARATORS = re.compile(r"[,;\s]+")
_SPACED_HYPHEN = re.compile(r"\s*-\s*")
_RANGE = re.compile(r"^(?P<p1>.*?)(?P<n1>\d+)-(?P<p2>.*?)(?P<n2>\d+)$")


@dataclass(frozen=True)
class PipeSelection:
    """``pipe_ids`` is every pipe the text names; ``errors`` explains each entry that could not be used."""

    pipe_ids: frozenset[str]
    errors: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return not self.errors


def _resolve_single(token: str, exact: set[str], folded: dict[str, list[str]]) -> str | None:
    if token in exact:
        return token
    matches = folded.get(token.casefold(), [])
    return matches[0] if len(matches) == 1 else None


def parse_pipe_list(text: str, known_pipe_ids: Collection[str]) -> PipeSelection:
    """Entries are separated by commas, semicolons or spaces. An entry is a pipe ID or a range
    ``P7-P12`` (the second prefix may be omitted: ``P7-12``). A range covers every existing pipe
    with the same prefix and a number between the two ends; gaps in the numbering are fine.
    An ID that itself contains a hyphen is matched as a whole ID before being read as a range.
    """
    exact = set(known_pipe_ids)
    folded: dict[str, list[str]] = {}
    for pid in exact:
        folded.setdefault(pid.casefold(), []).append(pid)

    selected: set[str] = set()
    errors: list[str] = []
    for token in _SEPARATORS.split(_SPACED_HYPHEN.sub("-", text).strip()):
        if not token:
            continue
        # A real pipe ID can contain a hyphen, so try a whole-ID match first.
        whole = _resolve_single(token, exact, folded)
        if whole is not None:
            selected.add(whole)
            continue
        match = _RANGE.match(token)
        if match is None:
            errors.append(f"{token}: no such pipe")
            continue
        prefix, start, end = match["p1"], int(match["n1"]), int(match["n2"])
        if match["p2"] and match["p2"].casefold() != prefix.casefold():
            errors.append(f"{token}: both ends of a range need the same prefix")
            continue
        if start > end:
            errors.append(f"{token}: the range must go from the lower to the higher number")
            continue
        pattern = re.compile(rf"^{re.escape(prefix)}(\d+)$", re.IGNORECASE)
        # Match existing IDs within the numeric interval; numbering gaps are valid.
        found = {
            pid for pid in exact if (m := pattern.match(pid)) is not None and start <= int(m[1]) <= end
        }
        if not found:
            errors.append(f"{token}: no pipes in this range")
            continue
        selected |= found
    return PipeSelection(frozenset(selected), tuple(errors))
