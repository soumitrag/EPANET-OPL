"""Resolve the demand multiplier used for a steady-state design calculation.

The steady-state mode keeps the input model's multiplier. Peak-pattern mode
combines it with the largest defined pattern factor, accounting for demands
without a pattern and flagging an unused governing pattern for confirmation.
``DemandBasis`` records the explanation for the network tab and run report.
Dependencies: standard-library dataclasses/enums and the core network model.
"""

from dataclasses import dataclass
from enum import StrEnum

from epanet_opl.core.network import Network


class DemandMode(StrEnum):
    STEADY_STATE = "steady_state"
    PEAK_PATTERN = "peak_pattern"


@dataclass(frozen=True)
class DemandBasis:
    """Multiplier basis to display to the user and record in the run report."""

    mode: DemandMode
    source_multiplier: float
    final_multiplier: float
    max_pattern_factor: float | None
    governing_pattern_id: str | None
    governing_pattern_is_used: bool | None
    # True when a pattern that no demand uses sets the maximum and the user must confirm it.
    requires_confirmation: bool
    has_unpatterned_demands: bool
    # True when demands without a pattern (factor 1.0) exceed every pattern maximum, so 1.0
    # governs instead of a pattern value. The user must be informed.
    unpatterned_factor_governs: bool = False


def referenced_pattern_ids(network: Network) -> set[str]:
    """Pattern IDs that actually shape at least one demand."""
    defined = {p.id for p in network.patterns}
    demands = network.effective_demands()
    used = {d.pattern_id for d in demands if d.pattern_id is not None}
    # An unassigned demand may still use EPANET's defined default pattern.
    if any(d.pattern_id is None and d.demand != 0 for d in demands):
        default_id = network.options.effective_default_pattern_id
        if default_id in defined:
            used.add(default_id)
    return used


def resolve_demand_basis(network: Network, mode: DemandMode) -> DemandBasis:
    source = network.options.demand_multiplier
    demands = network.effective_demands()
    has_unpatterned = any(d.pattern_id is None and d.demand != 0 for d in demands)

    if mode is DemandMode.STEADY_STATE:
        return DemandBasis(mode, source, source, None, None, None, False, has_unpatterned)

    if not network.patterns:
        return DemandBasis(mode, source, source, 1.0, None, None, False, has_unpatterned)

    governing_id = ""
    peak = float("-inf")
    for pattern in network.patterns:
        pattern_peak = max(pattern.multipliers)
        if pattern_peak > peak:
            peak = pattern_peak
            governing_id = pattern.id

    # An unpatterned demand is multiplied by one, so it can exceed every
    # defined pattern even though no pattern itself reaches one.
    if has_unpatterned and peak < 1.0:
        return DemandBasis(mode, source, source, 1.0, None, None, False, True, True)

    # A maximum from an unused pattern is shown but requires user confirmation.
    is_used = governing_id in referenced_pattern_ids(network)
    return DemandBasis(
        mode,
        source,
        source * peak,
        peak,
        governing_id,
        is_used,
        not is_used,
        has_unpatterned,
    )
