"""Build a human-readable report for a finished pipe-sizing run.

``RunContext`` captures the model, units, constraints, demand basis, design
space and solver information not carried by the optimization result itself.
The report includes inputs, catalogs, search settings and outcomes; a design
table is included only for a feasible candidate. It can describe an exported
INP path or state that no design was exported.
Dependencies: standard-library dataclasses/datetime and the core design,
catalog, units and optimization result types.
"""

from dataclasses import dataclass
from datetime import datetime

from epanet_opl.core.catalog import PipeCatalog
from epanet_opl.core.design import DesignConstraints, DesignSpace
from epanet_opl.core.units import UnitLabels
from epanet_opl.optimization.ga import GaResult

EXISTING = "E"
NEW = "N"


@dataclass(frozen=True)
class RunContext:
    """Everything about the run that the optimizer result does not carry itself."""

    model_name: str
    flow_units: str
    headloss_formula: str
    units: UnitLabels
    roughness_unit: str
    constraints: DesignConstraints
    demand_multiplier: float
    demand_basis: str
    space: DesignSpace
    dll_path: str
    ga_engine: str = "S2OGA"
    implement_telescoping: bool = True


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    widths = [max(len(header[i]), *(len(r[i]) for r in rows)) if rows else len(header[i]) for i in range(len(header))]
    def fmt(cells: list[str]) -> str:
        return "  ".join(c.rjust(w) if i else c.ljust(w) for i, (c, w) in enumerate(zip(cells, widths, strict=True)))
    return [fmt(header), "  ".join("-" * w for w in widths), *(fmt(r) for r in rows)]


def _list_text(ids: tuple[str, ...] | list[str]) -> str:
    return ", ".join(ids) if ids else "none"


def build_run_report(
    context: RunContext, result: GaResult, exported_inp: str | None, created: datetime | None = None
) -> str:
    """Report text. A design table is given only for a feasible design; otherwise the run is reported as failed."""
    space, units, currency = context.space, context.units, context.space.catalog.currency
    network = space.network
    c, s = context.constraints, result.settings
    out: list[str] = ["EPANET-OPL RUN REPORT", "=" * 21, ""]
    out.append(f"Created: {(created or datetime.now()).strftime('%Y-%m-%d %H:%M:%S')}")
    out.append(f"Source model: {context.model_name} (never modified)")
    out.append(f"Exported design (.inp): {exported_inp or 'not exported'}")
    out.append(f"EPANET engine DLL: {context.dll_path}")
    out.append("")

    out.append("1. INPUTS AND LIMITS")
    out.append("-" * 20)
    out.append(f"Flow units: {context.flow_units}; head-loss formula: {context.headloss_formula}")
    out.append(f"Demand basis: {context.demand_basis}; final demand multiplier {context.demand_multiplier:g}")
    out.append(f"Minimum pressure (all junctions): {c.min_pressure:g} {units.pressure}")
    velocity = f"{c.max_velocity:g} {units.velocity}" if c.max_velocity is not None else "not limited"
    out.append(f"Maximum velocity (all pipes): {velocity}")
    out.append(f"Currency: {currency}; costs are per metre of pipe length")
    out.append(f"Pipes in model: {len(network.pipes)}; optimized: {len(space.resizable_pipe_ids)}")
    closed = [p.id for p in network.pipes if p.status.value == "CLOSED"]
    out.append(f"Closed pipes (kept as in the source): {_list_text(closed)}")
    optimizer_settings = [
        f"population {s.population_size}",
        f"max generations {s.max_generations}",
        f"stall limit {s.stall_generations}",
        f"seed {s.seed}",
        f"largest-design seed {'on' if s.seed_largest_design else 'off'}",
        f"telescopic design {'on' if s.implement_telescoping else 'off'}",
    ]
    if s.algorithm == "S2OGA":
        optimizer_settings.extend(
            (
                f"tournament {s.tournament_size}",
                f"crossover {s.crossover_probability:g}",
                f"mutation {s.mutation_probability:g}",
                f"per-gene mutation {result.gene_mutation_probability:.4g}",
                f"elites {s.elite_count}",
            )
        )
    elif s.algorithm == "S2ODE":
        optimizer_settings.append(f"crossover {s.crossover_probability:g}")
    out.append(
        f"Optimization ({context.ga_engine}, single objective: minimum cost): "
        + ", ".join(optimizer_settings)
    )
    if s.implement_telescoping:
        out.append(
            "Telescoping repair: baseline-flow source-rooted constraints on adjacent optimized "
            "pipes; feedback, equal-level, fixed and unreachable pipes are not fully constrained."
        )
    out.append("")

    out.append("2. PIPE CATALOG USED")
    out.append("-" * 20)
    # Report each distinct named catalog once even when many pipes use it.
    pipe_set_catalogs: list[tuple[str, PipeCatalog]] = []
    seen_catalogs: set[tuple[str, PipeCatalog]] = set()
    for pipe_id in space.resizable_pipe_ids:
        set_name = space.pipe_set_names.get(pipe_id, "Catalog")
        catalog = space.catalog_for(pipe_id)
        key = (set_name, catalog)
        if key not in seen_catalogs:
            pipe_set_catalogs.append(key)
            seen_catalogs.add(key)
    out.extend(
        _table(
            ["Pipe set", "Material", f"Diameter ({units.diameter})",
             "Roughness", f"Cost ({currency}/length)"],
            [
                [set_name, e.material, f"{e.diameter:g}", f"{e.roughness:g}",
                 f"{catalog.display_cost(e):,.2f}/{catalog.cost_unit}"]
                for set_name, catalog in pipe_set_catalogs
                for e in catalog.entries
            ],
        )
    )
    out.append("")

    out.append("3. RESULT")
    out.append("-" * 9)
    best = result.best_feasible
    if best is None:
        out.append("NO FEASIBLE DESIGN FOUND. This run did not produce an optimum.")
        least = result.least_violating
        if least is not None and least.violation != float("inf"):
            out.append(
                f"Least-violating design evaluated (INFEASIBLE, not exported): violation {least.violation:.3f}, "
                f"cost {least.total_cost:,.2f} {currency}"
            )
    else:
        out.append("FEASIBLE DESIGN: the cheapest feasible design evaluated (a GA does not prove global optimality).")
        out.append(f"Total cost of optimized pipes: {best.total_cost:,.2f} {currency}")
        out.append(
            f"Constraint margins: lowest pressure {best.min_pressure:.3f} {units.pressure} at {best.min_pressure_node} "
            f"(limit {c.min_pressure:g}); highest velocity {best.max_velocity:.3f} {units.velocity} "
            f"in {best.max_velocity_pipe} (limit {velocity})"
        )
        out.append("")
        out.append(
            "Pipe table. Status E = existing pipe, kept unchanged (excluded by the user, or closed); "
            "N = new pipe selected from the catalog."
        )
        entries = {**space.entries_for(best.choices), **space.forced_entries}
        costs = {**space.pipe_costs(best.choices), **space.forced_costs()}
        settings = space.pipe_settings(best.choices)
        rows: list[list[str]] = []
        for pipe in network.pipes:
            entry = entries.get(pipe.id)
            if entry is None:
                setting = settings.get(pipe.id)
                pipe_set = space.fixed_pipe_set_names.get(pipe.id, "-")
                rows.append(
                    [
                        pipe.id, EXISTING, pipe_set, f"{pipe.length:g}", f"{pipe.diameter:g}",
                        f"{setting.diameter:g}" if setting is not None else f"{pipe.diameter:g}",
                        f"{pipe.roughness:g}",
                        f"{setting.roughness:g}" if setting is not None and setting.roughness is not None
                        else f"{pipe.roughness:g}",
                        "-", "-",
                    ]
                )
            else:
                rows.append(
                    [pipe.id, NEW, space.pipe_set_names.get(pipe.id, "Catalog"),
                     f"{pipe.length:g}", f"{pipe.diameter:g}", f"{entry.diameter:g}",
                     f"{pipe.roughness:g}", f"{settings[pipe.id].roughness:g}",
                     entry.material, f"{costs[pipe.id]:,.2f}"]
                )
        out.extend(
            _table(
                ["Pipe", "Status", "Pipe set", f"Length ({units.length})", f"Old dia ({units.diameter})",
                 f"New dia ({units.diameter})", "Old rough.", "New rough.", "Material", f"Cost ({currency})"],
                rows,
            )
        )
        out.append(f"Total: {best.total_cost:,.2f} {currency} (E pipes are not costed)")
    for warning in result.warnings:
        out.append(f"Warning: {warning}")
    out.append("")
    out.append(f"Stopped: {result.stop_reason}")
    out.append(f"Generations run: {len(result.history) - 1}; design evaluations: {result.evaluations}")
    if s.algorithm == "S2OGA":
        out.append("The final result may include cost reduction after the last recorded generation.")
    out.append("")

    out.append("4. CONVERGENCE HISTORY")
    out.append("-" * 22)
    out.extend(
        _table(
            ["Generation", "Designs evaluated", "Least violation", f"Best cost ({currency})", f"Best feasible cost ({currency})"],
            [
                [
                    str(h.generation),
                    str(h.evaluations),
                    f"{h.best_violation:.3f}",
                    f"{h.best_cost:,.2f}",
                    f"{h.best_feasible_cost:,.2f}" if h.best_feasible_cost is not None else "-",
                ]
                for h in result.history
            ],
        )
    )
    return "\n".join(out) + "\n"
