"""Provide EPANET unit labels and catalog roughness conversion.

The source model's flow-unit code determines customary or metric length,
diameter, pressure and velocity labels. Roughness labels depend on the
headloss formula; Darcy-Weisbach catalog roughness is stored in mm and is
converted when a US-unit solver expects thousandths of a foot.
Dependencies: standard-library dataclasses only.
"""

from dataclasses import dataclass

US_FLOW_UNITS = frozenset({"CFS", "GPM", "MGD", "IMGD", "AFD"})
SI_FLOW_UNITS = frozenset({"LPS", "LPM", "MLD", "CMH", "CMD"})


@dataclass(frozen=True)
class UnitLabels:
    length: str
    diameter: str
    pressure: str
    velocity: str


def unit_labels(flow_units: str) -> UnitLabels:
    """Labels for EPANET 2.2 results; US flow units imply US customary, others metric."""
    units = flow_units.upper()
    if units in US_FLOW_UNITS:
        return UnitLabels(length="ft", diameter="in", pressure="psi", velocity="ft/s")
    if units in SI_FLOW_UNITS:
        return UnitLabels(length="m", diameter="mm", pressure="m", velocity="m/s")
    raise ValueError(f"Unknown flow units: {flow_units!r}")


def roughness_label(headloss_formula: str, flow_units: str) -> str:
    """Description of the roughness value expected by the model's headloss formula."""
    formula = headloss_formula.upper()
    if formula == "H-W":
        return "Hazen-Williams C"
    if formula == "C-M":
        return "Manning n"
    if formula == "D-W":
        return "Darcy-Weisbach, " + ("0.001 ft" if unit_labels(flow_units).length == "ft" else "mm")
    raise ValueError(f"Unknown headloss formula: {headloss_formula!r}")


def catalog_roughness_label(formula: str) -> str:
    if formula == "H-W":
        return "H-W C"
    if formula == "D-W":
        return "D-W, mm"
    if formula == "C-M":
        return "Manning n"
    raise ValueError(f"Unknown headloss formula: {formula!r}")


def catalog_roughness_for_model(value: float, formula: str, flow_units: str) -> float:
    """Convert catalog D-W roughness in mm to EPANET's thousandths of a foot for US models."""
    # 0.001 ft equals 0.3048 mm; other formulas need no unit conversion here.
    if formula == "D-W" and unit_labels(flow_units).length == "ft":
        return value / 0.3048
    return value
