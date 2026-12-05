"""Provide the pipe-catalog tab and its named-set editing workflow.

``CatalogWidget`` displays saved design and existing sets, maintains a draft
table, tracks unsaved edits and imports/exports supported catalog formats.
It preserves unit and formula metadata so entries are not silently reinterpreted
when the network changes. Its ``changed`` signal prompts the main window to
refresh allocation options.
Dependencies: PySide6, standard-library resource/file helpers and the core
catalog, CSV, workbook, existing-set and unit modules.
"""

import html
import shutil
from dataclasses import replace
from importlib.resources import as_file, files

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from epanet_opl.core.catalog import (
    METRES_PER_FOOT,
    CatalogEntry,
    PipeCatalog,
    load_catalog,
    save_catalog,
)
from epanet_opl.core.catalog_csv import read_catalog_csv, read_catalog_csv_metadata
from epanet_opl.core.catalog_store import CatalogStore, clean_set_name
from epanet_opl.core.catalog_workbook import ImportedPipeSet, read_catalog_workbook
from epanet_opl.core.existing_pipe_sets import ExistingPipeSet, ExistingPipeSetStore
from epanet_opl.core.units import catalog_roughness_label

_LAST_SET_KEY = "catalog_set"
_LAST_SET_TYPE_KEY = "catalog_set_type"
_INHERITED_MATERIAL = Qt.ItemDataRole.UserRole
_NEW_COST = Qt.ItemDataRole.UserRole


def _number_text(value: float) -> str:
    return str(value).removesuffix(".0")


def _same_catalog_data(left: PipeCatalog, right: PipeCatalog) -> bool:
    def entries(catalog: PipeCatalog) -> tuple[tuple[str, float, float, float], ...]:
        return tuple(sorted(
            (entry.material.strip().casefold(), entry.diameter, entry.roughness, catalog.display_cost(entry))
            for entry in catalog.entries
        ))

    return (
        left.currency.strip().casefold() == right.currency.strip().casefold()
        and left.diameter_unit.casefold() == right.diameter_unit.casefold()
        and left.roughness_formula == right.roughness_formula
        and left.cost_unit == right.cost_unit
        and entries(left) == entries(right)
    )


def _same_existing_data(left: ExistingPipeSet, right: ExistingPipeSet) -> bool:
    def entries(pipe_set: ExistingPipeSet) -> list[tuple[str, float, float]]:
        return sorted(
            (entry.material.strip().casefold(), entry.diameter, entry.roughness)
            for entry in pipe_set.entries
        )

    return (
        left.diameter_unit == right.diameter_unit
        and left.roughness_formula == right.roughness_formula
        and left.cost_unit == right.cost_unit
        and entries(left) == entries(right)
    )


class CatalogWidget(QWidget):
    changed = Signal()

    def __init__(self, store: CatalogStore, settings: QSettings) -> None:
        super().__init__()
        self._store = store
        self._existing_store = ExistingPipeSetStore(store.directory / "existing")
        self._settings = settings
        self._current: str | None = None
        self._selected: tuple[str, str] | None = None
        self._is_existing = False
        self._dirty = False
        self._loading = False
        self._model_unit = ""
        self._available_data_unit = ""
        self._available_formula = ""
        self._available_cost_unit = ""
        self._roughness_note = ""
        self._model_formula = ""
        # Diameter unit recorded in the loaded set; empty when the set is not tied to a unit yet.
        self._data_unit = ""
        self._data_formula = ""
        self._data_cost_unit = ""

        self._sets = QComboBox()
        self._sets.setMinimumWidth(220)
        self._name = QLineEdit()
        self._name.setPlaceholderText("Enter pipe set name")
        self._state = QLabel()
        self._state.setTextFormat(Qt.TextFormat.RichText)
        self._currency = QLineEdit()
        self._currency.setPlaceholderText("e.g. INR")
        self._currency.setMaximumWidth(100)
        self._table = QTableWidget(0, 5)
        self._table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._table.verticalHeader().setDefaultSectionSize(26)
        self._available_table = QTableWidget(0, 4)
        self._available_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._available_table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        self._available_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._available_table.verticalHeader().setDefaultSectionSize(26)
        self._available_details = QLabel()
        self._note = QLabel()
        self._note.setWordWrap(True)

        available_box = QGroupBox("Available pipe set")
        available_layout = QVBoxLayout(available_box)
        available_top = QHBoxLayout()
        available_top.addWidget(QLabel("Available pipe set:"))
        available_top.addWidget(self._sets)
        available_top.addStretch()

        set_buttons = [
            ("New set", self._new_set),
            ("Existing set", self._new_existing_set),
            ("Save", self._save_with_prompt),
        ]
        available_buttons = [
            ("Import file…", self._import_file),
            ("Import CSV…", self._import_csv),
            ("Import workbook…", self._import_workbook),
            ("Delete set", self._delete_set),
            ("Save as…", self._save_as),
        ]
        self._mode_buttons: dict[str, QPushButton] = {}
        available_buttons_row = QHBoxLayout()
        for text, handler in available_buttons:
            button = QPushButton(text)
            button.clicked.connect(handler)
            available_buttons_row.addWidget(button)
            self._mode_buttons[text] = button
        available_buttons_row.addStretch()
        available_layout.addLayout(available_top)
        available_layout.addLayout(available_buttons_row)
        available_layout.addWidget(self._available_details)
        available_layout.addWidget(self._available_table)

        new_box = QGroupBox("Add new pipe set")
        new_layout = QVBoxLayout(new_box)
        top = QHBoxLayout()
        top.addWidget(QLabel("Enter pipe set name:"))
        top.addWidget(self._name)
        for text, handler in set_buttons:
            button = QPushButton(text)
            button.clicked.connect(handler)
            top.addWidget(button)
            self._mode_buttons[text] = button

        rows = QHBoxLayout()
        add = QPushButton("Add row")
        remove = QPushButton("Remove selected rows")
        add.clicked.connect(lambda: self.add_row())
        remove.clicked.connect(self._remove_selected)
        rows.addWidget(add)
        rows.addWidget(remove)
        rows.addStretch()
        for text, handler in [
            ("Export file…", self._export_file),
            ("Excel template…", self._export_workbook_template),
        ]:
            button = QPushButton(text)
            button.clicked.connect(handler)
            rows.addWidget(button)
            self._mode_buttons[text] = button

        second = QHBoxLayout()
        self._currency_label = QLabel("Currency code:")
        second.addWidget(self._currency_label)
        second.addWidget(self._currency)
        second.addWidget(self._state, 1)

        layout = QVBoxLayout(self)
        layout.addWidget(available_box)
        layout.addWidget(new_box)
        new_layout.addLayout(top)
        new_layout.addLayout(second)
        new_layout.addWidget(self._table)
        new_layout.addLayout(rows)
        new_layout.addWidget(self._note)

        self._currency.textChanged.connect(self._edited)
        self._table.itemChanged.connect(self._on_item_changed)
        self._sets.activated.connect(self._on_selected)
        self._append_row()
        self.set_units("", "")
        self._refresh_sets()
        self._load_last_used()

    # ----- state ------------------------------------------------------------------------------

    @property
    def is_dirty(self) -> bool:
        return self._dirty

    @property
    def current_set(self) -> str | None:
        return self._selected[1] if self._selected is not None else None

    @property
    def current_is_existing(self) -> bool:
        return self._is_existing

    def _edited(self) -> None:
        if self._loading:
            return
        self._dirty = True
        self._update_state()
        self.changed.emit()

    def _update_state(self) -> None:
        if self._current is None:
            kind = "Existing pipe set" if self._is_existing else "New pipe set"
            self._state.setText(f"{kind}: <b>unsaved</b>")
        else:
            kind = "Existing pipe set" if self._is_existing else "Design pipe set"
            name = f"“{html.escape(self._current)}”"
            self._state.setText(
                f"{kind}: {name}" + (" — unsaved changes" if self._dirty else " — saved")
            )
        self._update_mode_controls()
        self._update_note()

    def _update_mode_controls(self) -> None:
        is_existing = self._is_existing
        self._currency_label.setEnabled(not is_existing)
        self._currency.setEnabled(not is_existing)
        for text in ("Import file…", "Import CSV…", "Export file…"):
            self._mode_buttons[text].setEnabled(not is_existing)

    def _update_note(self) -> None:
        if not self._model_unit:
            self._note.setText("Open an EPANET model to see the units used by the catalog.")
            return
        mismatch = ""
        if self._data_formula and self._model_formula and self._data_formula != self._model_formula:
            mismatch = (
                f"WARNING: this draft uses {self._data_formula} roughness but the model uses "
                f"{self._model_formula}. It cannot be used with this model.\n"
            )
        draft_unit = self._data_unit if self._data_formula else self._model_unit
        draft_formula = self._data_formula or self._model_formula
        draft_roughness = catalog_roughness_label(draft_formula) if draft_formula else self._roughness_note
        cost_unit = self._data_cost_unit or ("ft" if self._model_unit == "in" else "m")
        if self._is_existing:
            text = (
                f"Existing pipe diameters are in {draft_unit or 'an unspecified unit'}; roughness uses "
                f"{draft_roughness}. Cost is fixed at zero for every existing pipe."
            )
            if self._data_unit and self._data_unit != self._model_unit:
                text = (
                    f"WARNING: this set uses {self._data_unit}, but the open model uses "
                    f"{self._model_unit}. It cannot be used with this model.\n"
                ) + text
            self._note.setText(mismatch + text)
            return
        text = (
            f"Diameter is the inner diameter in {draft_unit or 'an unspecified unit'}. "
            f"Roughness: {draft_roughness}. "
            f"Cost per {'foot' if cost_unit == 'ft' else 'metre'} is fully inclusive, "
            "in the currency above."
        )
        if self._data_unit and self._data_unit != self._model_unit:
            text = (
                f"WARNING: this set was saved with diameters in {self._data_unit} but the open model uses "
                f"{self._model_unit}. It cannot be used with this model; choose or create a matching set.\n"
            ) + text
        self._note.setText(mismatch + text)

    def set_units(self, diameter_unit: str, roughness_note: str, formula: str = "") -> None:
        self._model_unit = diameter_unit
        self._roughness_note = roughness_note
        self._model_formula = formula
        self._default_us_currency()
        self._update_table_headers()
        self._update_state()
        self.changed.emit()

    def _default_us_currency(self) -> None:
        if self._model_unit == "in" and not self._is_existing and not self._currency.text():
            self._currency.blockSignals(True)
            self._currency.setText("USD")
            self._currency.blockSignals(False)

    def _update_table_headers(self) -> None:
        for table, unit, formula, cost_unit in (
            (self._table, self._data_unit if self._data_formula else self._model_unit,
             self._data_formula or self._model_formula,
             self._data_cost_unit or ("ft" if self._model_unit == "in" else "m")),
            (self._available_table, self._available_data_unit,
             self._available_formula, self._available_cost_unit),
        ):
            diameter = f"Diameter ({unit})" if unit else "Diameter"
            roughness = f"Roughness ({catalog_roughness_label(formula)})" if formula else "Roughness"
            cost = f"Cost per {'foot' if cost_unit == 'ft' else 'metre'}" if cost_unit else "Cost"
            headers = ["Material", diameter, roughness, cost]
            if table is self._table:
                headers.insert(0, "New/Existing")
            table.setHorizontalHeaderLabels(headers)

    # ----- table <-> catalog --------------------------------------------------------------------

    def add_row(self, material: str = "", diameter: str = "", roughness: str = "", cost: str = "") -> None:
        values = (material, diameter, roughness, cost)
        if not any(values):
            self._append_row(inherit_material=True)
            return
        if not self._loading:
            self._capture_draft_units()
        row = self._table.rowCount() - 1
        if row < 0 or not self._row_is_empty(row):
            self._append_row()
            row = self._table.rowCount() - 1
        # Populate cells as one operation so intermediate changes do not mark
        # a partly constructed row as a user edit.
        self._table.blockSignals(True)
        for column, text in enumerate(values, start=1):
            item = self._table.item(row, column)
            item.setText("0" if self._is_existing and column == 4 else text)
            if column == 1:
                item.setData(_INHERITED_MATERIAL, False)
        self._table.blockSignals(False)
        if not self._loading:
            self._append_row(inherit_material=True)
            self._edited()

    def _append_row(self, *, inherit_material: bool = False) -> None:
        material = ""
        if inherit_material and self._table.rowCount():
            material = self._table.item(0, 1).text()
        row = self._table.rowCount()
        self._table.blockSignals(True)
        self._table.insertRow(row)
        values = ("Existing" if self._is_existing else "New", material, "", "", "0" if self._is_existing else "")
        for column, text in enumerate(values):
            item = QTableWidgetItem(text)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if column == 1 and inherit_material:
                item.setData(_INHERITED_MATERIAL, True)
            if column == 0 or (self._is_existing and column == 4):
                item.setFlags(Qt.ItemFlag.NoItemFlags)
            self._table.setItem(row, column, item)
        self._table.blockSignals(False)

    def _row_is_empty(self, row: int) -> bool:
        material = self._table.item(row, 1)
        if material.text().strip() and not material.data(_INHERITED_MATERIAL):
            return False
        columns = (2, 3) if self._is_existing else (2, 3, 4)
        return not any(self._table.item(row, column).text().strip() for column in columns)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        row, column = item.row(), item.column()
        if column in (2, 3, 4) and item.text().strip():
            self._capture_draft_units()
        if column == 1:
            self._table.blockSignals(True)
            item.setData(_INHERITED_MATERIAL, False)
            if row == 0:
                for other in range(1, self._table.rowCount()):
                    material = self._table.item(other, 1)
                    if material.data(_INHERITED_MATERIAL):
                        material.setText(item.text())
            self._table.blockSignals(False)
        # Keep a trailing input row without treating inherited material as data.
        if row == self._table.rowCount() - 1 and not self._row_is_empty(row):
            self._append_row(inherit_material=True)
        self._edited()

    def _capture_draft_units(self) -> None:
        # Freeze the interpretation when data is first entered, even if a later
        # network uses different units or a different headloss formula.
        if not self._data_formula:
            self._data_unit = self._model_unit
            self._data_formula = self._model_formula or "H-W"
            self._data_cost_unit = "ft" if self._model_unit == "in" else "m"
            self._update_table_headers()

    def _remove_selected(self) -> None:
        rows = sorted({index.row() for index in self._table.selectedIndexes()}, reverse=True)
        for row in rows:
            self._table.removeRow(row)
        if rows:
            if not self._table.rowCount():
                self._append_row()
            elif not self._row_is_empty(self._table.rowCount() - 1):
                self._append_row(inherit_material=True)
            self._edited()

    def _build(self) -> PipeCatalog:
        entries: list[CatalogEntry] = []
        errors: list[str] = []
        for row in range(self._table.rowCount()):
            if self._row_is_empty(row):
                continue
            cells = [
                (self._table.item(row, column).text() if self._table.item(row, column) else "").strip()
                for column in range(1, 5)
            ]
            if not any(cells):
                continue
            try:
                cost = float(cells[3])
                cost_per_foot = cost if self._data_cost_unit == "ft" else None
                if cost_per_foot is not None:
                    cost /= METRES_PER_FOOT
                entries.append(
                    CatalogEntry(cells[0], float(cells[1]), float(cells[2]), cost, cost_per_foot)
                )
            except ValueError:
                errors.append(f"row {row + 1}: diameter, roughness and cost must be numbers")
        if errors:
            raise ValueError("; ".join(errors))
        unit = self._data_unit if self._data_formula else self._model_unit
        return PipeCatalog(
            self._currency.text().strip(), tuple(entries), unit,
            self._data_formula or self._model_formula or "H-W",
            self._data_cost_unit or ("ft" if self._model_unit == "in" else "m"),
        )

    def catalog(self) -> PipeCatalog:
        """The catalog to design with. Raises ValueError listing every problem, including a unit mismatch."""
        catalog = self._build()
        if self._data_unit and self._model_unit and self._data_unit != self._model_unit:
            raise ValueError(
                f"the pipe set has diameters in {self._data_unit} but the model uses {self._model_unit}"
            )
        if self._model_formula and catalog.roughness_formula != self._model_formula:
            raise ValueError(
                f"the pipe set uses {catalog.roughness_formula} roughness but the model uses {self._model_formula}"
            )
        return catalog

    def catalogs_for_design(self) -> dict[str, PipeCatalog]:
        """Return saved pipe sets plus the current unsaved edits, if any."""
        catalogs = self.saved_catalogs()
        # A named draft temporarily replaces its saved version for the design UI.
        if self._current is not None and not self._is_existing and self._dirty:
            catalogs[self._current] = self.catalog()
        elif self._dirty and not self._is_existing:
            catalogs["Unsaved pipe set"] = self.catalog()
        return catalogs

    def saved_catalogs(self) -> dict[str, PipeCatalog]:
        return {name: self._store.load(name) for name in self._store.names()}

    def saved_existing_pipe_sets(self) -> dict[str, ExistingPipeSet]:
        return {name: self._existing_store.load(name) for name in self._existing_store.names()}

    def existing_pipe_sets(self) -> dict[str, ExistingPipeSet]:
        """Return existing sets, including the active named set's current edits."""
        existing = self.saved_existing_pipe_sets()
        if self._is_existing and self._dirty:
            draft = self._build_existing(self._current or "Unsaved pipe set")
            if self._current is not None:
                existing[self._current] = draft
        return existing

    def _build_existing(self, name: str) -> ExistingPipeSet:
        entries: list[CatalogEntry] = []
        errors: list[str] = []
        for row in range(self._table.rowCount()):
            if self._row_is_empty(row):
                continue
            cells = [
                (self._table.item(row, column).text() if self._table.item(row, column) else "").strip()
                for column in range(1, 5)
            ]
            if not any(cells[:3]):
                continue
            try:
                cost = float(cells[3])
                if cost != 0:
                    errors.append(f"row {row + 1}: existing pipe cost must be zero")
                entries.append(CatalogEntry(cells[0], float(cells[1]), float(cells[2]), 0))
            except ValueError:
                errors.append(f"row {row + 1}: diameter and roughness must be numbers")
        if errors:
            raise ValueError("; ".join(errors))
        return ExistingPipeSet(
            name, tuple(entries), self._data_unit if self._data_formula else self._model_unit,
            self._data_formula or self._model_formula or "H-W",
            self._data_cost_unit or ("ft" if self._model_unit == "in" else "m"),
        )

    def _show(
        self,
        catalog: PipeCatalog | None,
        name: str | None,
        dirty: bool,
        *,
        existing: ExistingPipeSet | None = None,
        is_existing: bool = False,
    ) -> None:
        self._loading = True
        try:
            self._is_existing = is_existing
            self._table.setRowCount(0)
            if existing is not None:
                for entry in existing.entries:
                    self.add_row(
                        entry.material, _number_text(entry.diameter), _number_text(entry.roughness), "0"
                    )
                self._currency.setText("")
                self._data_unit = existing.diameter_unit
                self._data_formula = existing.roughness_formula
                self._data_cost_unit = existing.cost_unit
            elif catalog is None:
                self._currency.setText("")
                self._data_unit = ""
                self._data_formula = ""
                self._data_cost_unit = ""
            else:
                for e in catalog.entries:
                    self.add_row(
                        e.material, _number_text(e.diameter), _number_text(e.roughness),
                        _number_text(catalog.display_cost(e)),
                    )
                self._currency.setText(catalog.currency)
                self._data_unit = catalog.diameter_unit
                self._data_formula = catalog.roughness_formula
                self._data_cost_unit = catalog.cost_unit
            self._append_row(inherit_material=True)
        finally:
            self._loading = False
        self._default_us_currency()
        self._current = name
        self._dirty = dirty
        self._update_table_headers()
        self._refresh_sets()
        self._update_state()
        self.changed.emit()

    def set_catalog(self, catalog: PipeCatalog) -> None:
        """Show a catalog as a new, unsaved set."""
        self._show(catalog, None, True)

    def _new_existing_set(self) -> None:
        self._switch_type(True)

    def _switch_type(self, existing: bool) -> None:
        if self._is_existing == existing:
            return
        self._is_existing = existing
        self._default_us_currency()
        self._current = None
        self._table.blockSignals(True)
        for row in range(self._table.rowCount()):
            self._table.item(row, 0).setText("Existing" if existing else "New")
            cost = self._table.item(row, 4)
            if existing:
                cost.setData(_NEW_COST, cost.text())
                cost.setText("0")
                cost.setFlags(Qt.ItemFlag.NoItemFlags)
            else:
                saved_cost = cost.data(_NEW_COST)
                cost.setText(saved_cost if isinstance(saved_cost, str) else "")
                cost.setFlags(
                    Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEditable
                )
        self._table.blockSignals(False)
        if self._dirty or any(not self._row_is_empty(row) for row in range(self._table.rowCount())):
            self._edited()
        else:
            self._update_state()
            self.changed.emit()

    # ----- inventory ----------------------------------------------------------------------------

    def _refresh_sets(self) -> None:
        self._sets.blockSignals(True)
        self._sets.clear()
        selected = -1
        for kind, names in (
            ("design", self._store.names()),
            ("existing", self._existing_store.names()),
        ):
            for name in names:
                label = f"Existing: {name}" if kind == "existing" else name
                self._sets.addItem(label, (kind, name))
                if self._selected == (kind, name):
                    selected = self._sets.count() - 1
        self._sets.setCurrentIndex(selected)
        self._sets.blockSignals(False)

    def _load_last_used(self) -> None:
        kind = str(self._settings.value(_LAST_SET_TYPE_KEY, "design") or "design")
        wanted = str(self._settings.value(_LAST_SET_KEY, "") or "")
        store = self._existing_store if kind == "existing" else self._store
        names = store.names()
        if wanted not in names:
            kind = "design" if self._store.names() else "existing"
            store = self._existing_store if kind == "existing" else self._store
            names = store.names()
            wanted = names[0] if names else ""
        if wanted:
            self._open_set(wanted, existing=kind == "existing")

    def _open_set(self, name: str, *, existing: bool = False) -> bool:
        try:
            if existing:
                pipe_set = self._existing_store.load(name)
                entries = pipe_set.entries
                unit = pipe_set.diameter_unit
                formula, cost_unit = pipe_set.roughness_formula, pipe_set.cost_unit
                details = f"Existing pipe set: {name}    Diameter unit: {pipe_set.diameter_unit or 'unspecified'}"
            else:
                catalog = self._store.load(name)
                entries = catalog.entries
                unit = catalog.diameter_unit
                formula, cost_unit = catalog.roughness_formula, catalog.cost_unit
                details = (
                    f"Design pipe set: {name}    Currency: {catalog.currency}    "
                    f"Diameter unit: {catalog.diameter_unit or 'unspecified'}"
                )
        except (OSError, ValueError) as exc:
            self._refresh_sets()
            QMessageBox.warning(self, "Pipe set", f"Could not load the pipe set “{name}”:\n{exc}")
            return False
        self._selected = ("existing" if existing else "design", name)
        self._available_data_unit = unit
        self._available_formula = formula
        self._available_cost_unit = cost_unit
        self._update_table_headers()
        self._available_table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            for column, value in enumerate(
                (entry.material, _number_text(entry.diameter), _number_text(entry.roughness),
                 _number_text(entry.cost_per_metre if existing else catalog.display_cost(entry)))
            ):
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._available_table.setItem(row, column, item)
        self._available_details.setText(details)
        self._refresh_sets()
        self._settings.setValue(_LAST_SET_KEY, name)
        self._settings.setValue(_LAST_SET_TYPE_KEY, "existing" if existing else "design")
        self.changed.emit()
        return True

    def _confirm_discard(self) -> bool:
        if not self._dirty:
            return True
        answer = QMessageBox.question(
            self, "Unsaved changes", "The pipe set has unsaved changes. Discard them?"
        )
        return answer == QMessageBox.StandardButton.Yes

    def maybe_save(self) -> bool:
        """Offer to save pending edits before the app closes; False means the user cancelled."""
        if not self._dirty:
            return True
        box = QMessageBox.StandardButton
        answer = QMessageBox.question(
            self,
            "Unsaved pipe set",
            "The pipe set has unsaved changes. Save them to the inventory?",
            box.Save | box.Discard | box.Cancel,
        )
        if answer == box.Cancel:
            return False
        if answer == box.Save:
            return self._save()
        return True

    def _on_selected(self, index: int) -> None:
        selection = self._sets.itemData(index)
        if not isinstance(selection, tuple) or len(selection) != 2:
            return
        kind, name = selection
        existing = kind == "existing"
        if self._selected == (kind, name):
            return
        self._open_set(name, existing=existing)

    def _new_set(self) -> None:
        if self._is_existing:
            self._switch_type(False)
        elif self._confirm_discard():
            self._show(None, None, False)

    def _save_with_prompt(self) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("Save pipe set")
        box.setText("Save the pipe set and keep editing, or save and clear the editor?")
        save = box.addButton("Save", QMessageBox.ButtonRole.AcceptRole)
        save_clear = box.addButton("Save and Clear", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked not in (save, save_clear) or not self._save():
            return
        if clicked is save_clear:
            self._show(None, None, False)
            self._name.clear()

    def _save(self) -> bool:
        try:
            name = clean_set_name(self._name.text())
        except ValueError as exc:
            QMessageBox.warning(self, "Save pipe set", str(exc))
            return False
        # Design and Existing sets are separate inventories and can share a name.
        store = self._existing_store if self._is_existing else self._store
        if name != self._current and name in store.names():
            answer = QMessageBox.question(
                self, "Save pipe set", f"A pipe set named “{name}” already exists. Replace it?"
            )
            if answer != QMessageBox.StandardButton.Yes:
                return False
        return self._write(name)

    def _save_as(self) -> bool:
        name, accepted = QInputDialog.getText(self, "Save pipe set", "Name of the pipe set:", text=self._current or "")
        if not accepted:
            return False
        try:
            name = clean_set_name(name)
            if name == self._current:
                QMessageBox.warning(
                    self,
                    "Save pipe set",
                    "Save As requires a different name so the currently loaded pipe set remains unchanged.",
                )
                return False
            store = self._existing_store if self._is_existing else self._store
            exists = name in store.names()
        except ValueError as exc:
            QMessageBox.warning(self, "Save pipe set", str(exc))
            return False
        if exists and name != self._current:
            answer = QMessageBox.question(self, "Save pipe set", f"A pipe set named “{name}” already exists. Replace it?")
            if answer != QMessageBox.StandardButton.Yes:
                return False
        return self._write(name)

    def _write(self, name: str) -> bool:
        try:
            if self._is_existing:
                pipe_set = self._build_existing(name)
                self._existing_store.save(pipe_set)
            else:
                catalog = self._build()
                self._store.save(name, catalog)
        except ValueError as exc:
            QMessageBox.warning(self, "Save pipe set", f"Fix the pipe set first:\n{exc}")
            return False
        except OSError as exc:
            QMessageBox.warning(self, "Save pipe set", f"Could not save the pipe set:\n{exc}")
            return False
        # Mark the editor clean only after the inventory write succeeds.
        self._data_unit = pipe_set.diameter_unit if self._is_existing else catalog.diameter_unit
        self._current = name
        self._dirty = False
        self._name.blockSignals(True)
        self._name.setText(name)
        self._name.blockSignals(False)
        self._settings.setValue(_LAST_SET_KEY, name)
        self._settings.setValue(_LAST_SET_TYPE_KEY, "existing" if self._is_existing else "design")
        self._open_set(name, existing=self._is_existing)
        self._update_state()
        self.changed.emit()
        return True

    def _delete_set(self) -> None:
        if self._selected is None:
            QMessageBox.information(self, "Delete pipe set", "Select a pipe set to delete.")
            return
        kind, name = self._selected
        answer = QMessageBox.question(
            self, "Delete pipe set", f"Delete the pipe set “{name}” from the inventory?"
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            store = self._existing_store if kind == "existing" else self._store
            store.delete(name)
        except OSError as exc:
            QMessageBox.warning(self, "Delete pipe set", f"Could not delete the pipe set:\n{exc}")
            return
        if self._current == name and self._is_existing == (kind == "existing"):
            self._current = None
            self._dirty = True
            self._update_state()
        self._selected = None
        self._available_data_unit = ""
        self._available_formula = ""
        self._available_cost_unit = ""
        self._update_table_headers()
        self._available_table.setRowCount(0)
        self._available_details.clear()
        self._refresh_sets()
        self._load_last_used()
        self.changed.emit()

    # ----- files outside the inventory ----------------------------------------------------------

    def _import_file(self) -> None:
        if not self._confirm_discard():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Import pipe set", "", "Pipe set (*.json)")
        if not path:
            return
        try:
            catalog = load_catalog(path)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Import pipe set", f"Could not load the file:\n{exc}")
            return
        self._show(catalog, None, True)

    def _import_csv(self) -> None:
        if not self._confirm_discard():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Import pipes from CSV", "", "CSV (*.csv)")
        if not path:
            return
        try:
            rows = read_catalog_csv(path)
            unit, formula, cost_unit = read_catalog_csv_metadata(path)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Import CSV", f"Could not import the file:\n{exc}")
            return
        currency = self._currency.text()
        self._show(None, None, True)
        self._data_unit = unit
        self._data_formula = formula
        self._data_cost_unit = cost_unit
        self._update_table_headers()
        self._loading = True
        try:
            for row in rows:
                self.add_row(*row)
            self._currency.setText(currency)
            if not self._row_is_empty(self._table.rowCount() - 1):
                self._append_row(inherit_material=True)
        finally:
            self._loading = False
        self._update_state()
        self.changed.emit()

    def _import_workbook(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import pipe sets into inventory", "", "Excel workbook (*.xlsx)"
        )
        if not path:
            return
        try:
            imported_sets = read_catalog_workbook(path)
            design_sets = {name.casefold(): (name, self._store.load(name)) for name in self._store.names()}
            fixed_sets = {
                name.casefold(): (name, self._existing_store.load(name))
                for name in self._existing_store.names()
            }
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Import workbook", f"Could not import the workbook:\n{exc}")
            return

        occupied = {"design": set(design_sets), "existing": set(fixed_sets)}
        plan: list[tuple[str, PipeCatalog | ExistingPipeSet, bool]] = []
        skipped = 0
        for imported in imported_sets:
            key = imported.name.casefold()
            is_existing = isinstance(imported.catalog, ExistingPipeSet)
            kind = "existing" if is_existing else "design"
            previous = fixed_sets.get(key) if is_existing else design_sets.get(key)
            if previous is None:
                occupied[kind].add(key)
                plan.append((imported.name, imported.catalog, False))
                continue
            previous_name, previous_catalog = previous
            if (
                isinstance(imported.catalog, ExistingPipeSet)
                and isinstance(previous_catalog, ExistingPipeSet)
                and _same_existing_data(imported.catalog, previous_catalog)
            ) or (
                isinstance(imported.catalog, PipeCatalog)
                and isinstance(previous_catalog, PipeCatalog)
                and _same_catalog_data(imported.catalog, previous_catalog)
            ):
                skipped += 1
                continue

            action, renamed = self._resolve_workbook_conflict(
                imported, previous_name, occupied[kind]
            )
            if action == "cancel":
                return
            if action == "skip":
                skipped += 1
            elif action == "replace":
                plan.append((previous_name, imported.catalog, True))
            elif action == "rename" and renamed is not None:
                occupied[kind].add(renamed.casefold())
                plan.append((renamed, imported.catalog, False))

        added = replaced = 0
        try:
            for name, catalog, is_replacement in plan:
                if isinstance(catalog, ExistingPipeSet):
                    self._existing_store.save(replace(catalog, name=name))
                else:
                    self._store.save(name, catalog)
                if is_replacement:
                    replaced += 1
                else:
                    added += 1
        except OSError as exc:
            self._refresh_sets()
            QMessageBox.warning(
                self,
                "Import workbook",
                f"Import stopped after {added} added and {replaced} replaced set(s):\n{exc}",
            )
            return

        self._refresh_sets()
        if self._selected is not None and any(
            name == self._selected[1] and is_replacement
            and (isinstance(catalog, ExistingPipeSet) == (self._selected[0] == "existing"))
            for name, catalog, is_replacement in plan
        ):
            self._open_set(self._selected[1], existing=self._selected[0] == "existing")
        QMessageBox.information(
            self,
            "Import workbook",
            f"Imported {added} new set(s), replaced {replaced}, skipped {skipped}. "
            "The open editor was not changed. Select a saved set from the dropdown to use it.",
        )

    def _resolve_workbook_conflict(
        self, imported: ImportedPipeSet, existing_name: str, occupied: set[str]
    ) -> tuple[str, str | None]:
        date_note = (
            f"\nIncoming price effective date: {imported.effective_date}"
            if imported.effective_date
            else ""
        )
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Pipe set already exists")
        box.setText(
            f"A pipe set named “{existing_name}” is already in the inventory, "
            f"but its data differ from the workbook.{date_note}\n\n"
            "Choose whether to keep the current set, replace it, or save the imported set under another name."
        )
        skip = box.addButton("Skip", QMessageBox.ButtonRole.RejectRole)
        replace = box.addButton("Replace", QMessageBox.ButtonRole.DestructiveRole)
        rename = box.addButton("Rename…", QMessageBox.ButtonRole.ActionRole)
        cancel = box.addButton("Cancel import", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is skip:
            return "skip", None
        if clicked is replace:
            return "replace", None
        if clicked is cancel or clicked is None:
            return "cancel", None
        if clicked is rename:
            date_suffix = "".join(
                char for char in imported.effective_date if char.isalnum() or char in " -_."
            ).strip()
            suggested = f"{imported.name} - {date_suffix}" if date_suffix else f"{imported.name} copy"
            while True:
                name, accepted = QInputDialog.getText(
                    self, "Rename imported set", "New pipe set name:", text=suggested
                )
                if not accepted:
                    return "skip", None
                try:
                    name = clean_set_name(name)
                except ValueError as exc:
                    QMessageBox.warning(self, "Rename imported set", str(exc))
                    suggested = name
                    continue
                if name.casefold() in occupied:
                    QMessageBox.warning(
                        self, "Rename imported set", f"A pipe set named “{name}” already exists."
                    )
                    suggested = name
                    continue
                return "rename", name
        return "cancel", None

    def _export_workbook_template(self) -> None:
        resource = files("epanet_opl").joinpath("templates", "pipe_catalog_template.xlsx")
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Excel pipe-set template", "pipe_catalog_template.xlsx", "Excel workbook (*.xlsx)"
        )
        if not path:
            return
        try:
            with as_file(resource) as source:
                shutil.copyfile(source, path)
        except OSError as exc:
            QMessageBox.warning(self, "Save Excel template", f"Could not save the template:\n{exc}")

    def _export_file(self) -> None:
        try:
            catalog = self._build()
        except ValueError as exc:
            QMessageBox.warning(self, "Export pipe set", f"Fix the pipe set first:\n{exc}")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export pipe set", "", "Pipe set (*.json)")
        if not path:
            return
        try:
            save_catalog(catalog, path)
        except OSError as exc:
            QMessageBox.warning(self, "Export pipe set", f"Could not save the file:\n{exc}")
