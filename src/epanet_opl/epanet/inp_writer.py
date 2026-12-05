"""Write candidate EPANET input files for steady-state design evaluation.

The source text is copied line by line; only the following are changed:
- diameter (and optionally roughness) of the pipes being evaluated;
- the global Demand Multiplier, set to the selected final multiplier;
- demand pattern references, redirected to a flat pattern of 1.0 (also made the default
  pattern), so the multiplier is applied exactly once. EPANET applies the first pattern
  period even in a zero-duration run, so patterns must be neutralized explicitly.
Everything else, including comments and spacing, is preserved.

``build_candidate_inp`` returns text; ``write_candidate_inp`` writes it to a
separate path and refuses to overwrite the source. Dependencies: standard
regex/path/typing tools and core ``Network`` and ``PipeSetting`` models.
"""

import re
from collections.abc import Mapping
from pathlib import Path

from epanet_opl.core.contracts import PipeSetting
from epanet_opl.core.network import Network

_TOKEN = re.compile(r"\S+")
_FLAT_PATTERN_BASE = "OPL_FLAT"


def _flat_pattern_id(network: Network) -> str:
    existing = {p.id.upper() for p in network.patterns}
    candidate = _FLAT_PATTERN_BASE
    suffix = 0
    while candidate.upper() in existing:
        suffix += 1
        candidate = f"{_FLAT_PATTERN_BASE}_{suffix}"
    return candidate


def _number_text(value: float) -> str:
    return f"{value:.12g}"


def _replace_token(line: str, index: int, replacement: str) -> str:
    """Replace the index-th data token, leaving spacing and any trailing comment intact."""
    data, separator, comment = line.partition(";")
    tokens = list(_TOKEN.finditer(data))
    if index >= len(tokens):
        return line
    token = tokens[index]
    return data[: token.start()] + replacement + data[token.end() :] + separator + comment


def _data_tokens(line: str) -> list[str]:
    return line.split(";", 1)[0].split()


def build_candidate_inp(
    network: Network,
    pipe_settings: Mapping[str, PipeSetting],
    demand_multiplier: float,
) -> str:
    """Return candidate INP text. Raises ValueError for unknown pipes or invalid values."""
    known_pipes = {pipe.id for pipe in network.pipes}
    unknown = sorted(set(pipe_settings) - known_pipes)
    if unknown:
        raise ValueError(f"Unknown pipe IDs in candidate: {', '.join(unknown)}")
    for pipe_id, setting in pipe_settings.items():
        if setting.diameter <= 0 or (setting.roughness is not None and setting.roughness <= 0):
            raise ValueError(f"Pipe {pipe_id} needs a positive diameter and roughness.")
    if demand_multiplier < 0:
        raise ValueError("Demand multiplier must not be negative.")
    if not network.source_text:
        raise ValueError("Network has no source text to build a candidate from.")

    # Avoid colliding with an existing user pattern and retain the source newline style.
    flat_id = _flat_pattern_id(network)
    newline = "\r\n" if "\r\n" in network.source_text else "\n"
    lines = network.source_text.splitlines(keepends=True)

    output: list[str] = []
    section = ""
    options_header_index: int | None = None
    multiplier_set = False
    pattern_set = False

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and "]" in stripped:
            section = stripped[1 : stripped.index("]")].strip().upper()
            if section == "END":
                break
            if section == "OPTIONS" and options_header_index is None:
                options_header_index = len(output)
            output.append(line)
            continue

        tokens = _data_tokens(line)
        if tokens:
            ending = line[len(line.rstrip("\r\n")) :]
            if section == "PIPES":
                setting = pipe_settings.get(tokens[0])
                if setting is not None and len(tokens) >= 6:
                    line = _replace_token(line, 4, _number_text(setting.diameter))
                    if setting.roughness is not None:
                        line = _replace_token(line, 5, _number_text(setting.roughness))
            # Redirect explicit pattern references as well as the default option;
            # otherwise EPANET would apply a pattern on top of the chosen multiplier.
            elif section == "JUNCTIONS" and len(tokens) > 3:
                line = _replace_token(line, 3, flat_id)
            elif section == "DEMANDS" and len(tokens) > 2:
                line = _replace_token(line, 2, flat_id)
            elif section == "OPTIONS":
                upper = [token.upper() for token in tokens]
                if upper[:2] == ["DEMAND", "MULTIPLIER"]:
                    line = f" Demand Multiplier   {_number_text(demand_multiplier)}{ending}"
                    multiplier_set = True
                elif upper[0] == "PATTERN":
                    line = f" Pattern             {flat_id}{ending}"
                    pattern_set = True
        output.append(line)

    if options_header_index is None:
        raise ValueError("Network source has no [OPTIONS] section.")

    # Add missing options once, then append the flat pattern before [END].
    additions: list[str] = []
    if not multiplier_set:
        additions.append(f" Demand Multiplier   {_number_text(demand_multiplier)}{newline}")
    if not pattern_set:
        additions.append(f" Pattern             {flat_id}{newline}")
    output[options_header_index + 1 : options_header_index + 1] = additions

    if output and not output[-1].endswith(("\n", "\r")):
        output[-1] += newline
    output.append(f"{newline}[PATTERNS]{newline}")
    output.append(f"{flat_id} 1{newline}")
    output.append(f"{newline}[END]{newline}")
    return "".join(output)


def write_candidate_inp(
    network: Network,
    pipe_settings: Mapping[str, PipeSetting],
    demand_multiplier: float,
    destination: str | Path,
) -> Path:
    """Write a candidate INP to ``destination``; refuses to overwrite the source model."""
    target = Path(destination).resolve()
    if network.source_path is not None and target == network.source_path.resolve():
        raise ValueError("Refusing to overwrite the source INP file.")
    text = build_candidate_inp(network, pipe_settings, demand_multiplier)
    target.write_text(text, encoding="utf-8", newline="")
    return target
