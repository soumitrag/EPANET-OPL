"""Derive baseline-flow pipe ordering and repair telescoping design choices.

``NetworkTopologyAnalyzer`` directs links using a hydraulic baseline and
finds source-reachable upstream/downstream pairs. ``TelescopingRepair`` uses
each pipe's own catalog to ensure constrained downstream diameters do not
exceed upstream diameters; impossible catalogs raise an error. It reports
unreachable pipes because not all relationships can then be constrained.
Dependencies: NumPy, standard-library graph/search/typing helpers and the
core pipe-setting contract; a solver implements ``FlowTopologySolver``.
"""

import math
from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
from collections.abc import Mapping
from typing import Protocol, TypeVar, runtime_checkable

import numpy as np
from numpy.typing import NDArray

from epanet_opl.core.contracts import PipeSetting

Chromosome = TypeVar("Chromosome", list[int], NDArray[np.int32])


@runtime_checkable
class FlowTopologySolver(Protocol):
    def topology_pipe_indices(self, pipe_ids: tuple[str, ...]) -> tuple[int, ...]: ...

    def baseline_flow_topology(
        self, pipe_indices: tuple[int, ...], baseline_diameter: float,
        fixed_settings: Mapping[str, PipeSetting],
    ) -> tuple[int, list[tuple[int, int, int, float]], tuple[str, ...]]: ...


class NetworkTopologyAnalyzer:
    def __init__(self, fixed_settings: Mapping[str, PipeSetting]) -> None:
        self.fixed_settings = fixed_settings
        self.unreachable_pipes: tuple[int, ...] = ()
        self.baseline_warnings: tuple[str, ...] = ()
        self.baseline_source: int | None = None
        self.baseline_edges: list[tuple[int, int, int, float]] = []

    def extract_directed_pairs(
        self, engine: FlowTopologySolver, pipe_indices: tuple[int, ...],
        baseline_diameter_val: float,
    ) -> NDArray[np.int32]:
        source, edges, self.baseline_warnings = engine.baseline_flow_topology(
            pipe_indices, baseline_diameter_val, self.fixed_settings
        )
        self.baseline_source = source
        self.baseline_edges = edges
        genes = {index: gene for gene, index in enumerate(pipe_indices)}
        if len(genes) != len(pipe_indices):
            raise ValueError("Duplicate pipe indices in telescoping topology.")
        incoming: dict[int, list[int]] = defaultdict(list)
        outgoing: dict[int, list[tuple[int, int]]] = defaultdict(list)
        adjacency: dict[int, list[int]] = defaultdict(list)
        selected_nodes: dict[int, tuple[int, int]] = {}
        for index, first, second, flow in edges:
            if not math.isfinite(flow):
                raise RuntimeError(f"Non-finite baseline flow for pipe index {index}.")
            # EPANET link orientation is not necessarily the actual flow direction.
            upstream, downstream = (first, second) if flow >= 0 else (second, first)
            adjacency[upstream].append(downstream)
            if index in genes:
                gene = genes[index]
                selected_nodes[index] = (upstream, downstream)
                incoming[downstream].append(gene)
                outgoing[upstream].append((gene, downstream))
        missing = set(pipe_indices) - selected_nodes.keys()
        if missing:
            raise RuntimeError(f"Optimizable pipes missing from baseline topology: {sorted(missing)}")
        levels = {source: 0}
        queue = deque([source])
        while queue:
            node = queue.popleft()
            for child in adjacency[node]:
                if child not in levels:
                    levels[child] = levels[node] + 1
                    queue.append(child)
        self.unreachable_pipes = tuple(
            index for index, (upstream, _) in selected_nodes.items() if upstream not in levels
        )
        pairs = [
            (up_gene, down_gene)
            for node in sorted(incoming, key=lambda n: levels.get(n, math.inf))
            if node in levels
            for up_gene in incoming[node]
            for down_gene, child in outgoing[node]
            if child in levels and levels[child] > levels[node]
        ]
        return np.asarray(pairs, dtype=np.int32).reshape(-1, 2)


class TelescopingRepair:
    """Prepare and apply baseline-flow diameter constraints to catalog choices."""

    def __init__(
        self, pipe_ids: tuple[str, ...], diameters: list[tuple[float, ...]]
    ) -> None:
        self.pipe_ids = pipe_ids
        self.diameters = diameters
        self.sorted_options = [
            sorted((diameter, index) for index, diameter in enumerate(values))
            for values in diameters
        ]
        self.sorted_diameters = [
            [diameter for diameter, _ in options] for options in self.sorted_options
        ]
        self.repair_pairs: NDArray[np.int32] = np.empty((0, 2), dtype=np.int32)
        self.repair_rules: list[tuple[int, int, tuple[int, ...]]] = []
        self.minimum_choices: list[tuple[int, int, float]] = []
        self.warnings: tuple[str, ...] = ()
        self.prepared = False

    def prepare(
        self, solver: FlowTopologySolver, fixed_settings: Mapping[str, PipeSetting]
    ) -> None:
        indices = solver.topology_pipe_indices(self.pipe_ids)
        analyzer = NetworkTopologyAnalyzer(fixed_settings)
        baseline = max(max(values) for values in self.diameters)
        self.repair_pairs = analyzer.extract_directed_pairs(solver, indices, baseline)
        self.warnings = tuple(
            f"Telescoping baseline: {warning}" for warning in analyzer.baseline_warnings
        )
        if analyzer.unreachable_pipes:
            ids = [
                pipe_id for pipe_id, index in zip(self.pipe_ids, indices, strict=True)
                if index in analyzer.unreachable_pipes
            ]
            self.warnings += (
                "Telescoping topology could not reach these pipes from the source along baseline "
                "flow; some constraints are omitted: " + ", ".join(ids),
            )

        pairs = [(int(up), int(down)) for up, down in self.repair_pairs]
        minimum = [values[0] for values in self.sorted_diameters]
        # Propagate downstream minimum requirements back toward the source.
        for up, down in reversed(pairs):
            position = bisect_left(self.sorted_diameters[up], minimum[down])
            if position == len(self.sorted_options[up]):
                raise ValueError(
                    "Telescoping is impossible with the assigned catalogs: "
                    f"pipe {self.pipe_ids[up]} cannot supply pipe {self.pipe_ids[down]}."
                )
            minimum[up] = max(minimum[up], self.sorted_diameters[up][position])
        self.minimum_choices = [
            (gene, options[bisect_left(values, required)][1], required)
            for gene, (options, values, required) in enumerate(zip(
                self.sorted_options, self.sorted_diameters, minimum, strict=True
            ))
            if required > values[0]
        ]
        self.repair_rules = []
        # Precompute catalog-index replacements for each permitted upstream size.
        for up, down in pairs:
            replacements = []
            for diameter in self.diameters[up]:
                position = bisect_right(self.sorted_diameters[down], diameter) - 1
                replacements.append(
                    self.sorted_options[down][position][1] if position >= 0 else -1
                )
            self.repair_rules.append((up, down, tuple(replacements)))
        self.prepared = True

    def enforce(self, choices: Chromosome) -> Chromosome:
        for gene, minimum_choice, minimum_diameter in self.minimum_choices:
            if self.diameters[gene][choices[gene]] < minimum_diameter:
                choices[gene] = minimum_choice
        for up, down, replacements in self.repair_rules:
            if self.diameters[down][choices[down]] > self.diameters[up][choices[up]]:
                replacement = replacements[choices[up]]
                if replacement < 0:
                    raise ValueError(
                        "Telescoping is impossible with the assigned catalogs: "
                        f"pipe {self.pipe_ids[up]} cannot supply pipe {self.pipe_ids[down]}."
                    )
                choices[down] = replacement
        return choices
