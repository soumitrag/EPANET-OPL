"""Run evaluation and optimization work outside the Qt GUI thread.

The workers emit progress, completion and failure signals for ``MainWindow``
to handle. ``OptimizationWorker`` uses a threading event for stop requests and
a condition variable for cooperative pause/resume at progress boundaries.
Exceptions are reported through the failure signal rather than lost in the
worker thread. Dependencies: PySide6, Python threading, core evaluation and
the shared optimizer interface.
"""

import threading

from PySide6.QtCore import QObject, Signal, Slot

from epanet_opl.core.evaluation import CandidateEvaluator
from epanet_opl.optimization.ga import _OptimizerBase


class EvaluationWorker(QObject):
    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, evaluator: CandidateEvaluator, choices: dict[str, int]) -> None:
        super().__init__()
        self._evaluator = evaluator
        self._choices = choices

    @Slot()
    def run(self) -> None:
        try:
            self.finished.emit(self._evaluator.evaluate(self._choices))
        except Exception as exc:  # noqa: BLE001 - report any failure to the UI instead of losing it in the thread
            self.failed.emit(f"{type(exc).__name__}: {exc}")


class OptimizationWorker(QObject):
    progress = Signal(object)
    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, optimizer: _OptimizerBase) -> None:
        super().__init__()
        self._optimizer = optimizer
        self._stop = threading.Event()
        self._pause_condition = threading.Condition()
        self._paused = False

    def request_stop(self) -> None:
        self._stop.set()
        # Wake a paused worker so a stop request can complete.
        with self._pause_condition:
            self._pause_condition.notify_all()

    @property
    def paused(self) -> bool:
        with self._pause_condition:
            return self._paused

    def set_paused(self, paused: bool) -> None:
        with self._pause_condition:
            self._paused = paused
            self._pause_condition.notify_all()

    def _on_progress(self, stats: object) -> None:
        self.progress.emit(stats)
        with self._pause_condition:
            # Recheck both conditions after every wake-up, including stop.
            while self._paused and not self._stop.is_set():
                self._pause_condition.wait()

    @Slot()
    def run(self) -> None:
        try:
            result = self._optimizer.run(self._on_progress, self._stop.is_set)
        except Exception as exc:  # noqa: BLE001 - report any failure to the UI instead of losing it in the thread
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        else:
            self.finished.emit(result)
