"""Implement pipe allocation, review and design-evaluation pages.

``DesignWidget`` owns the allocation rows, selected existing-pipe diameters,
forced New-pipe diameters and hydraulic-limit fields. It resolves rows through
the core allocation rules, refreshes the review tables and exposes inputs for
project persistence and design-space construction. Invalid allocations remain
visible with a validation message instead of becoming valid assignments.
Dependencies: PySide6, standard-library regex and core catalog, network,
allocation, design, evaluation and unit modules.
"""

import re

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProxyStyle,
    QPushButton,
    QRadioButton,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from epanet_opl.core.catalog import CatalogEntry, PipeCatalog
from epanet_opl.core.contracts import PipeSetting
from epanet_opl.core.design import DesignConstraints
from epanet_opl.core.evaluation import DesignEvaluation, EvaluationStatus
from epanet_opl.core.existing_pipe_sets import ExistingPipeSet
from epanet_opl.core.network import Network, PipeStatus
from epanet_opl.core.pipe_allocations import PipeSetAllocationRow, resolve_pipe_set_allocations
from epanet_opl.core.pipe_selection import parse_pipe_list
from epanet_opl.core.units import UnitLabels, catalog_roughness_for_model

_EXISTING_COLUMNS = ("", "Pipe Id", "Pipe Set", "Dia.")
_REVIEW_COLUMNS = (
    "Pipe Id", "Start", "End", "Length", "New/Existing", "Dia.", "Pipe Set",
    "Dia. Option", "Set Dia.", "Status",
)
_R_OPTION, _R_SET_DIA, _R_STATUS = 7, 8, 9


class _CenteredCheckStyle(QProxyStyle):
    def subElementRect(self, element, option, widget=None):
        rect = super().subElementRect(element, option, widget)
        if element == QStyle.SubElement.SE_ItemViewItemCheckIndicator:
            rect.moveCenter(option.rect.center())
        return rect


def _pipe_id_sort_key(pipe_id: str) -> tuple[tuple[tuple[int, str | int], ...], str, str]:
    parts = re.split(r"(\d+)", pipe_id.casefold())
    return (
        tuple((1, int(part)) if part.isdecimal() else (0, part) for part in parts),
        pipe_id.casefold(),
        pipe_id,
    )


def _format_pipe_ids(pipe_ids: list[str]) -> str:
    """Collapse consecutive numbered pipe IDs into ranges without hiding gaps."""
    if not pipe_ids:
        return ""
    parsed = [
        (pipe_id, re.fullmatch(r"(.*?)(\d+)", pipe_id))
        for pipe_id in sorted(pipe_ids, key=_pipe_id_sort_key)
    ]
    formatted: list[str] = []
    start = 0
    while start < len(parsed):
        first_id, first_match = parsed[start]
        if first_match is None:
            formatted.append(first_id)
            start += 1
            continue
        prefix, first_number = first_match.groups()
        end = start + 1
        previous_number = int(first_number)
        while end < len(parsed):
            _pipe_id, match = parsed[end]
            if (
                match is None
                or match.group(1).casefold() != prefix.casefold()
                or int(match.group(2)) != previous_number + 1
            ):
                break
            previous_number = int(match.group(2))
            end += 1
        if end - start > 1:
            formatted.append(f"{first_id}-{parsed[end - 1][0]}")
        else:
            formatted.append(first_id)
        start = end
    return ", ".join(formatted)


def format_evaluation(evaluation: DesignEvaluation, units: UnitLabels, currency: str) -> str:
    """Human-readable result; infeasible designs are never presented as acceptable."""
    labels = {
        EvaluationStatus.FEASIBLE: "FEASIBLE: all constraints satisfied",
        EvaluationStatus.CONSTRAINT_VIOLATION: "INFEASIBLE: constraints violated",
        EvaluationStatus.SOLVER_FAILED: "INFEASIBLE: hydraulic solution unusable",
    }
    lines = [labels[evaluation.status], f"Pipe cost of resized pipes: {evaluation.total_cost:,.2f} {currency}"]
    hyd = evaluation.hydraulics
    if evaluation.status is EvaluationStatus.SOLVER_FAILED:
        lines.append(f"Reason: {evaluation.message}")
    else:
        lines.append(f"Lowest pressure: {evaluation.min_pressure:.3f} {units.pressure} at {evaluation.min_pressure_node}")
        lines.append(f"Highest velocity: {evaluation.max_velocity:.3f} {units.velocity} in {evaluation.max_velocity_pipe}")
        lines.append(f"Total violation: {evaluation.violation:.3f} (pressure shortfall + velocity excess)")
        for node, amount in evaluation.pressure_shortfalls.items():
            lines.append(f"  Pressure shortfall at {node}: {amount:.3f} {units.pressure}")
        for pipe, amount in evaluation.velocity_excesses.items():
            lines.append(f"  Velocity excess in {pipe}: {amount:.3f} {units.velocity}")
    for warning in hyd.warnings:
        lines.append(f"Solver warning: {warning}")
    if evaluation.status is not EvaluationStatus.SOLVER_FAILED:
        lines.append("")
        lines.append(f"Junction pressures ({units.pressure}):")
        lines.extend(f"  {node}: {value:.3f}" for node, value in hyd.node_pressures.items())
        lines.append(f"Pipe velocities ({units.velocity}):")
        lines.extend(f"  {pipe}: {value:.3f}" for pipe, value in hyd.pipe_velocities.items())
    return "\n".join(lines)


class DesignWidget(QWidget):
    evaluate_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._network: Network | None = None
        self._units: UnitLabels | None = None
        self._catalog: PipeCatalog | None = None
        self._pipe_sets: dict[str, PipeCatalog] = {}
        self._existing_sets: dict[str, ExistingPipeSet] = {}
        self._effective_pipe_sets: dict[str, str] = {}
        self._existing_dias: dict[str, float] = {}
        self._forced_dias: dict[str, float] = {}
        self._restoring_project = False
        self._catalog_problem = ""
        self._table = QTableWidget(0, len(_REVIEW_COLUMNS))
        self._table.setHorizontalHeaderLabels(list(_REVIEW_COLUMNS))
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._size_review_columns()
        self._totals = QLabel()
        self._totals.setStyleSheet("font-weight: bold;")
        review_box = QGroupBox("Network pipes for review")
        review_layout = QVBoxLayout(review_box)
        review_layout.addWidget(QLabel(
            "Populated from the Pipe set allocation tab. Mark Dia. Option on a New pipe to force "
            "a diameter from its pipe set; forced pipes are costed but not optimized."
        ))
        review_layout.addWidget(self._table)
        review_layout.addWidget(self._totals)

        self._existing_table = QTableWidget(0, len(_EXISTING_COLUMNS))
        self._existing_table.setHorizontalHeaderLabels(list(_EXISTING_COLUMNS))
        self._existing_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._existing_table.horizontalHeader().setStretchLastSection(True)
        existing_box = QGroupBox("Existing Pipes")
        existing_layout = QVBoxLayout(existing_box)
        existing_layout.addWidget(QLabel(
            "Pipes allocated to Existing set(s) appear here. Select the diameter of each existing pipe; "
            "roughness comes from the Existing set. Diameters specified in the network file are ignored."
        ))
        existing_layout.addWidget(self._existing_table)

        self._alloc_table = QTableWidget(0, 5)
        self._alloc_style = _CenteredCheckStyle()
        self._alloc_style.setParent(self._alloc_table)
        self._alloc_table.setStyle(self._alloc_style)
        self._alloc_table.setHorizontalHeaderLabels(
            ["Pipe IDs", "Pipe Set", "Default", "Existing", "No. of pipes"]
        )
        self._alloc_table.horizontalHeader().setStretchLastSection(False)
        self._alloc_table.setColumnWidth(0, 300)
        self._alloc_table.setColumnWidth(1, 220)
        self._alloc_table.setColumnWidth(2, 90)
        self._alloc_table.setColumnWidth(3, 90)
        self._alloc_table.setColumnWidth(4, 100)
        self._alloc_status = QLabel()
        self._alloc_status.setWordWrap(True)
        self._catalog_status = QLabel()
        self._catalog_status.setWordWrap(True)
        add_allocation = QPushButton("Add pipe-set allocation")
        remove_allocation = QPushButton("Remove selected allocation")
        add_allocation.clicked.connect(self._add_allocation_row)
        remove_allocation.clicked.connect(self._remove_allocation_rows)
        allocation_buttons = QHBoxLayout()
        allocation_buttons.addWidget(add_allocation)
        allocation_buttons.addWidget(remove_allocation)
        allocation_buttons.addStretch()
        allocation_box = QGroupBox("Pipe set allocation")
        allocation_layout = QVBoxLayout(allocation_box)
        allocation_layout.addWidget(QLabel(
            "The default set applies to all pipes not listed in another row. "
            "Use IDs, ranges, or both, for example P1, P5-P8."
        ))
        allocation_layout.addWidget(self._alloc_table)
        allocation_layout.addLayout(allocation_buttons)
        allocation_layout.addWidget(self._catalog_status)
        allocation_layout.addWidget(self._alloc_status)

        self._alloc_table.itemChanged.connect(self._on_allocation_item_changed)

        self._min_pressure = QLineEdit()
        self._min_pressure.setPlaceholderText("required")
        self._max_velocity = QLineEdit()
        self._max_velocity.setPlaceholderText("optional")
        self._pressure_label = QLabel("Minimum pressure at every junction:")
        self._velocity_label = QLabel("Maximum pipe velocity:")
        limits = QGroupBox("Hydraulic limits (model units; no defaults are assumed)")
        form = QFormLayout(limits)
        form.addRow(self._pressure_label, self._min_pressure)
        form.addRow(self._velocity_label, self._max_velocity)

        self._notice = QLabel()
        self._notice.setWordWrap(True)
        self._evaluate = QPushButton("Evaluate inputs")
        self._evaluate.clicked.connect(self.evaluate_requested)
        self._result = QPlainTextEdit()
        self._result.setReadOnly(True)

        self.allocation_page = QWidget()
        allocation_page_layout = QVBoxLayout(self.allocation_page)
        allocation_page_layout.addWidget(allocation_box, 3)
        allocation_page_layout.addWidget(existing_box, 2)
        self.review_page = QWidget()
        QVBoxLayout(self.review_page).addWidget(review_box)
        self.evaluation_page = QWidget()
        evaluation_layout = QVBoxLayout(self.evaluation_page)
        evaluation_layout.addWidget(limits)
        evaluation_layout.addWidget(self._notice)
        evaluation_box = QGroupBox("Evaluation")
        evaluation_box_layout = QVBoxLayout(evaluation_box)
        evaluation_box_layout.addWidget(QLabel(
            "Checks the entries made on the earlier tabs against the network data. "
            "It does not run the optimizer or calculate costs."
        ))
        evaluation_box_layout.addWidget(self._evaluate)
        evaluation_box_layout.addWidget(self._result, 1)
        evaluation_layout.addWidget(evaluation_box, 1)
        self.set_busy(False)

    def set_network(self, network: Network | None, units: UnitLabels | None) -> None:
        self._network = network
        self._units = units
        self._table.setRowCount(0)
        self._existing_table.setRowCount(0)
        self._result.clear()
        self._effective_pipe_sets.clear()
        self._existing_dias.clear()
        self._forced_dias.clear()
        self._reset_allocation_table()
        if network is None or units is None:
            self._evaluate.setEnabled(False)
            self._totals.setText("")
            return
        self._pressure_label.setText(f"Minimum pressure at every junction ({units.pressure}):")
        self._velocity_label.setText(f"Maximum pipe velocity ({units.velocity}):")
        self._update_allocations()
        self._evaluate.setEnabled(True)

    def set_catalog(self, catalog: PipeCatalog | None, problem: str = "") -> None:
        self._catalog = catalog
        self.set_catalog_problem(problem)
        self.set_pipe_sets({"Catalog": catalog} if catalog is not None else {}, {}, "Catalog")

    def set_catalog_problem(self, problem: str) -> None:
        self._catalog_problem = problem
        message = f"Catalog problem: {problem}" if problem else ""
        self._notice.setText(message)
        self._catalog_status.setText(message)

    @property
    def catalog_problem(self) -> str:
        return self._catalog_problem

    def set_pipe_sets(
        self,
        pipe_sets: dict[str, PipeCatalog],
        existing_sets: dict[str, ExistingPipeSet] | None = None,
        preferred_default: str | None = None,
        *,
        preserve_missing: bool = False,
    ) -> None:
        """Set the available design pipe sets and keep the allocation rows in sync."""
        self._pipe_sets = dict(pipe_sets)
        self._existing_sets = dict(existing_sets or {})
        self._catalog = next(iter(self._pipe_sets.values()), None)
        options = [
            (f"design:{name}", f"Design: {name}") for name in sorted(self._pipe_sets, key=str.casefold)
        ] + [
            (f"existing:{name}", f"Existing: {name}")
            for name in sorted(self._existing_sets, key=str.casefold)
        ]
        for row in range(self._alloc_table.rowCount()):
            combo = self._alloc_table.cellWidget(row, 1)
            if not isinstance(combo, QComboBox):
                continue
            previous = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            for token, label in options:
                combo.addItem(label, token)
            chosen = previous if any(token == previous for token, _label in options) else ""
            if row == 0 and not chosen and not preserve_missing:
                preferred_token = f"design:{preferred_default}" if preferred_default else ""
                chosen = preferred_token if any(
                    token == preferred_token for token, _label in options
                ) else (options[0][0] if options else "")
            if chosen:
                combo.setCurrentIndex(combo.findData(chosen))
            elif previous:
                combo.addItem(f"{previous} (unavailable)", previous)
                combo.setCurrentIndex(combo.count() - 1)
            else:
                combo.setCurrentIndex(-1)
            combo.blockSignals(False)
        self._update_allocations()

    def _reset_allocation_table(self) -> None:
        self._alloc_table.setRowCount(0)
        self._add_allocation_row(default=True)

    def _add_allocation_row(self, *, default: bool = False) -> None:
        row = self._alloc_table.rowCount()
        self._alloc_table.insertRow(row)
        pipe_ids = QTableWidgetItem("")
        pipe_ids.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        if default:
            pipe_ids.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        self._alloc_table.setItem(row, 0, pipe_ids)

        pipe_set = QComboBox()
        options = [
            (f"design:{name}", f"Design: {name}") for name in sorted(self._pipe_sets, key=str.casefold)
        ] + [
            (f"existing:{name}", f"Existing: {name}")
            for name in sorted(self._existing_sets, key=str.casefold)
        ]
        for token, label in options:
            pipe_set.addItem(label, token)
        if row == 0 and options:
            pipe_set.setCurrentIndex(0)
        pipe_set.currentIndexChanged.connect(
            lambda _index, allocation_row=row: self._on_pipe_set_changed(allocation_row)
        )
        pipe_set.currentTextChanged.connect(self._update_allocations)
        self._alloc_table.setCellWidget(row, 1, pipe_set)

        default_item = QTableWidgetItem()
        default_item.setFlags(
            Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable
        )
        default_item.setCheckState(Qt.CheckState.Checked if default else Qt.CheckState.Unchecked)
        default_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self._alloc_table.setItem(row, 2, default_item)
        existing_item = QTableWidgetItem()
        existing_item.setFlags(
            Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable
        )
        existing_item.setCheckState(Qt.CheckState.Unchecked)
        existing_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self._alloc_table.setItem(row, 3, existing_item)
        pipe_count = QTableWidgetItem("0")
        pipe_count.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        pipe_count.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self._alloc_table.setItem(row, 4, pipe_count)
        self._update_allocations()

    def _remove_allocation_rows(self) -> None:
        rows = sorted({index.row() for index in self._alloc_table.selectedIndexes()}, reverse=True)
        # Remove from the bottom upward so earlier row indexes remain valid.
        for row in rows:
            self._alloc_table.removeRow(row)
        if not self._alloc_table.rowCount():
            self._add_allocation_row(default=True)
        else:
            self._update_allocations()

    def _on_allocation_item_changed(self, item: QTableWidgetItem) -> None:
        if self._restoring_project:
            return
        if item.column() == 2 and item.checkState() == Qt.CheckState.Checked:
            self._alloc_table.blockSignals(True)
            for row in range(self._alloc_table.rowCount()):
                default_item = self._alloc_table.item(row, 2)
                pipe_ids = self._alloc_table.item(row, 0)
                if default_item is None or pipe_ids is None:
                    continue
                is_default = row == item.row()
                if not is_default:
                    default_item.setCheckState(Qt.CheckState.Unchecked)
                if is_default:
                    pipe_ids.setText("")
                    pipe_ids.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                else:
                    pipe_ids.setFlags(
                        Qt.ItemFlag.ItemIsEnabled
                        | Qt.ItemFlag.ItemIsSelectable
                        | Qt.ItemFlag.ItemIsEditable
                    )
            self._alloc_table.blockSignals(False)
        elif item.column() == 3:
            combo = self._alloc_table.cellWidget(item.row(), 1)
            if isinstance(combo, QComboBox):
                is_existing = item.checkState() == Qt.CheckState.Checked
                current = str(combo.currentData() or "")
                if current and current.startswith("existing:") != is_existing:
                    combo.setCurrentIndex(-1)
        elif item.column() == 2 and item.checkState() == Qt.CheckState.Unchecked:
            pipe_ids = self._alloc_table.item(item.row(), 0)
            if pipe_ids is not None:
                pipe_ids.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                    | Qt.ItemFlag.ItemIsEditable
                )
        self._update_allocations()

    def _on_pipe_set_changed(self, row: int) -> None:
        combo = self._alloc_table.cellWidget(row, 1)
        existing_item = self._alloc_table.item(row, 3)
        if not isinstance(combo, QComboBox) or existing_item is None:
            return
        token = str(combo.currentData() or "")
        if not token:
            return
        is_existing = token.startswith("existing:")
        if existing_item.checkState() != (
            Qt.CheckState.Checked if is_existing else Qt.CheckState.Unchecked
        ):
            existing_item.setCheckState(
                Qt.CheckState.Checked if is_existing else Qt.CheckState.Unchecked
            )

    def _allocation_rows(self) -> tuple[PipeSetAllocationRow, ...]:
        rows: list[PipeSetAllocationRow] = []
        for row in range(self._alloc_table.rowCount()):
            ids_item = self._alloc_table.item(row, 0)
            default_item = self._alloc_table.item(row, 2)
            existing_item = self._alloc_table.item(row, 3)
            combo = self._alloc_table.cellWidget(row, 1)
            is_default = default_item is not None and default_item.checkState() == Qt.CheckState.Checked
            rows.append(
                PipeSetAllocationRow(
                    "" if is_default else ids_item.text() if ids_item is not None else "",
                    str(combo.currentData() or "") if isinstance(combo, QComboBox) else "",
                    is_default,
                    existing_item is not None
                    and existing_item.checkState() == Qt.CheckState.Checked,
                )
            )
        return tuple(rows)

    def allocation_rows(self) -> tuple[PipeSetAllocationRow, ...]:
        """Current user-entered allocation rows, for project persistence."""
        return self._allocation_rows()

    def project_diameters(self) -> tuple[dict[str, float], dict[str, float]]:
        return dict(self._existing_dias), dict(self._forced_dias)

    def restore_project_design(
        self,
        rows: tuple[PipeSetAllocationRow, ...],
        existing_diameters: dict[str, float],
        forced_diameters: dict[str, float],
    ) -> None:
        if self._network is None:
            raise ValueError("A network must be loaded before restoring the design.")
        # Reject unavailable named sets before rebuilding the table, so saved
        # diameter choices are not silently replaced by another catalog.
        for row in rows:
            if row.pipe_set.startswith("design:") and self._design_catalog(row.pipe_set) is None:
                raise ValueError(f"Saved pipe set {row.pipe_set!r} is unavailable in the catalog.")
            if row.pipe_set.startswith("existing:") and self._existing_set(row.pipe_set) is None:
                raise ValueError(f"Saved pipe set {row.pipe_set!r} is unavailable in the catalog.")
        known_pipes = {pipe.id: pipe for pipe in self._network.pipes}
        unknown = (existing_diameters.keys() | forced_diameters.keys()) - known_pipes.keys()
        if unknown:
            raise ValueError(f"Saved diameter selections refer to unknown pipes: {', '.join(sorted(unknown))}")
        try:
            assignments = resolve_pipe_set_allocations(
                known_pipes,
                rows,
                [*(f"design:{name}" for name in self._pipe_sets),
                 *(f"existing:{name}" for name in self._existing_sets)],
            )
        except ValueError:
            # Invalid draft rows are restored and shown with their normal error.
            assignments = None
        if assignments is not None:
            for pipe_id, diameter in existing_diameters.items():
                pipe_set = self._existing_set(assignments[pipe_id])
                if pipe_set is None or not any(e.diameter == diameter for e in pipe_set.entries):
                    raise ValueError(f"Saved diameter for existing pipe {pipe_id} is unavailable.")
            for pipe_id, diameter in forced_diameters.items():
                catalog = self._design_catalog(assignments[pipe_id])
                if (
                    catalog is None
                    or known_pipes[pipe_id].status is not PipeStatus.OPEN
                    or not any(e.diameter == diameter for e in catalog.entries)
                ):
                    raise ValueError(f"Saved diameter for pipe {pipe_id} is unavailable.")

        # Suppress intermediate table callbacks until the complete saved state exists.
        self._restoring_project = True
        try:
            self._alloc_table.setRowCount(0)
            for row_number, row in enumerate(rows):
                self._add_allocation_row(default=row.is_default)
                ids = self._alloc_table.item(row_number, 0)
                ids.setText(row.pipe_ids)
                combo = self._alloc_table.cellWidget(row_number, 1)
                combo.blockSignals(True)
                index = combo.findData(row.pipe_set) if row.pipe_set else -1
                if row.pipe_set and index < 0:
                    combo.addItem(f"{row.pipe_set} (unavailable)", row.pipe_set)
                    index = combo.count() - 1
                combo.setCurrentIndex(index)
                combo.blockSignals(False)
                self._alloc_table.item(row_number, 3).setCheckState(
                    Qt.CheckState.Checked if row.is_existing else Qt.CheckState.Unchecked
                )
            self._existing_dias = dict(existing_diameters)
            self._forced_dias = dict(forced_diameters)
        finally:
            self._restoring_project = False
        self._update_allocations()

    def effective_pipe_sets(self) -> dict[str, str]:
        """Resolved set name for every pipe; raises ValueError for invalid allocations."""
        if self._network is None:
            return {}
        return resolve_pipe_set_allocations(
            [pipe.id for pipe in self._network.pipes],
            self._allocation_rows(),
            [*(f"design:{name}" for name in self._pipe_sets), *(f"existing:{name}" for name in self._existing_sets)],
        )

    def _update_allocations(self, *_args: str) -> None:
        if self._network is None or self._restoring_project:
            return
        self._update_allocation_pipe_ids_and_counts()
        try:
            assignments = self.effective_pipe_sets()
        except ValueError as exc:
            self._effective_pipe_sets = {}
            self._alloc_status.setStyleSheet("color: #b00020;")
            self._alloc_status.setText(f"Fix pipe set allocations: {exc}")
            # Keep user selections while an incomplete row is being edited.
            self._refresh_pipe_options({}, preserve_selections=True)
            return
        self._effective_pipe_sets = assignments
        self._alloc_status.setStyleSheet("")
        self._alloc_status.clear()
        self._refresh_pipe_options(assignments, preserve_selections=bool(self._catalog_problem))

    def _update_allocation_pipe_ids_and_counts(self) -> None:
        if self._network is None:
            return
        known_pipe_ids = [pipe.id for pipe in self._network.pipes]
        known_pipe_id_set = set(known_pipe_ids)
        default_row: int | None = None
        explicitly_assigned: set[str] = set()
        row_pipe_ids: dict[int, set[str]] = {}
        for row in range(self._alloc_table.rowCount()):
            ids_item = self._alloc_table.item(row, 0)
            default_item = self._alloc_table.item(row, 2)
            if ids_item is None:
                continue
            is_default = default_item is not None and default_item.checkState() == Qt.CheckState.Checked
            if is_default:
                default_row = row
            if is_default:
                continue
            selected = parse_pipe_list(ids_item.text(), known_pipe_ids).pipe_ids
            row_pipe_ids[row] = set(selected)
            explicitly_assigned.update(selected)

        # The default's displayed IDs are derived from the explicit rows,
        # rather than stored as an explicit assignment.
        updates: list[tuple[int, str, int]] = []
        for row in range(self._alloc_table.rowCount()):
            default_item = self._alloc_table.item(row, 2)
            is_default = default_item is not None and default_item.checkState() == Qt.CheckState.Checked
            if is_default:
                remaining = [pipe_id for pipe_id in known_pipe_ids if pipe_id not in explicitly_assigned]
                updates.append((row, _format_pipe_ids(remaining), len(remaining)))
            else:
                assigned = row_pipe_ids.get(row, set()) & known_pipe_id_set
                updates.append((row, _format_pipe_ids(
                    [pipe_id for pipe_id in known_pipe_ids if pipe_id in assigned]
                ), len(assigned)))

        # Computed IDs/counts must not recursively trigger allocation updates.
        self._alloc_table.blockSignals(True)
        for row, pipe_id_text, count in updates:
            ids_item = self._alloc_table.item(row, 0)
            count_item = self._alloc_table.item(row, 4)
            if ids_item is not None and row == default_row:
                ids_item.setText(pipe_id_text)
            if count_item is not None:
                count_item.setText(str(count))
        self._alloc_table.blockSignals(False)

    def _refresh_pipe_options(
        self, assignments: dict[str, str], *, preserve_selections: bool = False
    ) -> None:
        if self._network is None:
            return
        # Both views must be based on the same effective assignment mapping.
        self._refresh_existing_table(assignments, preserve_selections=preserve_selections)
        self._refresh_review_table(assignments, preserve_selections=preserve_selections)

    def _refresh_existing_table(
        self, assignments: dict[str, str], *, preserve_selections: bool = False
    ) -> None:
        if self._network is None:
            return
        rows = [
            (pipe.id, token, existing)
            for pipe in sorted(self._network.pipes, key=lambda pipe: _pipe_id_sort_key(pipe.id))
            if (token := assignments.get(pipe.id, ""))
            and (existing := self._existing_set(token)) is not None
        ]
        if not preserve_selections:
            self._existing_dias = {
                pipe_id: dia for pipe_id, dia in self._existing_dias.items()
                if any(pid == pipe_id for pid, _t, _e in rows)
            }
        self._existing_table.setRowCount(len(rows))
        for row, (pipe_id, token, existing) in enumerate(rows):
            for column, text in enumerate((str(row + 1), pipe_id, self._set_label(token))):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._existing_table.setItem(row, column, item)
            combo = QComboBox()
            combo.addItem("Select dia.", None)
            for entry in existing.entries:
                combo.addItem(f"{entry.diameter:g}", entry.diameter)
            chosen = self._existing_dias.get(pipe_id)
            index = combo.findData(chosen) if chosen is not None else 0
            if chosen is not None and index < 0 and not preserve_selections:
                del self._existing_dias[pipe_id]
                index = 0
            combo.setCurrentIndex(index)
            # Capture this row's pipe ID and combo, not the loop's final values.
            combo.currentIndexChanged.connect(
                lambda _i, pid=pipe_id, box=combo: self._on_existing_dia_changed(pid, box)
            )
            self._existing_table.setCellWidget(row, 3, combo)

    def _on_existing_dia_changed(self, pipe_id: str, combo: QComboBox) -> None:
        diameter = combo.currentData()
        if diameter is None:
            self._existing_dias.pop(pipe_id, None)
        else:
            self._existing_dias[pipe_id] = float(diameter)
        self._refresh_review_table(
            self._effective_pipe_sets, preserve_selections=bool(self._catalog_problem)
        )

    def _refresh_review_table(
        self, assignments: dict[str, str], *, preserve_selections: bool = False
    ) -> None:
        if self._network is None or self._units is None:
            return
        units = self._units
        pipes = sorted(self._network.pipes, key=lambda pipe: _pipe_id_sort_key(pipe.id))
        self._table.setRowCount(len(pipes))
        for row, pipe in enumerate(pipes):
            token = assignments.get(pipe.id, "")
            existing = self._existing_set(token)
            catalog = self._design_catalog(token)
            is_open = pipe.status is PipeStatus.OPEN
            kind = "E" if existing is not None else "N" if catalog is not None else "-"
            dia = ""
            if existing is not None and pipe.id in self._existing_dias:
                dia = f"{self._existing_dias[pipe.id]:g} {units.diameter}"
            values = (
                pipe.id, pipe.start_node, pipe.end_node,
                f"{pipe.length:g} {units.length}", kind, dia,
                self._set_label(token) if token else "Invalid allocation",
            )
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._table.setItem(row, column, item)
            self._table.removeCellWidget(row, _R_OPTION)
            self._table.removeCellWidget(row, _R_SET_DIA)
            status = QTableWidgetItem("Open" if is_open else "Closed")
            status.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._table.setItem(row, _R_STATUS, status)
            # Only open New pipes can expose a forced-diameter control.
            if catalog is None or not is_open:
                if not preserve_selections:
                    self._forced_dias.pop(pipe.id, None)
                continue
            radio = QRadioButton()
            combo = QComboBox()
            for entry in catalog.entries:
                combo.addItem(f"{entry.label} @ {catalog.display_cost(entry):g}/{catalog.cost_unit}", entry.diameter)
            forced = self._forced_dias.get(pipe.id)
            index = combo.findData(forced) if forced is not None else 0
            if forced is not None and index < 0 and not preserve_selections:
                index = 0
                self._forced_dias[pipe.id] = float(combo.itemData(0))
            combo.setCurrentIndex(index)
            radio.setChecked(forced is not None)
            combo.setEnabled(forced is not None)
            radio.toggled.connect(
                lambda on, pid=pipe.id, box=combo: self._on_forced_toggled(pid, box, on)
            )
            combo.currentIndexChanged.connect(
                lambda _i, pid=pipe.id, box=combo: self._on_forced_dia_changed(pid, box)
            )
            holder = QWidget()
            holder_layout = QHBoxLayout(holder)
            holder_layout.setContentsMargins(0, 0, 0, 0)
            holder_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            holder_layout.addWidget(radio)
            self._table.setCellWidget(row, _R_OPTION, holder)
            self._table.setCellWidget(row, _R_SET_DIA, combo)
        self._size_review_columns()
        self._update_totals(assignments)

    def _size_review_columns(self) -> None:
        self._table.resizeColumnsToContents()
        metrics = self._table.fontMetrics()
        examples = {
            0: ("P9999", "J9999"),
            1: ("P9999", "J9999"),
            2: ("P9999", "J9999"),
            3: ("9999.50 m",),
            5: ("1000 mm",),
            _R_STATUS: ("Closed",),
        }
        for column, values in examples.items():
            width = max(metrics.horizontalAdvance(value) for value in values) + 16
            self._table.setColumnWidth(column, max(self._table.columnWidth(column), width))
        header = self._table.verticalHeader()
        header.setMinimumWidth(header.fontMetrics().horizontalAdvance("9999") + 16)

    def _on_forced_toggled(self, pipe_id: str, combo: QComboBox, on: bool) -> None:
        combo.setEnabled(on)
        if on and combo.currentData() is not None:
            self._forced_dias[pipe_id] = float(combo.currentData())
        else:
            self._forced_dias.pop(pipe_id, None)
        self._update_totals(self._effective_pipe_sets)

    def _on_forced_dia_changed(self, pipe_id: str, combo: QComboBox) -> None:
        if pipe_id in self._forced_dias and combo.currentData() is not None:
            self._forced_dias[pipe_id] = float(combo.currentData())

    def _update_totals(self, assignments: dict[str, str]) -> None:
        if self._network is None:
            return
        total = len(self._network.pipes)
        existing = sum(1 for token in assignments.values() if self._existing_set(token) is not None)
        new = sum(1 for token in assignments.values() if self._design_catalog(token) is not None)
        forced = sum(1 for pipe_id in self._forced_dias if pipe_id in assignments)
        self._totals.setText(
            f"Total pipes: {total}    New pipes: {new}    Existing pipes: {existing}"
            f"    Set Dia. pipes: {forced}"
        )

    def _design_catalog(self, token: str) -> PipeCatalog | None:
        if token.startswith("design:"):
            return self._pipe_sets.get(token.removeprefix("design:"))
        return None

    def _existing_set(self, token: str) -> ExistingPipeSet | None:
        if token.startswith("existing:"):
            return self._existing_sets.get(token.removeprefix("existing:"))
        return None

    @staticmethod
    def _set_label(token: str) -> str:
        if token.startswith("design:"):
            return f"Design: {token.removeprefix('design:')}"
        if token.startswith("existing:"):
            return f"Existing: {token.removeprefix('existing:')}"
        return token

    def catalogs_for_pipes(self, pipe_ids: list[str]) -> dict[str, PipeCatalog]:
        """Catalog to use for each selected, optimizable pipe."""
        assignments = self.effective_pipe_sets()
        result: dict[str, PipeCatalog] = {}
        fixed: list[str] = []
        for pipe_id in pipe_ids:
            token = assignments[pipe_id]
            catalog = self._design_catalog(token)
            if catalog is None:
                fixed.append(pipe_id)
            else:
                result[pipe_id] = catalog
        if fixed:
            raise ValueError(
                "existing pipes cannot be included in the optimization chromosome: "
                + ", ".join(fixed)
            )
        return result

    def fixed_pipe_settings(self) -> dict[str, PipeSetting]:
        """Existing pipes: the diameter the user selected and the set's roughness."""
        if self._network is None:
            raise ValueError("No network is loaded.")
        assignments = self.effective_pipe_sets()
        result: dict[str, PipeSetting] = {}
        for pipe_id, token in assignments.items():
            pipe_set = self._existing_set(token)
            if pipe_set is None:
                continue
            diameter = self._existing_dias.get(pipe_id)
            if diameter is None:
                raise ValueError(f"Select the diameter of existing pipe {pipe_id} on the Pipe set allocation tab.")
            entry = next(e for e in pipe_set.entries if e.diameter == diameter)
            result[pipe_id] = PipeSetting(
                entry.diameter,
                catalog_roughness_for_model(
                    entry.roughness, pipe_set.roughness_formula, self._network.options.flow_units
                ),
            )
        return result

    def forced_entries(self) -> dict[str, CatalogEntry]:
        """New pipes whose diameter the user forced on the Review Pipes tab."""
        assignments = self.effective_pipe_sets()
        result: dict[str, CatalogEntry] = {}
        for pipe_id, diameter in self._forced_dias.items():
            catalog = self._design_catalog(assignments.get(pipe_id, ""))
            if catalog is None:
                continue
            result[pipe_id] = next(e for e in catalog.entries if e.diameter == diameter)
        return result

    def existing_pipe_set_names(self) -> dict[str, str]:
        assignments = self.effective_pipe_sets()
        return {
            pipe_id: pipe_set.name
            for pipe_id, token in assignments.items()
            if (pipe_set := self._existing_set(token)) is not None
        }

    def resizable_pipe_ids(self) -> list[str]:
        """Open New pipes without a forced diameter; these are optimized."""
        if self._network is None:
            return []
        try:
            assignments = self.effective_pipe_sets()
        except ValueError:
            return []
        return [
            pipe.id
            for pipe in self._network.pipes
            if pipe.status is PipeStatus.OPEN
            and self._design_catalog(assignments.get(pipe.id, "")) is not None
            and pipe.id not in self._forced_dias
        ]

    def evaluation_problems(self) -> list[str]:
        """Entry mismatches against the network data; no hydraulics, GA or cost."""
        if self._network is None:
            return ["No network is loaded."]
        if self._catalog_problem:
            return [f"Catalog problem: {self._catalog_problem}"]
        problems: list[str] = []
        try:
            assignments = self.effective_pipe_sets()
        except ValueError as exc:
            return [f"Pipe set allocation: {exc}"]
        if not self._pipe_sets and not self._existing_sets:
            problems.append("No pipe set is available. Define one on the Pipe catalog tab.")
        for pipe_id, token in assignments.items():
            if self._existing_set(token) is not None and pipe_id not in self._existing_dias:
                problems.append(f"Existing pipe {pipe_id} has no diameter selected.")
        model_unit = self._units.diameter if self._units is not None else ""
        for token in sorted(set(assignments.values())):
            pipe_set = self._existing_set(token) or self._design_catalog(token)
            unit = getattr(pipe_set, "diameter_unit", "")
            if pipe_set is not None and not unit:
                problems.append(
                    f"{self._set_label(token)} has no recorded diameter unit; "
                    "recreate or import it with mm or in specified."
                )
            elif unit and model_unit and unit != model_unit:
                problems.append(
                    f"{self._set_label(token)} uses diameters in {unit}; the model uses {model_unit}."
                )
            if pipe_set is not None and pipe_set.roughness_formula != self._network.options.headloss_formula:
                problems.append(
                    f"{self._set_label(token)} uses {pipe_set.roughness_formula} roughness; "
                    f"the model uses {self._network.options.headloss_formula}."
                )
            if isinstance(pipe_set, PipeCatalog) and self._units is not None:
                if pipe_set.cost_unit != self._units.length:
                    problems.append(
                        f"{self._set_label(token)} uses cost per {pipe_set.cost_unit}; "
                        f"the model requires cost per {self._units.length}."
                    )
                if self._units.length == "ft" and pipe_set.currency.strip().upper() != "USD":
                    problems.append(f"{self._set_label(token)} must use USD for a US model.")
        if not self.resizable_pipe_ids():
            problems.append("There are no open New pipes left to optimize.")
        return problems

    def evaluation_summary(self) -> str:
        assignments = self._effective_pipe_sets
        existing = sum(1 for token in assignments.values() if self._existing_set(token) is not None)
        new = sum(1 for token in assignments.values() if self._design_catalog(token) is not None)
        return (
            f"Pipes in network: {len(assignments)}; New: {new}; Existing: {existing}; "
            f"Set Dia.: {len(self._forced_dias)}; to be optimized: {len(self.resizable_pipe_ids())}."
        )

    def constraints(self) -> DesignConstraints:
        """Raises ValueError with a user-facing message for missing or invalid limits."""
        try:
            minimum = float(self._min_pressure.text())
        except ValueError:
            raise ValueError("Enter the minimum pressure as a number.") from None
        velocity_text = self._max_velocity.text().strip()
        try:
            maximum = float(velocity_text) if velocity_text else None
        except ValueError:
            raise ValueError("Enter the maximum velocity as a number, or leave it blank.") from None
        return DesignConstraints(minimum, maximum)

    def set_busy(self, busy: bool) -> None:
        self._evaluate.setEnabled(not busy and self._network is not None)
        self._evaluate.setText("Evaluating…" if busy else "Evaluate inputs")

    def show_text(self, text: str) -> None:
        self._result.setPlainText(text)
