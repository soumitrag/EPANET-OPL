"""Search discrete pipe sizes using the S2OGA genetic algorithm.

Chromosomes use diameter ranks so catalogs need not be sorted or have equal
lengths. The algorithm seeds and evaluates a population, preserves elites,
selects parents by tournament, crosses and mutates offspring, and optionally
repairs choices for baseline-flow telescoping. Fixed New-pipe diameters constrain
upstream and downstream New pipes, including across Existing pipes, whose own
diameters are not constrained. Feasibility-first ranking,
bounded evaluation caching, cancellation, progress and final polishing come
from this module and shared optimizer infrastructure.
Dependencies: NumPy, Python random/search helpers, core candidate evaluation,
shared optimizer types and baseline-flow topology analysis.
"""

import random
from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import replace
from typing import TypeVar

import numpy as np
from numpy.typing import NDArray

from epanet_opl.core.evaluation import CandidateEvaluator, DesignEvaluation
from epanet_opl.core.network import PipeStatus
from epanet_opl.optimization.ga import (
    GaResult,
    GaSettings,
    GenerationStats,
    StopReason,
    _OptimizerBase,
    _rank,
)
from epanet_opl.optimization.topology import FlowTopologySolver, NetworkTopologyAnalyzer

Chromosome = TypeVar("Chromosome", list[int], NDArray[np.int32])


def _fitness_score(evaluation: DesignEvaluation) -> tuple[float, float]:
    """Return the shared feasibility-first ordering key."""
    return _rank(evaluation)


class S2GAOptimizer(_OptimizerBase):
    """Rank-space GA with baseline-flow telescoping and bounded evaluation caching."""

    def __init__(self, evaluator: CandidateEvaluator, settings: GaSettings) -> None:
        super().__init__(evaluator, settings)
        self._diameters = [
            tuple(entry.diameter for entry in evaluator.space.catalog_for(pipe_id).entries)
            for pipe_id in self._pipe_ids
        ]
        self._sorted_options = [
            sorted((diameter, index) for index, diameter in enumerate(diameters))
            for diameters in self._diameters
        ]
        self._sorted_diameters = [
            [diameter for diameter, _ in options] for options in self._sorted_options
        ]
        # A rank is ordered by diameter; a choice is an index in the original catalog.
        self._rank_to_choice = [
            [idx for _, idx in options] for options in self._sorted_options
        ]
        self._choice_to_rank = [
            {idx: rank for rank, (_, idx) in enumerate(options)}
            for options in self._sorted_options
        ]
        self.repair_pairs: NDArray[np.int32] = np.empty((0, 2), dtype=np.int32)
        self._repair_rules: list[tuple[int, int, tuple[int, ...]]] = []
        self._minimum_choices: list[tuple[int, int, float]] = []
        self._maximum_choices: list[tuple[int, int, float]] = []
        self._topology_warnings: tuple[str, ...] = ()
        self._cache_limit = min(1024, max(128, settings.population_size * 2))
        self._evaluations = 0
        self._overall_best: DesignEvaluation | None = None
        self._feasible_best: DesignEvaluation | None = None

    def _prepare_telescoping(self) -> None:
        solver = self.evaluator.solver
        if not isinstance(solver, FlowTopologySolver):
            raise TypeError("S2OGA telescoping repair requires a flow topology capable solver session.")
        indices = solver.topology_pipe_indices(self._pipe_ids)
        analyzer = NetworkTopologyAnalyzer(self.evaluator.space.fixed_pipe_settings)
        baseline = max(max(diameters) for diameters in self._diameters)
        self.repair_pairs = analyzer.extract_directed_pairs(solver, indices, baseline)
        self._topology_warnings = tuple(
            f"Telescoping baseline: {warning}" for warning in analyzer.baseline_warnings
        )
        if analyzer.unreachable_pipes:
            ids = [
                pipe_id for pipe_id, index in zip(self._pipe_ids, indices, strict=True)
                if index in analyzer.unreachable_pipes
            ]
            self._topology_warnings += (
                "Telescoping topology could not reach these pipes from the source along baseline "
                "flow; some constraints are omitted: " + ", ".join(ids),
            )

        minimum = [values[0] for values in self._sorted_diameters]
        maximum = [values[-1] for values in self._sorted_diameters]
        if self.evaluator.space.forced_entries:
            self._apply_forced_diameter_bounds(solver, analyzer, indices, minimum, maximum)

        pairs = [(int(up), int(down)) for up, down in self.repair_pairs]
        for up, down in reversed(pairs):
            position = bisect_left(self._sorted_diameters[up], minimum[down])
            if position == len(self._sorted_options[up]):
                raise ValueError(
                    "Telescoping is impossible with the assigned catalogs: "
                    f"pipe {self._pipe_ids[up]} cannot supply pipe {self._pipe_ids[down]}."
                )
            minimum[up] = max(minimum[up], self._sorted_diameters[up][position])
        for gene, (required, limit) in enumerate(zip(minimum, maximum, strict=True)):
            if required > limit:
                raise ValueError(
                    "Telescoping is impossible with the assigned catalogs and fixed diameters: "
                    f"pipe {self._pipe_ids[gene]} requires at least {required} but permits at most {limit}."
                )
        self._minimum_choices = [
            (gene, options[bisect_left(values, required)][1], required)
            for gene, (options, values, required) in enumerate(zip(
                self._sorted_options, self._sorted_diameters, minimum, strict=True
            ))
            if required > values[0]
        ]
        self._maximum_choices = [
            (gene, options[bisect_right(values, limit) - 1][1], limit)
            for gene, (options, values, limit) in enumerate(zip(
                self._sorted_options, self._sorted_diameters, maximum, strict=True
            ))
            if limit < values[-1]
        ]
        self._repair_rules = []
        for up, down in pairs:
            replacements = []
            for diameter in self._diameters[up]:
                position = bisect_right(self._sorted_diameters[down], diameter) - 1
                replacements.append(self._sorted_options[down][position][1] if position >= 0 else -1)
            self._repair_rules.append((up, down, tuple(replacements)))

    def _apply_forced_diameter_bounds(
        self, solver: FlowTopologySolver, analyzer: NetworkTopologyAnalyzer,
        indices: tuple[int, ...], minimum: list[float], maximum: list[float],
    ) -> None:
        space = self.evaluator.space
        open_ids = {pipe.id for pipe in space.network.pipes if pipe.status is PipeStatus.OPEN}
        forced_ids = tuple(pipe_id for pipe_id in space.forced_entries if pipe_id in open_ids)
        forced_indices = solver.topology_pipe_indices(forced_ids)
        forced = {
            index: (pipe_id, space.forced_entries[pipe_id].diameter)
            for pipe_id, index in zip(forced_ids, forced_indices, strict=True)
        }
        genes = {index: gene for gene, index in enumerate(indices)}
        incoming: dict[int, list[tuple[int, int]]] = defaultdict(list)
        outgoing: dict[int, list[tuple[int, int]]] = defaultdict(list)
        endpoints: dict[int, tuple[int, int]] = {}
        for index, first, second, flow in analyzer.baseline_edges:
            upstream, downstream = (first, second) if flow >= 0 else (second, first)
            endpoints[index] = (upstream, downstream)
            outgoing[upstream].append((index, downstream))
            incoming[downstream].append((index, upstream))

        source = analyzer.baseline_source
        if source is None:
            raise RuntimeError("Telescoping baseline topology has no source.")
        reachable = {source}
        queue = deque([source])
        while queue:
            for _, node in outgoing[queue.popleft()]:
                if node not in reachable:
                    reachable.add(node)
                    queue.append(node)

        missing = set(forced) - endpoints.keys()
        if missing:
            raise RuntimeError(f"Fixed New pipes missing from baseline topology: {sorted(missing)}")
        unreachable = [pipe_id for index, (pipe_id, _) in forced.items()
                       if endpoints[index][0] not in reachable]
        if unreachable:
            self._topology_warnings += (
                "Telescoping topology could not reach these fixed New pipes from the source along "
                "baseline flow; some constraints are omitted: " + ", ".join(unreachable),
            )

        for index, (pipe_id, diameter) in forced.items():
            upstream, downstream = endpoints[index]
            if upstream not in reachable:
                continue
            for graph, start, is_upstream in (
                (incoming, upstream, True), (outgoing, downstream, False),
            ):
                visited = {start}
                queue = deque([start])
                while queue:
                    for other_index, node in graph[queue.popleft()]:
                        if node not in reachable:
                            continue
                        gene = genes.get(other_index)
                        if gene is not None:
                            values = self._sorted_diameters[gene]
                            if is_upstream:
                                position = bisect_left(values, diameter)
                                if position == len(values):
                                    raise ValueError(
                                        "Telescoping is impossible with the assigned catalogs: "
                                        f"pipe {self._pipe_ids[gene]} cannot supply fixed pipe {pipe_id}."
                                    )
                                minimum[gene] = max(minimum[gene], values[position])
                            else:
                                position = bisect_right(values, diameter) - 1
                                if position < 0:
                                    raise ValueError(
                                        "Telescoping is impossible with the assigned catalogs: "
                                        f"fixed pipe {pipe_id} cannot supply pipe {self._pipe_ids[gene]}."
                                    )
                                maximum[gene] = min(maximum[gene], values[position])
                        elif other_index in forced:
                            other_id, other_diameter = forced[other_index]
                            if ((is_upstream and other_diameter < diameter)
                                    or (not is_upstream and other_diameter > diameter)):
                                up_id, down_id = (other_id, pipe_id) if is_upstream else (pipe_id, other_id)
                                raise ValueError(
                                    "Telescoping is impossible with fixed diameters: "
                                    f"pipe {up_id} cannot supply pipe {down_id}."
                                )
                        if node not in visited:
                            visited.add(node)
                            queue.append(node)

    def enforce_telescoping(self, chromosome: Chromosome) -> Chromosome:
        for gene, minimum_choice, minimum_diameter in self._minimum_choices:
            if self._diameters[gene][chromosome[gene]] < minimum_diameter:
                chromosome[gene] = minimum_choice
        for gene, maximum_choice, maximum_diameter in self._maximum_choices:
            if self._diameters[gene][chromosome[gene]] > maximum_diameter:
                chromosome[gene] = maximum_choice
        for up, down, replacements in self._repair_rules:
            if self._diameters[down][chromosome[down]] > self._diameters[up][chromosome[up]]:
                chromosome[down] = replacements[chromosome[up]]
        return chromosome

    def _evaluate(self, genes: tuple[int, ...]) -> DesignEvaluation:
        repaired = (
            tuple(self.enforce_telescoping(list(genes)))
            if self.settings.implement_telescoping
            else genes
        )
        # Cache the repaired design, because distinct raw chromosomes may repair identically.
        cached = self._cache.pop(repaired, None)
        if cached is None:
            cached = self.evaluator.evaluate(dict(zip(self._pipe_ids, repaired, strict=True)))
            self._evaluations += 1
            if self._overall_best is None or _rank(cached) < _rank(self._overall_best):
                self._overall_best = cached
            if cached.feasible and (
                self._feasible_best is None or _rank(cached) < _rank(self._feasible_best)
            ):
                self._feasible_best = cached
        self._cache[repaired] = cached
        if len(self._cache) > self._cache_limit:
            self._cache.pop(next(iter(self._cache)))
        return cached

    def _best_overall(self) -> DesignEvaluation:
        if self._overall_best is None:
            raise ValueError("No designs have been evaluated.")
        return self._overall_best

    def _best_feasible(self) -> DesignEvaluation | None:
        return self._feasible_best

    def _evaluation_count(self) -> int:
        return self._evaluations

    def _progress_warnings(self) -> tuple[str, ...]:
        return self._topology_warnings

    def _record(
        self,
        generation: int,
        history: list[GenerationStats],
        on_generation: Callable[[GenerationStats], None] | None,
    ) -> tuple[float, float]:
        rank = super()._record(generation, history, on_generation)
        history[-1] = replace(history[-1], best_feasible=None)
        return rank

    def _ranks_to_choices(self, ranks: list[int]) -> list[int]:
        choices = [self._rank_to_choice[g][r] for g, r in enumerate(ranks)]
        return self.enforce_telescoping(choices)

    def _choices_to_ranks(self, choices: list[int]) -> list[int]:
        return [self._choice_to_rank[g][c] for g, c in enumerate(choices)]

    def _generate_graded_ranks(self, fraction: float) -> list[int]:
        return [
            max(0, min(len(options) - 1, round(fraction * (len(options) - 1))))
            for options in self._sorted_options
        ]

    def _creep_and_swap_mutate(
        self, ranks: list[int], gene_probability: float, rng: random.Random
    ) -> None:
        """Combines directional rank creep (-1 biased) with a 35% chance of a coupled 2-pipe swap."""
        num_genes = len(ranks)
        for g, count in enumerate(self._options_by_gene):
            if count <= 1 or rng.random() >= gene_probability:
                continue
            step = -1 if rng.random() < 0.65 else 1
            ranks[g] = max(0, min(count - 1, ranks[g] + step))

        # Coupled 2-pipe micro-swap (shrinks 1 pipe, steps 1 pipe up) to cross loop bottlenecks
        if rng.random() < 0.35:
            shrinkable = [g for g in range(num_genes) if ranks[g] > 0]
            expandable = [
                g for g in range(num_genes) if ranks[g] < self._options_by_gene[g] - 1
            ]
            if shrinkable and expandable:
                g_down = rng.choice(shrinkable)
                g_up = rng.choice(expandable)
                if g_down != g_up:
                    ranks[g_down] -= 1
                    ranks[g_up] += 1

    def _perturb_duplicate_ranks(self, ranks: list[int], rng: random.Random) -> None:
        """Perturb a recently evaluated offspring."""
        num_genes = len(ranks)
        shrinkable = [g for g in range(num_genes) if ranks[g] > 0]
        if shrinkable:
            g_down = rng.choice(shrinkable)
            ranks[g_down] -= 1
            if rng.random() < 0.45:
                expandable = [
                    g for g in range(num_genes)
                    if g != g_down and ranks[g] < self._options_by_gene[g] - 1
                ]
                if expandable:
                    ranks[rng.choice(expandable)] += 1
        else:
            g_rand = rng.randrange(num_genes)
            ranks[g_rand] = min(self._options_by_gene[g_rand] - 1, ranks[g_rand] + 1)

    def _polish_cost(self, should_stop: Callable[[], bool] | None = None) -> None:
        """Try at most two one-step downsizes per pipe, retaining feasible improvements."""
        best = self._best_feasible()
        if best is None:
            return
        genes = [best.choices[pid] for pid in self._pipe_ids]
        space = self.evaluator.space
        for _ in range(2):
            improved = False
            order = sorted(
                range(len(genes)),
                key=lambda g: space._length_m[self._pipe_ids[g]]
                * space.catalog_for(self._pipe_ids[g]).entries[genes[g]].cost_per_metre,
                reverse=True,
            )
            for gene in order:
                if should_stop is not None and should_stop():
                    return
                rank = self._choice_to_rank[gene][genes[gene]]
                if rank == 0:
                    continue
                trial = genes.copy()
                trial[gene] = self._rank_to_choice[gene][rank - 1]
                result = self._evaluate(tuple(trial))
                if result.feasible and result.total_cost < best.total_cost:
                    best = result
                    genes = [best.choices[pid] for pid in self._pipe_ids]
                    improved = True
            if not improved:
                break

    def _run(
        self,
        on_generation: Callable[[GenerationStats], None] | None,
        should_stop: Callable[[], bool] | None,
    ) -> GaResult:
        settings = self.settings
        if settings.implement_telescoping:
            self._prepare_telescoping()
        rng = random.Random(settings.seed)
        num_genes = len(self._pipe_ids)
        pop_size = settings.population_size
        elite_count = settings.elite_count
        tournament_k = min(settings.tournament_size, pop_size)
        gene_probability = (
            settings.gene_mutation_probability
            if settings.gene_mutation_probability is not None
            else min(1.0, 1.5 / num_genes)
        )

        population_ranks = [
            [rng.randrange(count) for count in self._options_by_gene]
            for _ in range(pop_size)
        ]

        # Mix graded seeds with random candidates to explore multiple size levels.
        fractions = [0.0, 0.05, 0.15, 0.25, 0.35, 0.45, 0.55, 0.70, 0.85]
        seeds = [self._generate_graded_ranks(frac) for frac in fractions]
        if settings.seed_largest_design:
            seeds.insert(0, self._choices_to_ranks(self._largest_design()))
        for idx, ranks in enumerate(seeds[:max(1, pop_size // 3)]):
            population_ranks[idx] = ranks

        fitness_scores: list[tuple[float, float]] = []
        for index, ranks in enumerate(population_ranks):
            choices = self._ranks_to_choices(ranks)
            population_ranks[index] = self._choices_to_ranks(choices)
            fitness_scores.append(_fitness_score(self._evaluate(tuple(choices))))

        history: list[GenerationStats] = []
        best_seen = self._record(0, history, on_generation)
        stall = 0
        reason = StopReason.MAX_GENERATIONS
        cancelled = False

        for generation in range(1, settings.max_generations + 1):
            if should_stop is not None and should_stop():
                reason, cancelled = StopReason.CANCELLED, True
                break

            ranked_indices = sorted(range(pop_size), key=lambda i: fitness_scores[i])
            elites = [population_ranks[i].copy() for i in ranked_indices[:elite_count]]
            elite_fits = [fitness_scores[i] for i in ranked_indices[:elite_count]]

            # Tournament Selection
            offspring: list[list[int]] = []
            for _ in range(pop_size - elite_count):
                picks = rng.sample(range(pop_size), tournament_k)
                winner_idx = min(picks, key=lambda i: fitness_scores[i])
                offspring.append(population_ranks[winner_idx].copy())

            # Blended Uniform / Two-Point Crossover
            for first, second in zip(offspring[::2], offspring[1::2], strict=False):
                if rng.random() < settings.crossover_probability and num_genes >= 2:
                    if rng.random() < 0.5:
                        # Uniform crossover (preserves local loop groupings better than 2-point)
                        for g in range(num_genes):
                            if rng.random() < 0.5:
                                first[g], second[g] = second[g], first[g]
                    else:
                        start, end = sorted(rng.sample(range(num_genes + 1), 2))
                        first[start:end], second[start:end] = second[start:end], first[start:end]

            # Creep + Coupled Swap Mutation + Duplicate Avoidance
            offspring_fits: list[tuple[float, float]] = []
            for ind_ranks in offspring:
                if rng.random() < settings.mutation_probability:
                    self._creep_and_swap_mutate(ind_ranks, gene_probability, rng)

                choices = self._ranks_to_choices(ind_ranks)
                if tuple(choices) in self._cache:
                    self._perturb_duplicate_ranks(ind_ranks, rng)
                    choices = self._ranks_to_choices(ind_ranks)

                ind_ranks[:] = self._choices_to_ranks(choices)
                eval_res = self._evaluate(tuple(choices))
                offspring_fits.append(_fitness_score(eval_res))

            population_ranks = elites + offspring
            fitness_scores = elite_fits + offspring_fits

            current = self._record(generation, history, on_generation)
            if current < best_seen:
                best_seen, stall = current, 0
            else:
                stall += 1

            if settings.stall_generations and stall >= settings.stall_generations:
                reason = StopReason.STALLED
                break

        if not cancelled:
            self._polish_cost(should_stop)
            if should_stop is not None and should_stop():
                reason, cancelled = StopReason.CANCELLED, True

        result = self._result(gene_probability, history, reason, cancelled)
        return replace(result, warnings=result.warnings + self._topology_warnings)


S2Optimizer = S2GAOptimizer
