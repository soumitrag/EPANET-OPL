"""Test safe candidate INP generation without loading the EPANET DLL.

Cases verify diameter/roughness edits, preservation of comments, flat-pattern
handling, invalid choices, source-overwrite protection and sample round trips.
The reader parses inputs and checks generated output. Dependencies: pytest,
core network/pipe-setting types and the INP reader/writer.
"""

from pathlib import Path

import pytest

from epanet_opl.core.contracts import PipeSetting
from epanet_opl.core.network import Network
from epanet_opl.epanet.inp_reader import parse_inp_text, read_inp_file
from epanet_opl.epanet.inp_writer import build_candidate_inp, write_candidate_inp

SAMPLE = Path(__file__).resolve().parents[1] / "samples" / "GAsample1.inp"

# This fixture combines junction and [DEMANDS] patterns to check both rewrites.
PATTERNED = """\
[TITLE]
Candidate test

[JUNCTIONS]
;ID  Elev  Demand  Pattern
 J1  0     10      PAT1   ; first
 J2  0     5

[RESERVOIRS]
 R1  50

[PIPES]
;ID Node1 Node2 Length Diameter Roughness MinorLoss Status
 P1  R1  J1  100  200  130  0  Open ; keep me
 P2  J1  J2  100  150  130  0  Open

[DEMANDS]
 J2  3  PAT1  Cat

[PATTERNS]
 PAT1  0.5  2.0

[OPTIONS]
 Units LPS
 Headloss H-W
 Demand Multiplier 1.0
 Pattern PAT1

[END]
"""


def load(text: str) -> Network:
    result = parse_inp_text(text)
    assert result.network is not None, [str(i) for i in result.report.errors]
    return result.network


def test_pipe_diameter_and_roughness_are_replaced_with_comments_preserved() -> None:
    network = load(PATTERNED)
    text = build_candidate_inp(network, {"P1": PipeSetting(250, 140)}, 1.0)
    p1 = next(line for line in text.splitlines() if line.strip().startswith("P1"))
    assert p1.split(";")[0].split() == ["P1", "R1", "J1", "100", "250", "140", "0", "Open"]
    assert "; keep me" in p1
    p2 = next(line for line in text.splitlines() if line.strip().startswith("P2"))
    assert p2.split()[4:6] == ["150", "130"]


def test_roughness_is_kept_when_not_supplied() -> None:
    text = build_candidate_inp(load(PATTERNED), {"P1": PipeSetting(250)}, 1.0)
    p1 = next(line for line in text.splitlines() if line.strip().startswith("P1"))
    assert p1.split()[4:6] == ["250", "130"]


def test_multiplier_is_set_once_and_patterns_are_neutralized() -> None:
    text = build_candidate_inp(load(PATTERNED), {}, 3.2)
    reread = load(text)
    assert reread.options.demand_multiplier == 3.2
    flat = reread.options.default_pattern_id
    assert flat is not None and flat.startswith("OPL_FLAT")
    flat_pattern = next(p for p in reread.patterns if p.id == flat)
    assert flat_pattern.multipliers == (1.0,)
    assert {j.pattern_id for j in reread.junctions if j.pattern_id} == {flat}
    assert {e.pattern_id for e in reread.demand_entries} == {flat}
    assert "Cat" in text


def test_multiplier_and_pattern_option_are_added_when_missing() -> None:
    source = PATTERNED.replace(" Demand Multiplier 1.0\n", "").replace(" Pattern PAT1\n", "")
    reread = load(build_candidate_inp(load(source), {}, 2.0))
    assert reread.options.demand_multiplier == 2.0
    assert reread.options.default_pattern_id.startswith("OPL_FLAT")


def test_flat_pattern_id_does_not_collide_with_existing_pattern() -> None:
    source = PATTERNED.replace(" PAT1  0.5  2.0", " PAT1  0.5  2.0\n OPL_FLAT  4")
    reread = load(build_candidate_inp(load(source), {}, 1.0))
    assert reread.options.default_pattern_id == "OPL_FLAT_1"


def test_unknown_pipe_and_bad_values_are_rejected() -> None:
    network = load(PATTERNED)
    with pytest.raises(ValueError):
        build_candidate_inp(network, {"NOPE": PipeSetting(100)}, 1.0)
    with pytest.raises(ValueError):
        build_candidate_inp(network, {"P1": PipeSetting(0)}, 1.0)
    with pytest.raises(ValueError):
        build_candidate_inp(network, {}, -1.0)


def test_source_is_never_overwritten(tmp_path: Path) -> None:
    source = tmp_path / "model.inp"
    source.write_text(PATTERNED, encoding="utf-8")
    network = read_inp_file(source).network
    assert network is not None
    before = source.read_bytes()
    with pytest.raises(ValueError):
        write_candidate_inp(network, {}, 1.0, source)
    assert source.read_bytes() == before

    candidate = write_candidate_inp(network, {"P1": PipeSetting(300)}, 1.0, tmp_path / "candidate.inp")
    assert candidate.exists()
    assert source.read_bytes() == before


def test_sample_candidate_round_trips() -> None:
    network = read_inp_file(SAMPLE).network
    assert network is not None
    text = build_candidate_inp(network, {"P2": PipeSetting(200, 120)}, 1.0)
    reread = load(text)
    assert len(reread.pipes) == len(network.pipes)
    assert {p.id: p.diameter for p in reread.pipes}["P2"] == 200
    assert {p.id: p.diameter for p in reread.pipes}["P3"] == 125
