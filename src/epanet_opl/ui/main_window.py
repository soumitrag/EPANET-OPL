"""Coordinate the application's tabs, project files and optimization runs.

``MainWindow`` loads a network, synchronizes catalog choices with design pages,
validates inputs and constructs the design space, evaluator and selected
optimizer. It manages background workers, progress, history, reports and
safe INP export. Project loading restores saved design inputs after the model
and catalog inventory are available.
Dependencies: PySide6, standard-library JSON/path helpers and the project's
core, EPANET, optimization and UI modules. The user supplies the EPANET DLL.
"""

import json
import os
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QThread, QUrl, Slot
from PySide6.QtGui import QCloseEvent, QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from epanet_opl.core.catalog import PipeCatalog
from epanet_opl.core.catalog_store import CatalogStore
from epanet_opl.core.contracts import PipeSetting
from epanet_opl.core.design import DesignSpace
from epanet_opl.core.evaluation import CandidateEvaluator
from epanet_opl.core.network import Network
from epanet_opl.core.project_store import PROJECT_FILE_EXT, ProjectData, load_project, save_project
from epanet_opl.core.report import RunContext, build_run_report
from epanet_opl.core.run_history import RunHistory, build_run_record, comparison_key
from epanet_opl.core.units import UnitLabels, catalog_roughness_label, roughness_label, unit_labels
from epanet_opl.epanet.dll_solver import Epanet22Solver, SolverConfigurationError
from epanet_opl.epanet.inp_reader import read_inp_file
from epanet_opl.epanet.inp_writer import write_candidate_inp
from epanet_opl.optimization.ga import GaResult, GaSettings, GenerationStats
from epanet_opl.optimization.s2ode import S2DEOptimizer
from epanet_opl.optimization.s2oga import S2GAOptimizer
from epanet_opl.optimization.s2oml import S2MLOptimizer
from epanet_opl.optimization.s2ops import S2PSOptimizer
from epanet_opl.ui.catalog_widget import CatalogWidget
from epanet_opl.ui.design_widget import DesignWidget
from epanet_opl.ui.help_dialog import HelpDialog
from epanet_opl.ui.network_widget import NetworkWidget
from epanet_opl.ui.optimize_widget import OptimizeWidget, format_ga_result
from epanet_opl.ui.workers import EvaluationWorker, OptimizationWorker

_DESIGN_TABS = (2, 3, 4)
_OPTIMIZERS = {
    "S2OGA": S2GAOptimizer,
    "S2ODE": S2DEOptimizer,
    "S2OPS": S2PSOptimizer,
    "S2OML": S2MLOptimizer,
}


class MainWindow(QMainWindow):
    def __init__(self, settings: QSettings | None = None, catalog_store: CatalogStore | None = None) -> None:
        super().__init__()
        self.setWindowTitle("EPANET-OPL — Pipe Sizing Optimizer - Light")
        self.resize(1100, 760)
        self._settings = settings or QSettings("EPANET-OPL", "EPANET-OPL")
        self._network: Network | None = None
        self._units: UnitLabels | None = None
        self._catalog: PipeCatalog | None = None
        self._solver: Epanet22Solver | None = None
        self._thread: QThread | None = None
        self._worker: EvaluationWorker | OptimizationWorker | None = None
        self._active_run_context: RunContext | None = None
        self._last_run: tuple[GaResult, RunContext] | None = None
        self._session_best: dict[str, dict] = {}
        self._progress_history: list[GenerationStats] = []
        self._active_settings: GaSettings | None = None
        self._active_engine = ""
        self._current_project_path: Path | None = None

        self._open = QPushButton("Open EPANET model…")
        self._open.clicked.connect(self._choose_inp)
        self._save_project = QPushButton("Save Project")
        self._save_project.clicked.connect(self._save_project_file)
        self._save_project.setEnabled(False)
        self._load_project = QPushButton("Load Project")
        self._load_project.clicked.connect(self._load_project_file)
        self._help = QPushButton("?")
        self._help.clicked.connect(self._show_help)
        self._help.setMaximumWidth(40)
        
        self._dll = QLineEdit(str(self._settings.value("dll_path", "") or os.environ.get("EPANET_OPL_DLL", "")))
        self._dll.setPlaceholderText("Path to a 64-bit EPANET 2.2 epanet2.dll")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._choose_dll)

        self._network_tab = NetworkWidget()
        store = catalog_store or CatalogStore()
        self._catalog_tab = CatalogWidget(store, self._settings)
        self._run_history = RunHistory(store.directory.parent / "optimization_runs.jsonl")
        self._design_tab = DesignWidget()
        self._optimize_tab = OptimizeWidget()
        self._catalog_tab.changed.connect(self._refresh_catalog)
        self._tabs = QTabWidget()
        self._tabs.addTab(self._network_tab, "1. Network")
        self._tabs.addTab(self._catalog_tab, "2. Pipe catalog")
        self._tabs.addTab(self._design_tab.allocation_page, "3. Pipe set allocation")
        self._tabs.addTab(self._design_tab.review_page, "4. Review Pipes")
        self._tabs.addTab(self._design_tab.evaluation_page, "5. Design and evaluation")
        self._tabs.addTab(self._optimize_tab, "6. Optimize")
        self._design_tab.set_network(None, None)

        top_section = QWidget()
        top_section.setObjectName("topSection")
        top_section.setStyleSheet("""
            QWidget#topSection { background-color: #f3f5f7; }
            QWidget#topSection QPushButton {
                background-color: #e8edf2;
                color: #202a33;
                border: 1px solid #c7d0d9;
                border-radius: 4px;
                padding: 5px 8px;
            }
            QWidget#topSection QLineEdit {
                background-color: white;
                color: #202a33;
                border: 1px solid #c7d0d9;
                border-radius: 4px;
                padding: 4px 6px;
            }
            QWidget#topSection QLabel { color: #3e4c59; }
        """)
        top_row = QHBoxLayout(top_section)
        top_row.setContentsMargins(8, 6, 8, 6)
        top_row.addWidget(self._open)
        top_row.addWidget(self._save_project)
        top_row.addWidget(self._load_project)
        top_row.addWidget(QLabel("EPANET DLL:"))
        top_row.addWidget(self._dll, 1)
        top_row.addWidget(browse)
        top_row.addWidget(self._help)
        
        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setSpacing(20)  # Gap between the top section and tabs, in pixels
        layout.addWidget(top_section)
        layout.addWidget(self._tabs)
        self.setCentralWidget(root)
        
        status_bar = self.statusBar()
        status_bar.showMessage("Open an EPANET model to begin.")

        copyright_label = QLabel("© Soumitra Ganguly")
        copyright_label.setStyleSheet("color: gray; font-size: 10px;")
        status_bar.addPermanentWidget(copyright_label)

        self._about = QPushButton("Copyright")
        self._about.clicked.connect(self._show_about)
        self._about.setFixedWidth(70)
        self._about.setStyleSheet("color: gray; font-size: 10px;")
        status_bar.addPermanentWidget(self._about)
        

        self._tabs.currentChanged.connect(self._on_tab_changed)
        self._design_tab.evaluate_requested.connect(self._evaluate)
        self._optimize_tab.run_requested.connect(self._optimize)
        self._optimize_tab.pause_requested.connect(self._toggle_optimization_pause)
        self._optimize_tab.stop_requested.connect(self._stop_optimization)
        self._optimize_tab.save_requested.connect(self._save_results)
        self._optimize_tab.save_current_requested.connect(self._save_current_result)

    def _choose_inp(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open EPANET model", "", "EPANET input (*.inp)")
        if path:
            self.load_model(path)

    def load_model(self, path: str) -> bool:
        try:
            result = read_inp_file(path)
        except OSError as exc:
            QMessageBox.warning(self, "Open model", f"Could not read the file:\n{exc}")
            return False
        self._current_project_path = None
        self._network = result.network
        self._last_run = None
        self._optimize_tab.set_save_enabled(False)
        self._network_tab.show_result(path, result.network, result.report)
        self._optimize_tab.show_result("")
        self._optimize_tab.clear_costs()
        self._optimize_tab.set_state(ready=result.network is not None, running=False)
        self._save_project.setEnabled(result.network is not None)
        if result.network is None:
            self._units = None
            self._design_tab.set_network(None, None)
            self.statusBar().showMessage("Model is not compatible with Phase 1; see the report.")
            return False
        options = result.network.options
        self._units = unit_labels(options.flow_units)
        self._catalog_tab.set_units(
            self._units.diameter, catalog_roughness_label(options.headloss_formula),
            options.headloss_formula,
        )
        self._design_tab.set_network(result.network, self._units)
        self._refresh_catalog()
        warnings = len(result.report.warnings)
        self.statusBar().showMessage(f"Loaded {Path(path).name}" + (f" with {warnings} warning(s)." if warnings else "."))
        return True

    def _choose_dll(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select EPANET 2.2 DLL", "", "DLL (*.dll)")
        if path:
            self._dll.setText(path)

    def _on_tab_changed(self, index: int) -> None:
        if index in _DESIGN_TABS:
            self._refresh_catalog()

    def _refresh_catalog(self) -> None:
        # A broken draft should not make previously saved pipe sets disappear.
        try:
            pipe_sets = self._catalog_tab.catalogs_for_design()
            preferred = self._catalog_tab.current_set or (
                "Unsaved pipe set" if "Unsaved pipe set" in pipe_sets else None
            )
            if preferred not in pipe_sets:  # the open set may be an existing set, not a design set
                preferred = next(iter(pipe_sets), None)
            self._catalog = pipe_sets.get(preferred) if preferred is not None else None
            existing_sets = self._catalog_tab.existing_pipe_sets()
            self._design_tab.set_catalog_problem("")
            self._design_tab.set_pipe_sets(
                pipe_sets, existing_sets, preferred,
                preserve_missing=self._current_project_path is not None,
            )
        except (OSError, ValueError) as exc:
            self._catalog = None
            try:
                saved_catalogs = self._catalog_tab.saved_catalogs()
                saved_existing = self._catalog_tab.saved_existing_pipe_sets()
            except (OSError, ValueError) as saved_exc:
                self._design_tab.set_catalog(None, f"{exc}; could not load saved sets: {saved_exc}")
                return
            self._design_tab.set_catalog_problem(
                f"{exc}. Only saved sets are shown; fix the catalog problem before evaluation or optimization."
            )
            self._design_tab.set_pipe_sets(saved_catalogs, saved_existing, preserve_missing=True)

    def _solver_for(self, dll_text: str) -> Epanet22Solver:
        path = Path(dll_text)
        if self._solver is None or self._solver.dll_path != path:
            self._solver = Epanet22Solver(path)
        return self._solver

    def _prepare(self) -> tuple[CandidateEvaluator, DesignSpace] | None:
        """Validate every input and build the evaluator; warns the user and returns None on a problem."""
        if self._network is None or self._units is None or self._thread is not None:
            return None
        self._refresh_catalog()
        if self._catalog is None:
            problem = self._design_tab.catalog_problem
            self._warn(
                f"Catalog problem: {problem}" if problem
                else "No valid pipe set is available. Fix it on the Pipe catalog tab."
            )
            return None
        basis = self._network_tab.confirmed_basis()
        if basis is None:
            self._warn("Confirm the governing demand pattern on the Network tab first.")
            return None
        dll_text = self._dll.text().strip()
        if not dll_text:
            self._warn("Select the EPANET 2.2 DLL first.")
            return None
        try:
            problems = self._design_tab.evaluation_problems()
            if problems:
                raise ValueError("; ".join(problems))
            constraints = self._design_tab.constraints()
            self._design_tab.effective_pipe_sets()
            resizable_pipe_ids = self._design_tab.resizable_pipe_ids()
            if not resizable_pipe_ids:
                raise ValueError("There are no open New pipes to optimize.")
            # Build the same per-pipe catalogs and fixed settings used by the solver.
            pipe_catalogs = self._design_tab.catalogs_for_pipes(resizable_pipe_ids)
            assignments = self._design_tab.effective_pipe_sets()
            base_catalog = next(iter(pipe_catalogs.values()))
            fixed_pipe_settings = self._design_tab.fixed_pipe_settings()
            forced_entries = self._design_tab.forced_entries()
            space = DesignSpace(
                self._network,
                base_catalog,
                resizable_pipe_ids,
                pipe_catalogs,
                {pipe_id: assignments[pipe_id] for pipe_id in (*resizable_pipe_ids, *forced_entries)},
                fixed_pipe_settings,
                self._design_tab.existing_pipe_set_names(),
                forced_entries,
            )
            solver = self._solver_for(dll_text)
            evaluator = CandidateEvaluator(space, constraints, solver, basis.final_multiplier)
        except (ValueError, SolverConfigurationError) as exc:
            self._warn(str(exc))
            return None
        self._settings.setValue("dll_path", dll_text)
        return evaluator, space

    def _evaluate(self) -> None:
        """Check the user's entries against the network data; no hydraulics, GA or cost."""
        if self._network is None:
            return
        self._refresh_catalog()
        problems = self._design_tab.evaluation_problems()
        try:
            self._design_tab.constraints()
        except ValueError as exc:
            problems.append(str(exc))
        if self._network_tab.confirmed_basis() is None:
            problems.append("The governing demand pattern is not confirmed on the Network tab.")
        if not problems:
            try:
                self._prepare_space_only()
            except ValueError as exc:
                problems.append(str(exc))
        summary = self._design_tab.evaluation_summary()
        if problems:
            text = "MISMATCHES FOUND\n" + "\n".join(f"  - {p}" for p in problems) + f"\n\n{summary}"
            self.statusBar().showMessage(f"{len(problems)} mismatch(es) found.")
        else:
            text = f"NO MISMATCHES FOUND\n{summary}"
            self.statusBar().showMessage("Entries are consistent with the network data.")
        self._design_tab.show_text(text)

    def _prepare_space_only(self) -> None:
        """Build the design space (currency and unit checks) without solver or GA."""
        if self._network is None:
            return
        design = self._design_tab
        resizable = design.resizable_pipe_ids()
        catalogs = design.catalogs_for_pipes(resizable)
        assignments = design.effective_pipe_sets()
        forced = design.forced_entries()
        DesignSpace(
            self._network,
            next(iter(catalogs.values())),
            resizable,
            catalogs,
            {pipe_id: assignments[pipe_id] for pipe_id in (*resizable, *forced)},
            design.fixed_pipe_settings(),
            design.existing_pipe_set_names(),
            forced,
        )

    def _optimize(self) -> None:
        engine = self._optimize_tab._engine.currentData()
        if engine not in _OPTIMIZERS:
            self._warn("Select a supported optimization technique.")
            return
        try:
            settings = self._optimize_tab.settings()
        except ValueError as exc:
            self._warn(str(exc))
            return
        prepared = self._prepare()
        if prepared is None:
            return
        evaluator, space = prepared
        basis = self._network_tab.confirmed_basis()
        assert self._network is not None and self._units is not None
        options = self._network.options
        context = RunContext(
            model_name=str(self._network.source_path or "unsaved model"),
            flow_units=options.flow_units,
            headloss_formula=options.headloss_formula,
            units=self._units,
            roughness_unit=roughness_label(options.headloss_formula, options.flow_units),
            constraints=evaluator.constraints,
            demand_multiplier=evaluator.demand_multiplier,
            demand_basis=basis.mode.value if basis is not None else "unknown",
            space=space,
            dll_path=self._dll.text().strip(),
            ga_engine=settings.algorithm,
            implement_telescoping=settings.implement_telescoping,
        )
        self._last_run = None
        self._progress_history = []
        self._active_settings = settings
        self._active_run_context = context
        self._active_engine = settings.algorithm
        # Queued connections deliver worker results to the GUI thread safely.
        worker = OptimizationWorker(_OPTIMIZERS[settings.algorithm](evaluator, settings))
        worker.progress.connect(self._on_optimization_progress, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(self._on_optimized, Qt.ConnectionType.QueuedConnection)
        worker.failed.connect(self._on_optimize_failed, Qt.ConnectionType.QueuedConnection)
        self._optimize_tab.start_display()
        try:
            self._optimize_tab.set_best_save_enabled(
                self._run_history.best_cost(comparison_key(context)) is not None
                or comparison_key(context) in self._session_best
            )
        except (OSError, ValueError) as exc:
            self._warn(f"Could not read optimization history:\n{exc}\n{self._run_history.path}")
        self._optimize_tab.set_state(ready=True, running=True)
        self._design_tab.set_busy(True)
        self._launch(worker, "Optimizing…")

    def _stop_optimization(self) -> None:
        if isinstance(self._worker, OptimizationWorker):
            self._worker.request_stop()
            self._worker.set_paused(False)
            self._optimize_tab._pause.setEnabled(False)
            self.statusBar().showMessage("Stopping after the current generation…")

    def _toggle_optimization_pause(self) -> None:
        if not isinstance(self._worker, OptimizationWorker):
            return
        paused = not self._worker.paused
        self._worker.set_paused(paused)
        self._optimize_tab.set_paused(paused)
        self.statusBar().showMessage(
            "Pausing after the current generation…" if paused else "Resuming optimization…"
        )

    def _launch(self, worker: EvaluationWorker | OptimizationWorker, message: str) -> None:
        self._open.setEnabled(False)
        self.statusBar().showMessage(message)
        # Keep references until the thread finishes; both success and failure
        # request shutdown and lead to the same cleanup slot.
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._cleanup_thread)
        self._thread, self._worker = thread, worker
        thread.start()

    @Slot(object)
    def _on_optimization_progress(self, stats: GenerationStats) -> None:
        assert self._active_run_context is not None
        assert self._active_settings is not None
        if self._active_settings.algorithm == "S2OGA":
            self._progress_history.append(replace(stats, best_feasible=None))
        else:
            self._progress_history.append(stats)
        # Capture a feasible in-progress snapshot so it can be exported during a run.
        if stats.best_feasible is not None:
            settings = self._active_settings
            space = self._active_run_context.space
            gene_probability = settings.gene_mutation_probability
            if gene_probability is None:
                factor = 1.5 if settings.algorithm == "S2OGA" else 1.0
                gene_probability = min(1.0, factor / len(space.resizable_pipe_ids))
            snapshot = GaResult(
                settings, gene_probability, tuple(space.resizable_pipe_ids),
                stats.best_feasible, None, tuple(self._progress_history), stats.evaluations,
                "optimization in progress", warnings=stats.warnings,
            )
            self._last_run = (snapshot, self._active_run_context)
            self._optimize_tab.set_save_enabled(True)
        self._optimize_tab.add_progress(stats, self._active_run_context.space.catalog.currency)
        if isinstance(self._worker, OptimizationWorker) and self._worker.paused:
            self._optimize_tab.set_paused(True)

    @Slot(object)
    def _on_optimized(self, result: GaResult) -> None:
        context = self._active_run_context
        assert context is not None
        space = context.space
        self._last_run = (result, context)
        self._optimize_tab.set_save_enabled(True)
        text = format_ga_result(result, space, context.units, space.catalog.currency)
        text += f"\nOptimization technique: {context.ga_engine}"
        current = result.best_feasible.total_cost if result.best_feasible is not None else None
        current_text = f"{current:,.2f} {space.catalog.currency}" if current is not None else "No feasible design"
        previous_text = "Unavailable"
        try:
            # Only histories with equivalent physical inputs are cost-comparable.
            key = comparison_key(context)
            previous = self._run_history.best_cost(key)
            session_record = self._session_best.get(key)
            if session_record is not None:
                session_cost = session_record["outcome"]["total_cost"]
                previous = min(previous, session_cost) if previous is not None else session_cost
            previous_text = f"{previous:,.2f} {space.catalog.currency}" if previous is not None else "None"
            if result.best_feasible is not None:
                record = build_run_record(context, result, self._active_engine)
                if session_record is None or current < session_record["outcome"]["total_cost"]:
                    self._session_best[key] = record
                self._run_history.append(record)
            costs = [cost for cost in (previous, current) if cost is not None]
            lowest = (
                f"{min(costs):,.2f} {space.catalog.currency}" if costs else "none"
            )
            text += (
                f"\n\nLowest comparable cost including this run: {lowest}"
                f"\nRun history: {self._run_history.path}"
            )
        except (OSError, ValueError) as exc:
            text += "\n\nRun history unavailable; comparison and recording could not be completed."
            self._warn(f"Could not read or save optimization history:\n{exc}\n{self._run_history.path}")
        self._optimize_tab.show_costs(previous_text, current_text)
        self._optimize_tab.show_result(text)
        done = "Stopped by user." if result.cancelled else "Optimization finished."
        self._optimize_tab.finish_display(done)
        self.statusBar().showMessage(
            f"{done} " + ("Best feasible design found." if result.best_feasible else "No feasible design found.")
        )

    def _save_results(self) -> None:
        context = self._active_run_context or (self._last_run[1] if self._last_run else None)
        if context is None:
            return
        try:
            key = comparison_key(context)
            record = self._run_history.best_record(key)
        except (OSError, ValueError) as exc:
            self._warn(f"Could not read optimization history; the least-cost design is unknown:\n{exc}")
            return
        session_record = self._session_best.get(key)
        if session_record is not None and (
            record is None or session_record["outcome"]["total_cost"] < record["outcome"]["total_cost"]
        ):
            record = session_record
        current = self._last_run[0] if self._last_run else None
        if current is not None and current.best_feasible is not None and (
            record is None or current.best_feasible.total_cost < record["outcome"]["total_cost"]
        ):
            self._export_result(context, current)
        elif record is not None:
            self._export_result(context, record=record)
        else:
            self._warn("No comparable feasible design is available to save.")

    def _save_current_result(self) -> None:
        if self._last_run is not None:
            result, context = self._last_run
            self._export_result(context, result)

    def _export_result(
        self, context: RunContext, result: GaResult | None = None, record: dict | None = None
    ) -> None:
        stem = Path(context.model_name).stem or "design"
        best = result.best_feasible if result is not None else None
        if best is None and record is None:
            chosen, _ = QFileDialog.getSaveFileName(
                self, "Save run report", f"{stem}_report.txt", "Text (*.txt)"
            )
            if not chosen:
                return
            try:
                if context.space.network.source_path and Path(chosen).resolve() == context.space.network.source_path.resolve():
                    raise ValueError("Refusing to overwrite the source model with the report.")
                assert result is not None
                Path(chosen).write_text(build_run_report(context, result, None), encoding="utf-8")
            except (OSError, ValueError) as exc:
                self._warn(f"Could not save the report:\n{exc}")
                return
            self.statusBar().showMessage(f"Saved report {Path(chosen).name}.")
            return

        chosen, _ = QFileDialog.getSaveFileName(
            self, "Export feasible design (.inp)", f"{stem}_optimized.inp", "EPANET input (*.inp)"
        )
        if not chosen:
            return
        inp = Path(chosen)
        if not inp.suffix:
            inp = inp.with_suffix(".inp")
        if inp.suffix.lower() != ".inp":
            self._warn("The optimized design filename must have an .inp extension.")
            return
        report_path = inp.with_name(f"{inp.stem}_report.txt")
        source = context.space.network.source_path
        if source is not None and inp.resolve() == source.resolve():
            self._warn("Refusing to overwrite the source INP file.")
            return
        if source is not None and report_path.resolve() == source.resolve():
            self._warn("Refusing to overwrite the source model with the report.")
            return
        if report_path.resolve() == inp.resolve():
            self._warn("The design and report must be different files.")
            return
        if report_path.exists() and QMessageBox.question(
            self, "Replace report?", f"The report already exists:\n{report_path}\nReplace it?"
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            if record is not None:
                pipes = record["pipes"]
                pipe_settings = {
                    pipe["id"]: PipeSetting(pipe["diameter"], pipe["roughness"])
                    for pipe in pipes
                }
                if len(pipe_settings) != len(context.space.network.pipes) or set(pipe_settings) != {
                    pipe.id for pipe in context.space.network.pipes
                }:
                    raise ValueError("The history record does not contain all model pipes.")
                changed_ids = (
                    set(context.space.resizable_pipe_ids)
                    | set(context.space.fixed_pipe_settings)
                    | set(context.space.forced_entries)
                )
                settings = {pipe_id: pipe_settings[pipe_id] for pipe_id in changed_ids}
                report = record.get("report")
                if report is None:
                    summary = {key: value for key, value in record.items() if key != "model_source_inp"}
                    report = (
                        "EPANET-OPL HISTORICAL RUN SUMMARY\n"
                        "The full original report and convergence history were not stored for this run.\n"
                        + json.dumps(summary, indent=2, ensure_ascii=False)
                    )
                else:
                    if not isinstance(report, str):
                        raise ValueError("The history record contains an invalid report.")
                    report = report.replace(
                        "Exported design (.inp): not exported",
                        f"Exported design (.inp): {inp.resolve()}", 1,
                    )
            else:
                assert best is not None and result is not None
                settings = context.space.pipe_settings(best.choices)
                report = build_run_report(context, result, str(inp.resolve()))
            write_candidate_inp(context.space.network, settings, context.demand_multiplier, inp)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._warn(f"Could not export the design:\n{exc}")
            return
        try:
            report_path.write_text(report, encoding="utf-8")
        except OSError as exc:
            self._warn(f"The design was saved to {inp}, but the report could not be saved:\n{exc}")
            return
        self.statusBar().showMessage(f"Saved design {inp.name} and report {report_path.name}.")

    @Slot(str)
    def _on_optimize_failed(self, message: str) -> None:
        self._optimize_tab.show_result(f"Optimization failed: {message}")
        self._optimize_tab.finish_display("Failed.")
        self.statusBar().showMessage("Optimization failed.")

    @Slot()
    def _cleanup_thread(self) -> None:
        if self._thread is not None:
            self._thread.wait()
            self._thread.deleteLater()
        self._thread = self._worker = None
        self._active_run_context = None
        self._active_settings = None
        self._design_tab.set_busy(False)
        self._optimize_tab.set_state(ready=self._network is not None, running=False)
        self._open.setEnabled(True)

    def _warn(self, text: str) -> None:
        QMessageBox.warning(self, "EPANET-OPL", text)

    def _show_help(self) -> None:
        manual = Path(__file__).resolve().parents[1] / "epanet_opl_help.pdf"
        if not manual.is_file():
            self._warn(f"The user manual was not found:\n{manual}\nReinstall the application with its manual.")
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(manual))):
            self._warn(f"Could not open the user manual:\n{manual}\nCheck your PDF viewer association.")

    def _show_about(self) -> None:
        dialog = HelpDialog(self)
        dialog.exec()

    def _save_project_file(self) -> None:
        """Save project to .eopl file."""
        if self._network is None:
            self._warn("Load a network model first.")
            return
        
        path = self._current_project_path
        if path is None:
            path, _ = QFileDialog.getSaveFileName(
                self, "Save EPANET-OPL Project", "", f"EPANET-OPL Project (*{PROJECT_FILE_EXT})"
            )
            if not path:
                return
            path = Path(path)
        
        try:
            rows = self._design_tab.allocation_rows()
            # Project files reference inventory sets rather than embedding them.
            saved_design = self._catalog_tab.saved_catalogs()
            saved_existing = self._catalog_tab.saved_existing_pipe_sets()
            for row in rows:
                token = row.pipe_set
                if token.startswith("design:"):
                    name = token.removeprefix("design:")
                    if name not in saved_design or saved_design[name] != self._design_tab._pipe_sets.get(name):
                        raise ValueError(f"Save design pipe set {name!r} in the catalog before saving the project.")
                elif token.startswith("existing:"):
                    name = token.removeprefix("existing:")
                    if name not in saved_existing or saved_existing[name] != self._design_tab._existing_sets.get(name):
                        raise ValueError(f"Save existing pipe set {name!r} in the catalog before saving the project.")
            existing_diameters, forced_diameters = self._design_tab.project_diameters()
            project = ProjectData(
                network_file=str(self._network.source_path.resolve()) if self._network.source_path else "",
                allocation_rows=rows,
                existing_diameters=existing_diameters,
                forced_diameters=forced_diameters,
                min_pressure_text=self._design_tab._min_pressure.text(),
                max_velocity_text=self._design_tab._max_velocity.text(),
                demand_mode="peak_pattern" if self._network_tab._peak.isChecked() else "steady_state",
                confirming_pattern=self._network_tab._confirm.isChecked(),
            )
            save_project(path, project)
            self._current_project_path = path
            self.statusBar().showMessage(f"Project saved: {path.name}")
        except (OSError, ValueError) as exc:
            self._warn(f"Could not save project:\n{exc}")

    def _load_project_file(self) -> None:
        """Load project from .eopl file."""
        path, _ = QFileDialog.getOpenFileName(
            self, "Load EPANET-OPL Project", "", f"EPANET-OPL Project (*{PROJECT_FILE_EXT})"
        )
        if not path:
            return
        
        try:
            project = load_project(path)
            if project.network_file and Path(project.network_file).exists():
                network_path = project.network_file
            else:
                network_path, _ = QFileDialog.getOpenFileName(
                    self, f"Locate network file: {project.network_file}", "", "EPANET input (*.inp)"
                )
                if not network_path:
                    self._warn("Project file references a network that cannot be located.")
                    return
            # The design can only be restored after network-dependent widgets exist.
            if not self.load_model(network_path):
                return
            if project.allocation_rows is not None:
                self._design_tab.restore_project_design(
                    project.allocation_rows, project.existing_diameters, project.forced_diameters
                )
            self._design_tab._min_pressure.setText(project.min_pressure_text)
            self._design_tab._max_velocity.setText(project.max_velocity_text)
            if project.demand_mode == "peak_pattern":
                self._network_tab._peak.setChecked(True)
            else:
                self._network_tab._steady.setChecked(True)
            self._network_tab._confirm.setChecked(project.confirming_pattern)
            self._current_project_path = Path(path)
            self.statusBar().showMessage(f"Project loaded: {Path(path).name}")
            if project.allocation_rows is None:
                self._warn(
                    "This older project did not save pipe-set allocations, selected diameters, "
                    "or maximum velocity. Re-enter them and recheck minimum pressure; "
                    "older saves may have replaced an invalid or blank value with zero."
                )
        except (OSError, ValueError) as exc:
            self._warn(f"Could not load project:\n{exc}")

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._catalog_tab.maybe_save():
            event.ignore()
            return
        if self._thread is not None:
            self._stop_optimization()
            self._thread.quit()
            self._thread.wait()
        super().closeEvent(event)
