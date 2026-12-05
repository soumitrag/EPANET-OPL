"""Present optimizer settings, progress, controls and results.

``OptimizeWidget`` selects among the four engines, builds shared settings,
enables applicable controls, emits run/pause/stop/export signals and displays
generation progress and cost information. ``format_ga_result`` clearly
distinguishes feasible designs from infeasible or failed searches.
Dependencies: PySide6, standard-library timing/random-seed helpers, core
design/units and shared optimization result and settings types.
"""

import secrets
import time

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from epanet_opl.core.design import DesignSpace
from epanet_opl.core.units import UnitLabels
from epanet_opl.optimization.ga import GaResult, GaSettings, GenerationStats

_MAX_SEED = 2**31 - 1


def _probability_spin(value: float) -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setRange(0.0, 1.0)
    spin.setDecimals(3)
    spin.setSingleStep(0.05)
    spin.setValue(value)
    return spin


def _format_seconds(seconds: float) -> str:
    if seconds >= 60:
        minutes, rest = divmod(seconds, 60)
        return f"{int(minutes)} min {rest:04.1f} s"
    if seconds >= 1:
        return f"{seconds:.2f} s"
    return f"{seconds * 1000:.1f} ms"


def format_ga_result(result: GaResult, space: DesignSpace, units: UnitLabels, currency: str) -> str:
    """Report text. Only a feasible design is presented as a design result."""
    s = result.settings
    lines: list[str] = []
    best = result.best_feasible
    # Never present the least-violating infeasible candidate as a valid design.
    if best is not None:
        lines.append("BEST FEASIBLE DESIGN FOUND (cheapest feasible design evaluated)")
        lines.append(f"Pipe cost of resized pipes: {best.total_cost:,.2f} {currency}")
        lines.append(f"Lowest pressure: {best.min_pressure:.3f} {units.pressure} at {best.min_pressure_node}")
        lines.append(f"Highest velocity: {best.max_velocity:.3f} {units.velocity} in {best.max_velocity_pipe}")
        lines.append("")
        lines.append(f"Selected pipes (diameter in {units.diameter}):")
        entries = {**space.entries_for(best.choices), **space.forced_entries}
        costs = {**space.pipe_costs(best.choices), **space.forced_costs()}
        for pid, entry in entries.items():
            set_name = space.pipe_set_names.get(pid)
            label = f"{pid} ({set_name})" if set_name else pid
            lines.append(f"  {label}: {entry.label}, roughness {entry.roughness:g}, cost {costs[pid]:,.2f}")
    else:
        lines.append("NO FEASIBLE DESIGN FOUND. This is not an optimum.")
        least = result.least_violating
        if least is not None and least.violation != float("inf"):
            lines.append(
                f"Least-violating design (INFEASIBLE): violation {least.violation:.3f}, "
                f"cost {least.total_cost:,.2f} {currency}"
            )
    for warning in result.warnings:
        lines.append(f"Warning: {warning}")
    lines.append("")
    lines.append(f"Stopped: {result.stop_reason}")
    lines.append(f"Generations run: {len(result.history) - 1}; design evaluations: {result.evaluations}")
    settings = [
        f"population {s.population_size}",
        f"max generations {s.max_generations}",
        f"stall limit {s.stall_generations}",
        f"seed {s.seed}",
        f"largest-design seed {'on' if s.seed_largest_design else 'off'}",
        f"telescopic design {'on' if s.implement_telescoping else 'off'}",
    ]
    if s.algorithm == "S2OGA":
        settings.extend(
            (
                f"tournament {s.tournament_size}",
                f"crossover {s.crossover_probability:g}",
                f"mutation {s.mutation_probability:g}",
                f"per-gene mutation {result.gene_mutation_probability:.4g}",
                f"elites {s.elite_count}",
            )
        )
    elif s.algorithm == "S2ODE":
        settings.append(f"crossover {s.crossover_probability:g}")
    lines.append(f"Settings ({s.algorithm}): " + ", ".join(settings))
    return "\n".join(lines)


class OptimizeWidget(QWidget):
    run_requested = Signal()
    pause_requested = Signal()
    stop_requested = Signal()
    save_requested = Signal()
    save_current_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        defaults = GaSettings()
        self._engine = QComboBox()
        for label, key in (
            ("S2OGA (Genetic Algorithm)", "S2OGA"),
            ("S2ODE (Differential Evolution)", "S2ODE"),
            ("S2OPS (Particle Swarm)", "S2OPS"),
            ("S2OML (ML Surrogate-Assisted)", "S2OML"),
        ):
            self._engine.addItem(label, key)
        self._engine.currentIndexChanged.connect(
            lambda index: self._on_algorithm_changed(self._engine.itemData(index))
        )
        self._population = QSpinBox()
        self._population.setRange(2, 100000)
        self._population.setValue(defaults.population_size)
        self._generations = QSpinBox()
        self._generations.setRange(1, 100000)
        self._generations.setValue(defaults.max_generations)
        self._tournament = QSpinBox()
        self._tournament.setRange(1, 1000)
        self._tournament.setValue(defaults.tournament_size)
        self._crossover = _probability_spin(defaults.crossover_probability)
        self._mutation = _probability_spin(defaults.mutation_probability)
        self._gene = _probability_spin(0.0)
        self._gene.setSpecialValueText("auto (1.5 / optimized pipes)")
        self._elite = QSpinBox()
        self._elite.setRange(0, 100000)
        self._elite.setValue(defaults.elite_count)
        self._stall = QSpinBox()
        self._stall.setRange(0, 100000)
        self._stall.setValue(defaults.stall_generations)
        self._stall.setSpecialValueText("off")
        self._seed = QSpinBox()
        self._seed.setRange(0, _MAX_SEED)
        self._new_seed()
        new_seed = QPushButton("New random seed")
        new_seed.clicked.connect(self._new_seed)
        self._seed_largest = QCheckBox("Include the all-largest-diameter design in the initial population")
        self._seed_largest.setChecked(defaults.seed_largest_design)
        self._implement_telescoping = QCheckBox("Implement telescopic design")
        self._implement_telescoping.setChecked(defaults.implement_telescoping)

        group = QGroupBox("Optimization settings (single objective: minimum cost)")
        form = QFormLayout(group)
        form.addRow("Population size:", self._population)
        form.addRow("Maximum generations:", self._generations)
        form.addRow("Tournament size:", self._tournament)
        form.addRow("Crossover probability:", self._crossover)
        form.addRow("Mutation probability (per individual):", self._mutation)
        form.addRow("Mutation probability (per gene):", self._gene)
        form.addRow("Elite designs kept:", self._elite)
        form.addRow("Stop after generations without improvement:", self._stall)
        seed_row = QHBoxLayout()
        seed_row.addWidget(self._seed)
        seed_row.addWidget(new_seed)
        seed_row.addStretch()
        form.addRow("Random seed:", seed_row)
        seed_options = QHBoxLayout()
        seed_options.addWidget(self._seed_largest)
        seed_options.addWidget(self._implement_telescoping)
        seed_options.addStretch()
        form.addRow("", seed_options)

        self._run = QPushButton("Run optimization")
        self._pause = QPushButton("Pause")
        self._stop = QPushButton("Stop")
        self._run.clicked.connect(self.run_requested)
        self._pause.clicked.connect(self.pause_requested)
        self._stop.clicked.connect(self.stop_requested)
        self._save = QPushButton("Save results…")
        self._save.setToolTip("Export the best feasible design as a new .inp and write a text run report")
        self._save.clicked.connect(self.save_requested)
        self._save_current = QPushButton("Save current result…")
        self._save_current.setToolTip("Export the best feasible design from the current run and its report")
        self._save_current.clicked.connect(self.save_current_requested)
        self._progress = QLabel("Not started.")
        self._log = QPlainTextEdit()
        self._log.setReadOnly(True)
        self._result = QPlainTextEdit()
        self._result.setReadOnly(True)
        self._previous_cost = QLineEdit()
        self._previous_cost.setReadOnly(True)
        self._current_cost = QLineEdit()
        self._current_cost.setReadOnly(True)
        self._elapsed = QLineEdit("0.0 s")
        self._avg_generation = QLineEdit("-")
        self._avg_run = QLineEdit("-")
        for box in (self._elapsed, self._avg_generation, self._avg_run):
            box.setReadOnly(True)
        self._started_at = 0.0
        self._last_progress_at = 0.0
        self._last_generation = 0
        self._last_evaluations = 0
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._tick)
        self._notice = QLabel("Uses the pipes, limits and demand basis set on the other tabs.")
        self._notice.setWordWrap(True)

        buttons = QHBoxLayout()
        buttons.addWidget(self._run)
        buttons.addWidget(self._pause)
        buttons.addWidget(self._stop)
        buttons.addWidget(self._save)
        buttons.addWidget(self._save_current)
        buttons.addStretch()
        layout = QVBoxLayout(self)
        engine_row = QHBoxLayout()
        engine_row.addWidget(QLabel("Optimization technique:"))
        engine_row.addWidget(self._engine)
        engine_row.addStretch()
        layout.addLayout(engine_row)
        layout.addWidget(group)
        layout.addWidget(self._notice)
        layout.addLayout(buttons)
        layout.addWidget(self._progress)
        timing = QHBoxLayout()
        timing.addWidget(QLabel("Time elapsed:"))
        timing.addWidget(self._elapsed)
        timing.addWidget(QLabel("Avg per generation:"))
        timing.addWidget(self._avg_generation)
        timing.addWidget(QLabel("Avg per design evaluation:"))
        timing.addWidget(self._avg_run)
        layout.addLayout(timing)
        layout.addWidget(QLabel("Progress (per generation):"))
        layout.addWidget(self._log, 1)
        layout.addWidget(QLabel("Result:"))
        costs = QHBoxLayout()
        costs.addWidget(QLabel("Previous comparable best:"))
        costs.addWidget(self._previous_cost)
        costs.addWidget(QLabel("Current run cost:"))
        costs.addWidget(self._current_cost)
        layout.addLayout(costs)
        layout.addWidget(self._result, 3)
        self.set_state(ready=False, running=False)
        self.set_save_enabled(False)
        self._on_algorithm_changed("S2OGA")

    def set_save_enabled(self, enabled: bool) -> None:
        self._save.setEnabled(enabled)
        self._save_current.setEnabled(enabled)

    def set_best_save_enabled(self, enabled: bool) -> None:
        self._save.setEnabled(enabled)

    def _new_seed(self) -> None:
        self._seed.setValue(secrets.randbelow(_MAX_SEED))

    def _on_algorithm_changed(self, algo_key: str) -> None:
        defaults = {
            "S2OGA": (100, 500, 0.85, 80),
            "S2ODE": (50, 300, 0.65, 80),
            "S2OPS": (60, 400, 0.65, 100),
            "S2OML": (40, 150, 0.65, 40),
        }
        if algo_key not in defaults:
            raise ValueError(f"Unsupported optimization technique: {algo_key}")

        population, generations, crossover, stall = defaults[algo_key]
        self._population.setValue(population)
        self._generations.setValue(generations)
        self._tournament.setValue(2)
        self._crossover.setValue(crossover)
        self._mutation.setValue(0.50)
        self._gene.setValue(0.0)
        self._elite.setValue(2 if algo_key == "S2OGA" else 0)
        self._stall.setValue(stall)

        # Disable controls that the selected engine does not use.
        ga_enabled = algo_key == "S2OGA"
        self._tournament.setEnabled(ga_enabled)
        self._crossover.setEnabled(algo_key in {"S2OGA", "S2ODE"})
        self._mutation.setEnabled(ga_enabled)
        self._gene.setEnabled(ga_enabled)
        self._elite.setEnabled(ga_enabled)
        for widget in (
            self._population,
            self._generations,
            self._stall,
            self._seed,
            self._seed_largest,
        ):
            widget.setEnabled(True)

    def settings(self) -> GaSettings:
        """Raises ValueError with all problems if the settings are invalid."""
        # Zero in the spin box means automatic probability, represented by None.
        gene = self._gene.value()
        return GaSettings(
            algorithm=self._engine.currentData(),
            population_size=self._population.value(),
            max_generations=self._generations.value(),
            tournament_size=self._tournament.value(),
            crossover_probability=self._crossover.value(),
            mutation_probability=self._mutation.value(),
            gene_mutation_probability=gene if gene > 0 else None,
            elite_count=self._elite.value(),
            stall_generations=self._stall.value(),
            seed=self._seed.value(),
            seed_largest_design=self._seed_largest.isChecked(),
            implement_telescoping=self._implement_telescoping.isChecked(),
        )

    def set_state(self, ready: bool, running: bool) -> None:
        self._run.setEnabled(ready and not running)
        self._pause.setEnabled(running)
        self._stop.setEnabled(running)
        self._engine.setEnabled(not running)
        if not running:
            self.set_paused(False)

    def set_paused(self, paused: bool) -> None:
        self._pause.setText("Start" if paused else "Pause")
        self._pause.setToolTip(
            "Resume optimization from the paused generation"
            if paused else "Pause after the current generation"
        )
        if paused:
            self._progress.setText(f"Paused after generation {self._last_generation}.")
        elif self._pause.isEnabled():
            self._progress.setText("Resuming optimization…")

    def start_display(self) -> None:
        self.set_paused(False)
        self.set_save_enabled(False)
        self._log.clear()
        self._result.clear()
        self.clear_costs()
        self._progress.setText("Running…")
        self._started_at = time.perf_counter()
        self._last_progress_at = self._started_at
        self._last_generation = 0
        self._last_evaluations = 0
        self._elapsed.setText("0.0 s")
        self._avg_generation.setText("-")
        self._avg_run.setText("-")
        self._timer.start()

    def _tick(self) -> None:
        self._elapsed.setText(_format_seconds(time.perf_counter() - self._started_at))

    def _update_averages(self) -> None:
        # Average only over progress actually received, not a future generation.
        elapsed = self._last_progress_at - self._started_at
        if self._last_generation > 0:
            self._avg_generation.setText(_format_seconds(elapsed / self._last_generation))
        if self._last_evaluations > 0:
            self._avg_run.setText(_format_seconds(elapsed / self._last_evaluations))

    def clear_costs(self) -> None:
        self._previous_cost.clear()
        self._current_cost.clear()

    def show_costs(self, previous: str, current: str) -> None:
        self._previous_cost.setText(previous)
        self._current_cost.setText(current)

    def add_progress(self, stats: GenerationStats, currency: str) -> None:
        if stats.best_feasible_cost is None:
            status = f"no feasible design yet; least violation {stats.best_violation:.3f}"
        else:
            status = f"best feasible cost {stats.best_feasible_cost:,.2f} {currency}"
        text = f"Generation {stats.generation}: {status} ({stats.evaluations} designs evaluated)"
        self._progress.setText(text)
        self._log.appendPlainText(text)
        self._last_progress_at = time.perf_counter()
        self._last_generation = stats.generation
        self._last_evaluations = stats.evaluations
        self._update_averages()

    def show_result(self, text: str) -> None:
        self._result.setPlainText(text)

    def finish_display(self, text: str) -> None:
        self._timer.stop()
        self._tick()
        self._progress.setText(text)
