"""Shared settings and optimizer infrastructure for discrete pipe sizing.

Constraint handling is feasibility-first: fitness is the lexicographic pair
(violation, cost), both minimised. A feasible design has violation 0, so it always beats an
infeasible one; infeasible designs rank by violation; failed hydraulic solves (violation =
infinity) rank last. Cost remains the only objective; violation is a constraint measure.

``GaSettings``, ``GenerationStats`` and ``GaResult`` are shared by all four
engines. ``_OptimizerBase`` evaluates and caches choices, tracks best results,
manages reusable solver sessions and offers cost-reduction helpers.
Dependencies: standard-library math, dataclasses and callbacks plus core
candidate evaluation. Individual search algorithms live in the ``s2o`` modules.
"""

import math
from collections.abc import Callable
from dataclasses import dataclass, field

from epanet_opl.core.evaluation import CandidateEvaluator, DesignEvaluation, EvaluationStatus


@dataclass(frozen=True)
class GaSettings:
    population_size: int = 100
    max_generations: int = 100
    tournament_size: int = 3
    crossover_probability: float = 0.8
    mutation_probability: float = 0.3
    # Per-gene mutation probability inside a mutated individual; None means 1 / number of pipes.
    gene_mutation_probability: float | None = None
    elite_count: int = 1
    # Stop after this many generations without improvement; 0 disables.
    stall_generations: int = 30
    seed: int = 0
    seed_largest_design: bool = True
    implement_telescoping: bool = True
    algorithm: str = "S2OGA"

    def __post_init__(self) -> None:
        problems: list[str] = []
        if self.algorithm not in {"S2OGA", "S2ODE", "S2OPS", "S2OML"}:
            problems.append("algorithm must be one of S2OGA, S2ODE, S2OPS, or S2OML")
        if self.population_size < 2:
            problems.append("population size must be at least 2")
        if self.max_generations < 1:
            problems.append("maximum generations must be at least 1")
        if self.tournament_size < 1:
            problems.append("tournament size must be at least 1")
        for name, value in (
            ("crossover probability", self.crossover_probability),
            ("mutation probability", self.mutation_probability),
        ):
            if not 0.0 <= value <= 1.0:
                problems.append(f"{name} must be between 0 and 1")
        gene = self.gene_mutation_probability
        if gene is not None and not 0.0 <= gene <= 1.0:
            problems.append("per-gene mutation probability must be between 0 and 1")
        if not 0 <= self.elite_count < self.population_size:
            problems.append("elite count must be at least 0 and below the population size")
        if self.stall_generations < 0:
            problems.append("stall generations must be 0 or more")
        if problems:
            raise ValueError("; ".join(problems))


@dataclass(frozen=True)
class GenerationStats:
    generation: int
    evaluations: int
    best_violation: float
    best_cost: float
    best_feasible_cost: float | None
    best_feasible: DesignEvaluation | None = field(default=None, compare=False, repr=False)
    warnings: tuple[str, ...] = field(default_factory=tuple, compare=False, repr=False)


class StopReason:
    MAX_GENERATIONS = "maximum generations reached"
    STALLED = "no improvement for the stall limit"
    CANCELLED = "stopped by the user"


@dataclass(frozen=True)
class GaResult:
    """``best_feasible`` is the only design that may be called a valid optimum."""

    settings: GaSettings
    gene_mutation_probability: float
    pipe_ids: tuple[str, ...]
    best_feasible: DesignEvaluation | None
    least_violating: DesignEvaluation | None
    history: tuple[GenerationStats, ...]
    evaluations: int
    stop_reason: str
    cancelled: bool = False
    warnings: tuple[str, ...] = field(default_factory=tuple)


def _rank(evaluation: DesignEvaluation) -> tuple[float, float]:
    return (evaluation.violation, evaluation.total_cost)


class _OptimizerBase:
    def __init__(self, evaluator: CandidateEvaluator, settings: GaSettings) -> None:
        self.evaluator = evaluator
        self.settings = settings
        self._pipe_ids = evaluator.space.resizable_pipe_ids
        self._options_by_gene = tuple(
            evaluator.space.option_count_for(pipe_id) for pipe_id in self._pipe_ids
        )
        # Chromosome tuples identify repeat evaluations; keep the cache bounded.
        self._cache: dict[tuple[int, ...], DesignEvaluation] = {}
        self._cache_limit = min(1024, max(128, settings.population_size * 2))
        self._evaluations = 0
        self._overall_best: DesignEvaluation | None = None
        self._feasible_best: DesignEvaluation | None = None

    def _evaluate(self, genes: tuple[int, ...]) -> DesignEvaluation:
        cached = self._cache.get(genes)
        if cached is None:
            cached = self.evaluator.evaluate(dict(zip(self._pipe_ids, genes, strict=True)))
            self._evaluations += 1
            # Retain best results separately so cache eviction cannot lose them.
            if self._overall_best is None or _rank(cached) < _rank(self._overall_best):
                self._overall_best = cached
            if cached.status is EvaluationStatus.FEASIBLE and (
                self._feasible_best is None or _rank(cached) < _rank(self._feasible_best)
            ):
                self._feasible_best = cached
            self._cache[genes] = cached
            if len(self._cache) > self._cache_limit:
                self._cache.pop(next(iter(self._cache)))
        return cached

    def _largest_design(self) -> list[int]:
        space = self.evaluator.space
        result: list[int] = []
        for pipe_id in self._pipe_ids:
            entries = space.catalog_for(pipe_id).entries
            result.append(
                max(range(len(entries)), key=lambda i: (entries[i].diameter, -entries[i].cost_per_metre))
            )
        return result

    def run(
        self,
        on_generation: Callable[[GenerationStats], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> GaResult:
        original = self.evaluator
        # Reuse a solver project where available, restoring the original evaluator afterward.
        with original.session() as evaluator:
            self.evaluator = evaluator
            try:
                return self._run(on_generation, should_stop)
            finally:
                self.evaluator = original

    def _run(
        self,
        on_generation: Callable[[GenerationStats], None] | None,
        should_stop: Callable[[], bool] | None,
    ) -> GaResult:
        raise NotImplementedError

    def _best_overall(self) -> DesignEvaluation:
        if self._overall_best is None:
            raise ValueError("No designs have been evaluated.")
        return self._overall_best

    def _best_feasible(self) -> DesignEvaluation | None:
        return self._feasible_best

    def _evaluation_count(self) -> int:
        return self._evaluations

    def _batch_cost_reduction(
        self,
        max_evaluations: int,
        group_size: int = 16,
        should_stop: Callable[[], bool] | None = None,
    ) -> DesignEvaluation | None:
        """Reduce many pipe costs per hydraulic solve, splitting infeasible batches."""
        best = self._best_feasible()
        if best is None or max_evaluations <= 0:
            return best

        space = self.evaluator.space
        genes = [best.choices[pipe_id] for pipe_id in self._pipe_ids]
        lower_options: list[list[int]] = []
        potential_savings: list[float] = []
        for gene, pipe_id in enumerate(self._pipe_ids):
            entries = space.catalog_for(pipe_id).entries
            current_cost = entries[genes[gene]].cost_per_metre
            cheaper = sorted(
                (index for index, entry in enumerate(entries)
                 if entry.cost_per_metre < current_cost),
                key=lambda index: entries[index].cost_per_metre,
            )
            lower_options.append(cheaper)
            potential_savings.append(
                space._length_m[pipe_id]
                * (current_cost - entries[cheaper[0]].cost_per_metre)
                if cheaper else 0.0
            )

        order = sorted(
            (gene for gene, options in enumerate(lower_options) if options),
            key=potential_savings.__getitem__,
            reverse=True,
        )
        pending = [
            order[start:start + max(1, group_size)]
            for start in range(0, len(order), max(1, group_size))
        ]
        start_count = self._evaluation_count()

        while pending and self._evaluation_count() - start_count < max_evaluations:
            if should_stop is not None and should_stop():
                break
            group = pending.pop(0)
            proposed = genes.copy()
            for gene in group:
                proposed[gene] = lower_options[gene][0]
            result = self._evaluate(tuple(proposed))
            if result.status is EvaluationStatus.FEASIBLE:
                genes = [result.choices[pipe_id] for pipe_id in self._pipe_ids]
                best = result
            elif len(group) > 1:
                midpoint = len(group) // 2
                pending[0:0] = [group[:midpoint], group[midpoint:]]
            else:
                gene = group[0]
                for choice in lower_options[gene][1:]:
                    if self._evaluation_count() - start_count >= max_evaluations:
                        break
                    if should_stop is not None and should_stop():
                        return best
                    trial = genes.copy()
                    trial[gene] = choice
                    result = self._evaluate(tuple(trial))
                    if result.status is EvaluationStatus.FEASIBLE:
                        genes = [result.choices[pipe_id] for pipe_id in self._pipe_ids]
                        best = result
                        break

        return best

    def _coordinate_descent(
        self, max_passes: int = 2, should_stop: Callable[[], bool] | None = None
    ) -> None:
        """Greedily reduce each feasible candidate's cost with bounded hydraulic evaluations."""
        best = self._best_feasible()
        if best is None:
            return
        genes = [best.choices[pid] for pid in self._pipe_ids]
        catalogs = [self.evaluator.space.catalog_for(pid).entries for pid in self._pipe_ids]
        lengths = [self.evaluator.space._length_m[pid] for pid in self._pipe_ids]
        for _ in range(max_passes):
            if should_stop is not None and should_stop():
                break
            improved = False
            # High cost contribution first; try smaller catalog choices, largest reduction first.
            order = sorted(
                range(len(genes)),
                key=lambda g: lengths[g] * catalogs[g][genes[g]].cost_per_metre,
                reverse=True,
            )
            for gene in order:
                if should_stop is not None and should_stop():
                    break
                current = genes[gene]
                candidates = sorted(
                    (i for i, entry in enumerate(catalogs[gene])
                     if entry.cost_per_metre < catalogs[gene][current].cost_per_metre),
                    key=lambda i: catalogs[gene][i].cost_per_metre,
                    reverse=True,
                )
                for choice in candidates:
                    trial = genes.copy()
                    trial[gene] = choice
                    result = self._evaluate(tuple(trial))
                    if result.status is EvaluationStatus.FEASIBLE and result.total_cost < best.total_cost - 1e-6:
                        genes = [result.choices[pipe_id] for pipe_id in self._pipe_ids]
                        best, improved = result, True
                        break
            if not improved:
                break

    def _progress_warnings(self) -> tuple[str, ...]:
        return ()

    def _record(
        self,
        generation: int,
        history: list[GenerationStats],
        on_generation: Callable[[GenerationStats], None] | None,
    ) -> tuple[float, float]:
        best = self._best_overall()
        feasible = self._best_feasible()
        stats = GenerationStats(
            generation,
            self._evaluation_count(),
            best.violation,
            best.total_cost,
            feasible.total_cost if feasible else None,
            feasible,
            self._progress_warnings(),
        )
        history.append(stats)
        if on_generation is not None:
            on_generation(stats)
        return _rank(best)

    def _result(
        self, gene_probability: float, history: list[GenerationStats], reason: str, cancelled: bool
    ) -> GaResult:
        feasible = self._best_feasible()
        least = None if feasible else self._best_overall()
        warnings: list[str] = []
        if feasible is None:
            warnings.append("No feasible design was found; the least-violating design is not a valid optimum.")
            if least is not None and math.isinf(least.violation):
                warnings.append("Every evaluated design failed hydraulically.")
        return GaResult(
            self.settings, gene_probability, tuple(self._pipe_ids), feasible, least,
            tuple(history), self._evaluation_count(), reason, cancelled, tuple(warnings),
        )
