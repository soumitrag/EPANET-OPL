"""Read and validate an EPANET INP file for the supported network subset.

The reader separates sections, parses options and network elements, applies
status and demand rules, and checks references and connectivity. It returns an
``InpReadResult`` with a compatibility report; the network is absent when
errors make the model unusable. Raw source text is retained for safe output.

The source is never written, and unsupported content is reported rather than
silently dropped. Dependencies: standard-library math, collections, dataclasses
and paths; core network/compatibility types and ``epanet.inp_sections``.
"""

import math
from collections import deque
from dataclasses import dataclass, replace
from pathlib import Path

from epanet_opl.core.compatibility import CompatibilityReport
from epanet_opl.core.network import (
    DemandEntry,
    DemandPattern,
    HydraulicOptions,
    Junction,
    Network,
    Pipe,
    PipeStatus,
    Reservoir,
)
from epanet_opl.epanet.inp_sections import RawLine, data_tokens, split_sections

HYDRAULIC_SECTIONS = frozenset(
    {"JUNCTIONS", "RESERVOIRS", "PIPES", "DEMANDS", "PATTERNS", "OPTIONS", "TIMES", "STATUS"}
)
# Retained verbatim; not used for hydraulic evaluation.
METADATA_SECTIONS = frozenset(
    {"TITLE", "TAGS", "COORDINATES", "VERTICES", "LABELS", "BACKDROP", "MAP", "REPORT"}
)
# Retained verbatim; populated content draws a warning because it is not evaluated.
NOT_EVALUATED_SECTIONS = frozenset({"QUALITY", "SOURCES", "REACTIONS", "MIXING", "ENERGY"})
# Populated content is a compatibility error in Phase 1.
UNSUPPORTED_SECTIONS = frozenset(
    {"TANKS", "PUMPS", "VALVES", "CONTROLS", "RULES", "EMITTERS", "CURVES"}
)
KNOWN_SECTIONS = (
    HYDRAULIC_SECTIONS | METADATA_SECTIONS | NOT_EVALUATED_SECTIONS | UNSUPPORTED_SECTIONS
)

FLOW_UNITS = frozenset({"CFS", "GPM", "MGD", "IMGD", "AFD", "LPS", "LPM", "MLD", "CMH", "CMD"})
HEADLOSS_FORMULAS = frozenset({"H-W", "D-W", "C-M"})

_HYDRAULIC_OPTION_KEYS = (
    ("DEMAND", "MULTIPLIER"),
    ("DEMAND", "MODEL"),
    ("SPECIFIC", "GRAVITY"),
    ("UNITS",),
    ("HEADLOSS",),
    ("VISCOSITY",),
    ("TRIALS",),
    ("ACCURACY",),
    ("CHECKFREQ",),
    ("MAXCHECK",),
    ("DAMPLIMIT",),
    ("UNBALANCED",),
    ("PATTERN",),
)
_NOT_EVALUATED_OPTION_KEYS = (
    ("EMITTER", "EXPONENT"),
    ("QUALITY",),
    ("DIFFUSIVITY",),
    ("TOLERANCE",),
)
# Parameters that only matter for pressure-dependent demand.
_PDA_PARAMETER_KEYS = (
    ("MINIMUM", "PRESSURE"),
    ("REQUIRED", "PRESSURE"),
    ("PRESSURE", "EXPONENT"),
)
_NUMERIC_OPTIONS = frozenset(
    {
        "DEMAND MULTIPLIER",
        "SPECIFIC GRAVITY",
        "VISCOSITY",
        "TRIALS",
        "ACCURACY",
        "CHECKFREQ",
        "MAXCHECK",
        "DAMPLIMIT",
    }
)


@dataclass(frozen=True)
class InpReadResult:
    """``network`` is None whenever the report contains errors."""

    network: Network | None
    report: CompatibilityReport


def read_inp_file(path: str | Path) -> InpReadResult:
    """Read an INP file. Raises OSError if the file cannot be read."""
    source = Path(path)
    data = source.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    return parse_inp_text(text, source)


def parse_inp_text(text: str, source_path: Path | None = None) -> InpReadResult:
    report = CompatibilityReport()
    sections, stray = split_sections(text)

    for raw in stray:
        if data_tokens(raw.text):
            report.add_error("CONTENT_OUTSIDE_SECTION", "Data appears before any section header.", None, raw.number)

    # EPANET permits repeated sections; combine their data while retaining line numbers.
    merged: dict[str, list[RawLine]] = {}
    for section in sections:
        if section.name not in KNOWN_SECTIONS:
            report.add_error(
                "SECTION_UNKNOWN",
                f"Section [{section.name}] is not recognized.",
                section.name,
                section.header_line,
            )
        merged.setdefault(section.name, []).extend(section.lines)

    # Empty unsupported sections are harmless; populated ones must be reported.
    for name, lines in merged.items():
        if not any(data_tokens(line.text) for line in lines):
            continue
        if name in UNSUPPORTED_SECTIONS:
            report.add_error(
                "SECTION_UNSUPPORTED",
                f"Section [{name}] has content, which Phase 1 does not support.",
                name,
            )
        elif name in NOT_EVALUATED_SECTIONS:
            report.add_warning(
                "SECTION_NOT_EVALUATED",
                f"Section [{name}] is retained but not evaluated by the optimizer.",
                name,
            )

    options = _parse_options(merged.get("OPTIONS", []), report)
    junctions = _parse_junctions(merged.get("JUNCTIONS", []), report)
    reservoirs = _parse_reservoirs(merged.get("RESERVOIRS", []), report)
    pipes = _parse_pipes(merged.get("PIPES", []), report)
    demand_entries = _parse_demands(merged.get("DEMANDS", []), report)
    patterns = _parse_patterns(merged.get("PATTERNS", []), report)
    pipes = _apply_status(pipes, merged.get("STATUS", []), report)

    _validate_structure(junctions, reservoirs, pipes, demand_entries, patterns, report)

    # Do not construct a usable network when required input failed validation.
    if not report.is_compatible or options is None:
        return InpReadResult(None, report)

    network = Network(
        junctions=tuple(junctions),
        reservoir=reservoirs[0],
        pipes=tuple(pipes),
        demand_entries=tuple(demand_entries),
        patterns=tuple(patterns),
        options=options,
        raw_sections={name: tuple(line.text for line in lines) for name, lines in merged.items()},
        source_path=source_path,
        source_text=text,
    )
    # These checks need the fully assembled network and may still reject it.
    _check_default_pattern(network, report)
    _check_connectivity(network, report)
    return InpReadResult(network if report.is_compatible else None, report)


def _number(
    token: str, report: CompatibilityReport, section: str, line: int | None, label: str
) -> float | None:
    try:
        value = float(token)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        report.add_error("VALUE_INVALID", f"{label} {token!r} is not a valid number.", section, line)
        return None
    return value


def _match_option(tokens: list[str]) -> tuple[str, str, list[str]] | None:
    upper = tuple(token.upper() for token in tokens)
    groups = (
        ("hydraulic", _HYDRAULIC_OPTION_KEYS),
        ("not_evaluated", _NOT_EVALUATED_OPTION_KEYS),
        ("pda", _PDA_PARAMETER_KEYS),
    )
    for category, keys in groups:
        for key in keys:
            if upper[: len(key)] == key:
                return category, " ".join(key), tokens[len(key) :]
    return None


def _parse_options(lines: list[RawLine], report: CompatibilityReport) -> HydraulicOptions | None:
    section = "OPTIONS"
    values: dict[str, str] = {}
    pda_parameters: list[str] = []

    for raw in lines:
        tokens = data_tokens(raw.text)
        if not tokens:
            continue
        match = _match_option(tokens)
        if match is None:
            report.add_error("OPTION_UNKNOWN", f"Option {tokens[0]!r} is not supported.", section, raw.number)
            continue
        category, key, value_tokens = match
        if category == "not_evaluated":
            report.add_warning("OPTION_NOT_EVALUATED", f"Option {key} is retained but not evaluated.", section, raw.number)
            continue
        if category == "pda":
            pda_parameters.append(key)
            continue
        if not value_tokens:
            report.add_error("OPTION_MISSING_VALUE", f"Option {key} has no value.", section, raw.number)
            continue
        if key in values:
            report.add_warning("OPTION_DUPLICATE", f"Option {key} is repeated; the last value is used.", section, raw.number)
        values[key] = " ".join(value_tokens)

    first_line = lines[0].number if lines else None
    units = values.get("UNITS")
    if units is None:
        report.add_error("OPTION_UNITS_MISSING", "Flow UNITS must be stated explicitly.", section, first_line)
    elif units.upper() not in FLOW_UNITS:
        report.add_error("OPTION_INVALID_VALUE", f"Flow units {units!r} are not recognized.", section)

    headloss = values.get("HEADLOSS")
    if headloss is None:
        report.add_error("OPTION_HEADLOSS_MISSING", "HEADLOSS formula must be stated explicitly.", section, first_line)
    elif headloss.upper() not in HEADLOSS_FORMULAS:
        report.add_error("OPTION_INVALID_VALUE", f"Headloss formula {headloss!r} is not supported.", section)

    for key in sorted(_NUMERIC_OPTIONS & values.keys()):
        _number(values[key], report, section, None, f"Option {key}")

    demand_model = values.get("DEMAND MODEL", "DDA").upper()
    if demand_model == "PDA":
        report.add_error("OPTION_PDA_UNSUPPORTED", "Pressure-dependent demand analysis is not supported.", section)
    elif demand_model != "DDA":
        report.add_error("OPTION_INVALID_VALUE", f"Demand model {demand_model!r} is not recognized.", section)
    elif pda_parameters:
        report.add_warning(
            "OPTION_NOT_EVALUATED",
            f"Pressure-dependent demand parameters ({', '.join(pda_parameters)}) are unused under DDA.",
            section,
        )

    if units is None or headloss is None:
        return None
    try:
        multiplier = float(values.get("DEMAND MULTIPLIER", "1.0"))
    except ValueError:
        return None
    return HydraulicOptions(
        flow_units=units.upper(),
        headloss_formula=headloss.upper(),
        demand_multiplier=multiplier,
        default_pattern_id=values.get("PATTERN"),
        demand_model=demand_model,
    )


def _parse_junctions(lines: list[RawLine], report: CompatibilityReport) -> list[Junction]:
    section = "JUNCTIONS"
    junctions: list[Junction] = []
    for raw in lines:
        tokens = data_tokens(raw.text)
        if not tokens:
            continue
        if len(tokens) < 2:
            report.add_error("RECORD_INCOMPLETE", "Junction needs an ID and elevation.", section, raw.number)
            continue
        elevation = _number(tokens[1], report, section, raw.number, "Elevation")
        demand = _number(tokens[2], report, section, raw.number, "Demand") if len(tokens) > 2 else 0.0
        if elevation is None or demand is None:
            continue
        pattern = tokens[3] if len(tokens) > 3 else None
        junctions.append(Junction(tokens[0], elevation, demand, pattern))
    return junctions


def _parse_reservoirs(lines: list[RawLine], report: CompatibilityReport) -> list[Reservoir]:
    section = "RESERVOIRS"
    reservoirs: list[Reservoir] = []
    for raw in lines:
        tokens = data_tokens(raw.text)
        if not tokens:
            continue
        if len(tokens) < 2:
            report.add_error("RECORD_INCOMPLETE", "Reservoir needs an ID and head.", section, raw.number)
            continue
        if len(tokens) > 2:
            report.add_error(
                "RESERVOIR_PATTERN_UNSUPPORTED",
                f"Reservoir {tokens[0]} has a head pattern; the source must be fixed-head.",
                section,
                raw.number,
            )
        head = _number(tokens[1], report, section, raw.number, "Head")
        if head is not None:
            reservoirs.append(Reservoir(tokens[0], head))
    return reservoirs


def _parse_pipes(lines: list[RawLine], report: CompatibilityReport) -> list[Pipe]:
    section = "PIPES"
    pipes: list[Pipe] = []
    for raw in lines:
        tokens = data_tokens(raw.text)
        if not tokens:
            continue
        if len(tokens) < 6:
            report.add_error(
                "RECORD_INCOMPLETE",
                "Pipe needs ID, two nodes, length, diameter and roughness.",
                section,
                raw.number,
            )
            continue
        length = _number(tokens[3], report, section, raw.number, "Length")
        diameter = _number(tokens[4], report, section, raw.number, "Diameter")
        roughness = _number(tokens[5], report, section, raw.number, "Roughness")
        minor_loss = _number(tokens[6], report, section, raw.number, "Minor loss") if len(tokens) > 6 else 0.0
        if None in (length, diameter, roughness, minor_loss):
            continue
        if length <= 0 or diameter <= 0 or roughness <= 0 or minor_loss < 0:
            report.add_error(
                "PIPE_VALUE_INVALID",
                f"Pipe {tokens[0]} needs positive length, diameter and roughness and a non-negative minor loss.",
                section,
                raw.number,
            )
            continue
        status_text = tokens[7].upper() if len(tokens) > 7 else "OPEN"
        if status_text not in PipeStatus.__members__:
            report.add_error(
                "PIPE_STATUS_UNSUPPORTED",
                f"Pipe {tokens[0]} status {tokens[7]!r} is not supported; use OPEN or CLOSED.",
                section,
                raw.number,
            )
            continue
        pipes.append(
            Pipe(tokens[0], tokens[1], tokens[2], length, diameter, roughness, minor_loss, PipeStatus(status_text))
        )
    return pipes


def _parse_demands(lines: list[RawLine], report: CompatibilityReport) -> list[DemandEntry]:
    section = "DEMANDS"
    entries: list[DemandEntry] = []
    for raw in lines:
        tokens = data_tokens(raw.text)
        if not tokens:
            continue
        if len(tokens) < 2:
            report.add_error("RECORD_INCOMPLETE", "Demand needs a junction and a value.", section, raw.number)
            continue
        demand = _number(tokens[1], report, section, raw.number, "Demand")
        if demand is not None:
            entries.append(DemandEntry(tokens[0], demand, tokens[2] if len(tokens) > 2 else None))
    return entries


def _parse_patterns(lines: list[RawLine], report: CompatibilityReport) -> list[DemandPattern]:
    section = "PATTERNS"
    values: dict[str, list[float]] = {}
    for raw in lines:
        tokens = data_tokens(raw.text)
        if not tokens:
            continue
        if len(tokens) < 2:
            report.add_error("RECORD_INCOMPLETE", f"Pattern {tokens[0]} has no multipliers.", section, raw.number)
            continue
        parsed = [_number(token, report, section, raw.number, "Multiplier") for token in tokens[1:]]
        if None in parsed:
            continue
        values.setdefault(tokens[0], []).extend(m for m in parsed if m is not None)
    return [DemandPattern(pattern_id, tuple(multipliers)) for pattern_id, multipliers in values.items()]


def _apply_status(pipes: list[Pipe], lines: list[RawLine], report: CompatibilityReport) -> list[Pipe]:
    section = "STATUS"
    by_id = {pipe.id: index for index, pipe in enumerate(pipes)}
    result = list(pipes)
    for raw in lines:
        tokens = data_tokens(raw.text)
        if not tokens:
            continue
        setting = tokens[1].upper() if len(tokens) > 1 else ""
        if tokens[0] not in by_id or setting not in PipeStatus.__members__:
            report.add_error(
                "STATUS_UNSUPPORTED",
                f"Only OPEN or CLOSED status for pipes is supported (found {' '.join(tokens)!r}).",
                section,
                raw.number,
            )
            continue
        index = by_id[tokens[0]]
        result[index] = replace(result[index], status=PipeStatus(setting))
    return result


def _duplicates(ids: list[str]) -> set[str]:
    seen: set[str] = set()
    return {item for item in ids if item in seen or seen.add(item)}


def _validate_structure(
    junctions: list[Junction],
    reservoirs: list[Reservoir],
    pipes: list[Pipe],
    demand_entries: list[DemandEntry],
    patterns: list[DemandPattern],
    report: CompatibilityReport,
) -> None:
    if len(reservoirs) != 1:
        report.add_error(
            "SOURCE_COUNT",
            f"Exactly one fixed-head reservoir is required; found {len(reservoirs)}.",
            "RESERVOIRS",
        )

    for node_id in sorted(_duplicates([j.id for j in junctions] + [r.id for r in reservoirs])):
        report.add_error("ID_DUPLICATE", f"Node ID {node_id} is defined more than once.")
    for pipe_id in sorted(_duplicates([p.id for p in pipes])):
        report.add_error("ID_DUPLICATE", f"Pipe ID {pipe_id} is defined more than once.", "PIPES")

    # Validate references before connectivity traversal assumes nodes exist.
    node_ids = {j.id for j in junctions} | {r.id for r in reservoirs}
    for pipe in pipes:
        for node_id in (pipe.start_node, pipe.end_node):
            if node_id not in node_ids:
                report.add_error(
                    "PIPE_NODE_UNKNOWN", f"Pipe {pipe.id} refers to unknown node {node_id}.", "PIPES"
                )

    junction_ids = {j.id for j in junctions}
    for entry in demand_entries:
        if entry.junction_id not in junction_ids:
            report.add_error(
                "DEMAND_JUNCTION_UNKNOWN",
                f"Demand refers to unknown junction {entry.junction_id}.",
                "DEMANDS",
            )

    pattern_ids = {p.id for p in patterns}
    referenced = {j.pattern_id for j in junctions} | {e.pattern_id for e in demand_entries}
    for pattern_id in sorted(p for p in referenced if p is not None and p not in pattern_ids):
        report.add_error("PATTERN_UNDEFINED", f"Pattern {pattern_id} is used but not defined.", "PATTERNS")


def _check_default_pattern(network: Network, report: CompatibilityReport) -> None:
    default_id = network.options.effective_default_pattern_id
    pattern = next((p for p in network.patterns if p.id == default_id), None)
    if pattern is None or all(m == 1.0 for m in pattern.multipliers):
        return
    if any(d.pattern_id is None and d.demand != 0 for d in network.effective_demands()):
        report.add_error(
            "DEFAULT_PATTERN_ALTERS_DEMAND",
            f"Default pattern {default_id} would scale demands that have no pattern, "
            "which conflicts with the agreed 1.0 multiplier for unpatterned demands.",
            "OPTIONS",
        )


def _check_connectivity(network: Network, report: CompatibilityReport) -> None:
    """Every junction must be reachable from the reservoir through open pipes."""
    adjacency: dict[str, list[str]] = {j.id: [] for j in network.junctions}
    adjacency[network.reservoir.id] = []
    for pipe in network.pipes:
        if pipe.status is PipeStatus.OPEN:
            adjacency[pipe.start_node].append(pipe.end_node)
            adjacency[pipe.end_node].append(pipe.start_node)

    # Breadth-first traversal ignores closed pipes, which cannot supply a junction.
    reached = {network.reservoir.id}
    queue = deque(reached)
    while queue:
        for neighbour in adjacency[queue.popleft()]:
            if neighbour not in reached:
                reached.add(neighbour)
                queue.append(neighbour)

    unreachable = [j.id for j in network.junctions if j.id not in reached]
    if unreachable:
        shown = ", ".join(unreachable[:10]) + (" ..." if len(unreachable) > 10 else "")
        report.add_error(
            "NETWORK_DISCONNECTED",
            f"{len(unreachable)} junction(s) are not connected to the reservoir through open pipes: {shown}.",
            "PIPES",
        )
