"""Split INP text into named sections while preserving original line numbers.

``split_sections`` stops at [END], keeps repeated sections separate and returns
lines before the first header for validation. ``data_tokens`` strips EPANET's
semicolon comment before splitting a data line. The higher-level reader
interprets these records; this module only depends on standard dataclasses.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class RawLine:
    number: int
    text: str


@dataclass
class RawSection:
    name: str
    header_line: int
    lines: list[RawLine] = field(default_factory=list)


def data_tokens(text: str) -> list[str]:
    """Whitespace-separated tokens of a line with any ';' comment removed."""
    return text.split(";", 1)[0].split()


def split_sections(text: str) -> tuple[list[RawSection], list[RawLine]]:
    """Return sections in file order and any lines that appear before the first section.

    Parsing stops at [END]. Repeated section headers produce separate entries.
    """
    sections: list[RawSection] = []
    stray: list[RawLine] = []
    current: RawSection | None = None

    for number, text_line in enumerate(text.splitlines(), start=1):
        stripped = text_line.strip()
        if stripped.startswith("[") and "]" in stripped:
            name = stripped[1 : stripped.index("]")].strip().upper()
            # Text following [END] is not part of the EPANET model.
            if name == "END":
                break
            current = RawSection(name, number)
            sections.append(current)
        elif current is None:
            stray.append(RawLine(number, text_line))
        else:
            current.lines.append(RawLine(number, text_line))

    return sections, stray
