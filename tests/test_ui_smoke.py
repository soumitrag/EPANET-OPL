"""Exercise the desktop workflow using an offscreen Qt application.

Tests cover catalog editing, network loading, allocations, project persistence,
design checks, optimizer controls, reports and related UI interactions.
Fixtures isolate settings and inventory in temporary directories, substitute
dialogs, and release Qt objects between tests. Some native-DLL scenarios
depend on a separately supplied development DLL.
Dependencies: pytest, PySide6, openpyxl, application modules and shared test
fixtures. The offscreen Qt platform is selected before Qt imports.
"""

import gc
import json
import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

# Configure Qt before importing PySide6 so tests do not require a visible window.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from openpyxl import Workbook, load_workbook
from PySide6.QtCore import QCoreApplication, QEvent, QRect, QSettings, Qt, QThread, QTimer
from PySide6.QtGui import QDesktopServices, QTextDocument
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QGroupBox,
    QInputDialog,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QStyle,
    QStyleOptionHeader,
    QStyleOptionViewItem,
)

from epanet_opl.core.catalog import CatalogEntry, PipeCatalog
from epanet_opl.core.catalog_store import CatalogStore
from epanet_opl.core.contracts import HydraulicResult, PipeSetting
from epanet_opl.core.existing_pipe_sets import ExistingPipeSet
from epanet_opl.core.units import unit_labels
from epanet_opl.epanet.inp_reader import parse_inp_text
from epanet_opl.optimization.s2oga import S2GAOptimizer
from epanet_opl.ui.design_widget import _format_pipe_ids
from epanet_opl.ui.main_window import MainWindow
from tests.test_ga import build
from tests.test_inp_reader import make_inp
from tests.test_run_history import make_run
from tests.test_s2oga import build as build_s2oga

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "samples" / "GAsample1.inp"
DEV_DLL = ROOT / ".epanet-dev" / "release" / "64bit" / "epanet2.dll"


@pytest.fixture(scope="module")
def app() -> QApplication:
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[MainWindow]:
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: warnings.append(text))
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    win = MainWindow(settings, CatalogStore(tmp_path / "inventory"))
    win.warnings = warnings  # type: ignore[attr-defined]
    win.tmp_path = tmp_path  # type: ignore[attr-defined]
    yield win
    win.deleteLater()
    # Process Qt's deferred deletion before the next test creates widgets.
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    gc.collect()


def new_window(tmp_path: Path) -> MainWindow:
    """A second app session sharing the same settings file and inventory folder."""
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    return MainWindow(settings, CatalogStore(tmp_path / "inventory"))


def answer_dialogs(monkeypatch: pytest.MonkeyPatch, name: str = "", yes: bool = True) -> None:
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_k: (name, bool(name)))
    reply = QMessageBox.StandardButton.Yes if yes else QMessageBox.StandardButton.No
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: reply)


def fill_catalog(win: MainWindow) -> None:
    catalog = win._catalog_tab
    catalog._currency.setText("USD")
    for diameter, cost in (("100", "10"), ("200", "20"), ("400", "40")):
        catalog.add_row("PVC", diameter, "130", cost)


def test_project_round_trip_restores_design_in_a_fresh_window(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_path = tmp_path / "design.eopl"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(project_path), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args: (str(project_path), ""))
    window._catalog_tab._store.save(
        "PVC", PipeCatalog("USD", (CatalogEntry("PVC", 100, 130, 10), CatalogEntry("PVC", 200, 130, 20)), "mm")
    )
    window._catalog_tab._existing_store.save(
        ExistingPipeSet("Old", (CatalogEntry("CI", 125, 90, 0),), "mm")
    )
    window.load_model(str(SAMPLE))
    design = window._design_tab
    design._add_allocation_row()
    design._alloc_table.item(1, 0).setText("P1-P2")
    combo = design._alloc_table.cellWidget(1, 1)
    combo.setCurrentIndex(combo.findData("existing:Old"))
    design._existing_table.cellWidget(0, 3).setCurrentIndex(1)
    design._existing_table.cellWidget(1, 3).setCurrentIndex(1)
    row = next(i for i in range(design._table.rowCount()) if design._table.item(i, 0).text() == "P3")
    design._table.cellWidget(row, 7).findChild(QRadioButton).setChecked(True)
    design._table.cellWidget(row, 8).setCurrentIndex(1)
    design._min_pressure.setText("12.50")
    design._max_velocity.setText("2.75")
    window._network_tab._peak.setChecked(True)
    window._save_project.click()
    assert project_path.is_file()
    assert not window.warnings

    restored = new_window(tmp_path)
    try:
        restored._load_project.click()
        loaded = restored._design_tab
        assert loaded.allocation_rows() == design.allocation_rows()
        assert loaded.fixed_pipe_settings() == design.fixed_pipe_settings()
        assert loaded.forced_entries() == design.forced_entries()
        assert loaded._min_pressure.text() == "12.50"
        assert loaded._max_velocity.text() == "2.75"
        assert restored._network_tab._peak.isChecked()
        restored._tabs.setCurrentIndex(3)
        assert loaded.forced_entries() == design.forced_entries()
        loaded._min_pressure.setText("14")
        restored._save_project.click()
        assert json.loads(project_path.read_text(encoding="utf-8"))["min_pressure_text"] == "14"
    finally:
        restored.deleteLater()


def test_project_preserves_incomplete_inputs(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_path = tmp_path / "draft.eopl"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(project_path), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args: (str(project_path), ""))
    window._catalog_tab._store.save(
        "PVC", PipeCatalog("USD", (CatalogEntry("PVC", 100, 130, 10),), "mm")
    )
    window.load_model(str(SAMPLE))
    design = window._design_tab
    design._add_allocation_row()
    design._alloc_table.item(1, 0).setText("P99")
    design._alloc_table.cellWidget(1, 1).setCurrentIndex(-1)
    design._alloc_table.cellWidget(0, 1).setCurrentIndex(-1)
    design._min_pressure.setText("not yet a number")
    design._max_velocity.clear()
    window._save_project.click()
    assert project_path.is_file()
    restored = new_window(tmp_path)
    try:
        restored._load_project.click()
        assert restored._design_tab.allocation_rows() == design.allocation_rows()
        assert "no such pipe" in restored._design_tab._alloc_status.text()
        assert restored._design_tab._min_pressure.text() == "not yet a number"
        assert restored._design_tab._max_velocity.text() == ""
        restored._tabs.setCurrentIndex(3)
        assert restored._design_tab.allocation_rows() == design.allocation_rows()
    finally:
        restored.deleteLater()


def test_project_requires_saving_allocated_catalog_draft(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_path = tmp_path / "draft.eopl"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(project_path), ""))
    window.load_model(str(SAMPLE))
    fill_catalog(window)
    window._save_project.click()
    assert not project_path.exists()
    assert "Save design pipe set" in window.warnings[-1]


def test_project_missing_catalog_fails_without_claiming_success(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_path = tmp_path / "missing-set.eopl"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(project_path), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args: (str(project_path), ""))
    window._catalog_tab._store.save(
        "PVC", PipeCatalog("USD", (CatalogEntry("PVC", 100, 130, 10),), "mm")
    )
    window.load_model(str(SAMPLE))
    window._save_project.click()
    window._catalog_tab._store.delete("PVC")

    restored = new_window(tmp_path)
    try:
        restored._load_project.click()
        assert "design:PVC" in window.warnings[-1]
        assert "unavailable" in window.warnings[-1]
        assert restored._current_project_path is None
        assert not restored.statusBar().currentMessage().startswith("Project loaded")
    finally:
        restored.deleteLater()


def test_legacy_project_warns_about_unsaved_design(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_path = tmp_path / "legacy.eopl"
    project_path.write_text(json.dumps({
        "version": 1, "network_file": str(SAMPLE), "min_pressure": 15,
        "max_velocity": 2.5, "demand_mode": "peak_pattern", "confirming_pattern": False,
    }), encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args: (str(project_path), ""))
    window._load_project.click()
    assert window._design_tab._min_pressure.text() == "15"
    assert window._design_tab._max_velocity.text() == "2.5"
    assert window._network_tab._peak.isChecked()
    assert "did not save pipe-set allocations" in window.warnings[-1]


def test_project_with_changed_diameter_does_not_replace_selection(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_path = tmp_path / "changed.eopl"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(project_path), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args: (str(project_path), ""))
    store = window._catalog_tab._store
    store.save("PVC", PipeCatalog("USD", (
        CatalogEntry("PVC", 100, 130, 10), CatalogEntry("PVC", 200, 130, 20),
    ), "mm"))
    window.load_model(str(SAMPLE))
    design = window._design_tab
    design._table.cellWidget(0, 7).findChild(QRadioButton).setChecked(True)
    design._table.cellWidget(0, 8).setCurrentIndex(1)
    window._save_project.click()
    store.save("PVC", PipeCatalog("USD", (CatalogEntry("PVC", 100, 130, 10),), "mm"))

    restored = new_window(tmp_path)
    try:
        restored._load_project.click()
        assert "Saved diameter for pipe P1 is unavailable" in window.warnings[-1]
        assert restored._current_project_path is None
    finally:
        restored.deleteLater()


def test_optimization_technique_defaults_and_control_states(window: MainWindow) -> None:
    tab = window._optimize_tab
    expected = {
        "S2OGA": (100, 500, 0.85, 80, True, True),
        "S2ODE": (50, 300, 0.65, 80, False, True),
        "S2OPS": (60, 400, 0.65, 100, False, False),
        "S2OML": (40, 150, 0.65, 40, False, False),
    }

    assert tab._engine.count() == 4
    assert [tab._engine.itemData(index) for index in range(tab._engine.count())] == list(expected)
    assert tab._engine.itemText(0) == "S2OGA (Genetic Algorithm)"
    for algorithm, values in expected.items():
        tab._engine.setCurrentIndex(tab._engine.findData(algorithm))
        population, generations, crossover, stall, ga_enabled, crossover_enabled = values
        assert tab._population.value() == population
        assert tab._generations.value() == generations
        assert tab._crossover.value() == crossover
        assert tab._stall.value() == stall
        assert tab._tournament.value() == 2
        assert tab._mutation.value() == 0.50
        assert tab._gene.value() == 0.0
        assert tab._elite.value() == (2 if algorithm == "S2OGA" else 0)
        assert tab._tournament.isEnabled() is ga_enabled
        assert tab._mutation.isEnabled() is ga_enabled
        assert tab._gene.isEnabled() is ga_enabled
        assert tab._elite.isEnabled() is ga_enabled
        assert tab._crossover.isEnabled() is crossover_enabled
        assert tab._population.isEnabled()
        assert tab._generations.isEnabled()
        assert tab._stall.isEnabled()
        assert tab._seed.isEnabled()
        assert tab._seed_largest.isEnabled()
        assert tab._seed_largest.isChecked()
        assert tab._implement_telescoping.isChecked()
        assert tab.settings().algorithm == algorithm
        assert tab.settings().implement_telescoping

    tab._implement_telescoping.setChecked(False)
    assert not tab.settings().implement_telescoping
    tab._implement_telescoping.setChecked(True)


def test_pause_button_toggles_resume_label(window: MainWindow) -> None:
    tab = window._optimize_tab
    assert tab._pause.text() == "Pause"
    tab.set_state(ready=True, running=True)
    assert tab._pause.isEnabled()
    tab.set_paused(True)
    assert tab._pause.text() == "Start"
    tab.set_paused(False)
    assert tab._pause.text() == "Pause"
    tab.set_state(ready=True, running=False)
    assert not tab._pause.isEnabled()


def test_help_opens_packaged_pdf(window: MainWindow, monkeypatch: pytest.MonkeyPatch) -> None:
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url) or True)
    window._help.click()
    assert len(opened) == 1
    assert Path(opened[0].toLocalFile()) == ROOT / "src" / "epanet_opl" / "epanet_opl_help.pdf"
    assert not window.warnings


def test_help_reports_missing_pdf(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "is_file", lambda _path: False)
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda _url: pytest.fail("unexpected open"))
    window._help.click()
    assert "user manual was not found" in window.warnings[-1]


def test_help_reports_failed_open(window: MainWindow, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "is_file", lambda _path: True)
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda _url: False)
    window._help.click()
    assert "Could not open the user manual" in window.warnings[-1]


def test_catalog_sections_show_saved_sets_and_keep_new_draft(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    window.load_model(str(SAMPLE))
    tab = window._catalog_tab
    design = PipeCatalog("USD", (CatalogEntry("PVC", 100, 130, 10),), "mm")
    tab._store.save("Design A", design)
    tab._existing_store.save(
        ExistingPipeSet("Existing A", (CatalogEntry("CI", 5, 90, 0),), "in")
    )
    tab._refresh_sets()
    window._tabs.setCurrentWidget(tab)
    window.show()
    QApplication.processEvents()

    sections = {box.title(): box for box in tab.findChildren(QGroupBox)}
    available = sections["Available pipe set"]
    new = sections["Add new pipe set"]
    assert available.geometry().bottom() < new.geometry().top()
    assert tab._sets.parentWidget() is available
    assert tab._available_table.parentWidget() is available
    assert tab._name.parentWidget() is new and tab._table.parentWidget() is new
    assert tab._available_table.editTriggers() == tab._available_table.EditTrigger.NoEditTriggers
    for label in ("Import file…", "Import CSV…", "Import workbook…", "Delete set", "Save as…"):
        assert tab._mode_buttons[label].parentWidget() is available
    for label in ("New set", "Existing set", "Save", "Export file…", "Excel template…"):
        assert tab._mode_buttons[label].parentWidget() is new

    tab._name.setText("Draft")
    tab._currency.setText("EUR")
    tab.add_row("DI", "150", "100", "20")
    tab._on_selected(tab._sets.findText("Design A"))
    assert tab._available_table.item(0, 0).text() == "PVC"
    tab._on_selected(tab._sets.findText("Existing: Existing A"))
    assert tab._available_table.item(0, 0).text() == "CI"
    assert tab._available_table.item(0, 3).text() == "0"
    assert tab._available_table.horizontalHeaderItem(1).text() == "Diameter (in)"
    assert tab._table.horizontalHeaderItem(2).text() == "Diameter (mm)"
    assert tab._name.text() == "Draft" and tab._currency.text() == "EUR"
    assert tab._table.item(0, 1).text() == "DI" and tab.is_dirty


def test_new_set_uses_entered_name_without_a_naming_dialog(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    window.load_model(str(SAMPLE))
    tab = window._catalog_tab
    tab._name.setText("Entered name")
    tab._new_existing_set()
    assert tab._name.text() == "Entered name"
    tab.add_row("CI", "125", "90", "0")
    monkeypatch.setattr(
        QInputDialog, "getText", lambda *_args, **_kwargs: pytest.fail("unexpected naming dialog")
    )
    assert tab._save()
    assert tab._existing_store.load("Entered name").entries[0].diameter == 125
    assert tab.current_set == "Entered name"
    assert tab._available_table.item(0, 0).text() == "CI"


def test_available_catalog_units_are_independent_of_network(window: MainWindow) -> None:
    tab = window._catalog_tab
    tab.set_units("in", "D-W, mm", "D-W")
    assert tab._currency.text() == "USD"
    tab._name.setText("US steel")
    tab._currency.setText("USD")
    tab.add_row("Steel", "4", "0.1524", "12.123456789012345")
    assert tab._save()
    saved = tab._store.load("US steel")
    assert (saved.diameter_unit, saved.roughness_formula, saved.cost_unit) == ("in", "D-W", "ft")
    assert saved.entries[0].cost_per_metre == pytest.approx(12.123456789012345 / 0.3048)
    assert saved.entries[0].cost_per_foot == 12.123456789012345
    tab._show(None, None, False)
    tab.set_units("mm", "H-W C", "H-W")
    assert [tab._available_table.horizontalHeaderItem(i).text() for i in range(1, 4)] == [
        "Diameter (in)", "Roughness (D-W, mm)", "Cost per foot",
    ]
    assert tab._available_table.item(0, 2).text() == "0.1524"
    assert tab._available_table.item(0, 3).text() == "12.123456789012344"
    assert [tab._table.horizontalHeaderItem(i).text() for i in range(2, 5)] == [
        "Diameter (mm)", "Roughness (H-W C)", "Cost per metre",
    ]


def test_existing_sets_can_coexist_across_units_and_dw_converts_for_us(window: MainWindow) -> None:
    window.load_model(str(SAMPLE))
    network = window._network
    assert network is not None
    network = replace(network, options=replace(network.options, flow_units="GPM", headloss_formula="D-W"))
    design = window._design_tab
    design.set_network(network, unit_labels("GPM"))
    us_set = ExistingPipeSet("US", (CatalogEntry("Steel", 4, 0.1524, 0),), "in", "D-W", "ft")
    metric_set = ExistingPipeSet("Metric", (CatalogEntry("CI", 100, 130, 0),), "mm")
    window._catalog_tab._existing_store.save(us_set)
    window._catalog_tab._existing_store.save(metric_set)
    assert set(window._catalog_tab.existing_pipe_sets()) == {"US", "Metric"}
    catalog = PipeCatalog("USD", (CatalogEntry("Steel", 4, 0.1524, 10),), "in", "D-W", "ft")
    design.set_pipe_sets({"New": catalog}, {"US": us_set, "Metric": metric_set}, "New")
    design._add_allocation_row()
    design._alloc_table.item(1, 0).setText("P3")
    combo = design._alloc_table.cellWidget(1, 1)
    combo.setCurrentIndex(combo.findData("existing:US"))
    diameter = design._existing_table.cellWidget(0, 3)
    diameter.setCurrentIndex(diameter.findData(4.0))
    assert design.fixed_pipe_settings()["P3"] == PipeSetting(4, pytest.approx(0.5))
    assert not any("roughness" in problem for problem in design.evaluation_problems())
    combo.setCurrentIndex(combo.findData("existing:Metric"))
    assert any("roughness" in problem for problem in design.evaluation_problems())


def test_us_network_requires_usd_per_foot_without_changing_saved_prices(window: MainWindow) -> None:
    window.load_model(str(SAMPLE))
    network = window._network
    assert network is not None
    network = replace(network, options=replace(network.options, flow_units="GPM"))
    design = window._design_tab
    design.set_network(network, unit_labels("GPM"))
    legacy = PipeCatalog("EUR", (CatalogEntry("PVC", 4, 130, 10),), "in")
    design.set_pipe_sets({"Legacy": legacy}, {}, "Legacy")
    problems = design.evaluation_problems()
    assert any("cost per m" in problem for problem in problems)
    assert any("must use USD" in problem for problem in problems)
    assert legacy.entries[0].cost_per_metre == 10


def create_catalog_workbook(
    path: Path, sets: list[tuple[str, str, int, str]]
) -> None:
    workbook = Workbook()
    workbook.remove(workbook.active)
    for sheet_name, set_name, cost, effective_date in sets:
        sheet = workbook.create_sheet(sheet_name)
        sheet.append(["Set name", set_name])
        sheet.append(["Currency code", "USD"])
        sheet.append(["Diameter unit", "mm"])
        sheet.append(["Price effective date", effective_date])
        sheet.append([])
        sheet.append(["Material", "Diameter", "Roughness", "Cost per metre"])
        sheet.append(["DI", 100, 130, cost])
        sheet.append(["DI", 150, 130, cost + 5])
    workbook.save(path)


def test_pipe_set_is_saved_and_autoloaded_next_session(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    window.load_model(str(SAMPLE))
    fill_catalog(window)
    assert window._catalog_tab.is_dirty
    window._catalog_tab._name.setText("PVC 2026")
    window._catalog_tab._save()
    assert not window._catalog_tab.is_dirty and window._catalog_tab.current_set == "PVC 2026"

    second = new_window(window.tmp_path)  # type: ignore[attr-defined]
    assert second._catalog_tab.current_set == "PVC 2026"
    second.load_model(str(SAMPLE))
    catalog = second._catalog_tab._store.load("PVC 2026")
    assert [e.diameter for e in catalog.entries] == [100, 200, 400]
    assert catalog.currency == "USD" and catalog.diameter_unit == "mm"
    assert second._catalog_tab._available_table.item(0, 0).text() == "PVC"


def test_existing_sets_use_catalog_table_and_lock_zero_cost(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    window.load_model(str(SAMPLE))
    tab = window._catalog_tab
    tab._new_existing_set()
    tab.add_row("Cast iron", "125", "90", "999")
    tab.add_row("Ductile iron", "200", "80", "1")

    assert tab.current_is_existing
    assert not tab._currency.isEnabled()
    for row in range(3):
        cost_item = tab._table.item(row, 4)
        assert cost_item.text() == "0"
        assert not cost_item.flags() & Qt.ItemFlag.ItemIsEditable

    answer_dialogs(monkeypatch, "Existing iron")
    assert tab._save_as()
    pipe_set = tab._existing_store.load("Existing iron")
    assert [entry.diameter for entry in pipe_set.entries] == [125, 200]
    assert all(entry.cost_per_metre == 0 for entry in pipe_set.entries)
    window._refresh_catalog()
    allocation_set = window._design_tab._alloc_table.cellWidget(0, 1)
    assert allocation_set.findData("existing:Existing iron") >= 0


def test_editing_and_saving_updates_the_inventory_file(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    window.load_model(str(SAMPLE))
    fill_catalog(window)
    tab = window._catalog_tab
    tab._name.setText("Main set")
    tab._save()
    tab.add_row("PVC", "600", "130", "90")
    assert tab.is_dirty
    tab._save()
    second = new_window(window.tmp_path)  # type: ignore[attr-defined]
    assert [e.diameter for e in second._catalog_tab._store.load("Main set").entries] == [100, 200, 400, 600]


def test_catalog_cells_and_headers_are_center_aligned(window: MainWindow) -> None:
    window.load_model(str(SAMPLE))
    tab = window._catalog_tab
    tab.add_row("PVC", "100", "130", "10")

    assert tab._table.horizontalHeader().defaultAlignment() & Qt.AlignmentFlag.AlignCenter
    assert [
        tab._table.item(0, column).textAlignment() & Qt.AlignmentFlag.AlignCenter
        for column in range(tab._table.columnCount())
    ] == [Qt.AlignmentFlag.AlignCenter] * tab._table.columnCount()


def test_catalog_rows_inherit_material_and_preserve_user_overrides(window: MainWindow) -> None:
    tab = window._catalog_tab
    table = tab._table
    assert table.rowCount() == 1
    assert [table.horizontalHeaderItem(i).text() for i in (0, 1)] == ["New/Existing", "Material"]
    assert table.item(0, 0).text() == "New"
    assert not table.item(0, 0).flags() & Qt.ItemFlag.ItemIsEditable
    table.item(0, 1).setText("PVC")
    assert table.rowCount() == 2
    assert table.item(1, 0).text() == "New"
    assert table.item(1, 1).text() == "PVC"
    table.item(1, 1).setText("DI")
    assert table.rowCount() == 3
    table.item(0, 1).setText("HDPE")
    assert table.item(1, 1).text() == "DI"
    assert table.item(2, 1).text() == "HDPE"
    assert tab._row_is_empty(2)


def test_catalog_type_switch_preserves_rows_and_restores_new_costs(window: MainWindow) -> None:
    tab = window._catalog_tab
    tab._name.setText("My pipes")
    tab._currency.setText("USD")
    tab.add_row("PVC", "100", "130", "12")
    tab.add_row("PVC", "200", "130", "24")
    tab._mode_buttons["Existing set"].click()
    assert tab._name.text() == "My pipes"
    assert [tab._table.item(row, 0).text() for row in range(3)] == ["Existing"] * 3
    assert [tab._table.item(row, 4).text() for row in range(3)] == ["0"] * 3
    assert tab._table.item(0, 1).text() == "PVC"
    assert not tab._table.item(0, 4).flags() & Qt.ItemFlag.ItemIsEditable
    tab._mode_buttons["New set"].click()
    assert [tab._table.item(row, 0).text() for row in range(3)] == ["New"] * 3
    assert [tab._table.item(row, 4).text() for row in range(2)] == ["12", "24"]
    assert tab._currency.text() == "USD"
    assert tab._table.item(0, 4).flags() & Qt.ItemFlag.ItemIsEditable


@pytest.mark.parametrize("existing", [False, True])
def test_catalog_tab_key_reaches_new_automatic_row(window: MainWindow, existing: bool) -> None:
    window.load_model(str(SAMPLE))
    tab = window._catalog_tab
    if existing:
        tab._mode_buttons["Existing set"].click()
    window._tabs.setCurrentWidget(tab)
    window.show()
    table = tab._table
    table.setCurrentCell(0, 1)
    table.setFocus()
    QApplication.processEvents()
    QTest.keyClicks(table, "P")
    QTest.keyClicks(QApplication.focusWidget(), "VC")
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Tab)
    QApplication.processEvents()
    assert table.rowCount() == 2
    assert table.item(1, 1).text() == "PVC"
    for text in (["100", "130"] if existing else ["100", "130", "12"]):
        QTest.keyClicks(QApplication.focusWidget(), text)
        QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Tab)
        QApplication.processEvents()
    assert table.currentRow() == 1
    assert table.currentColumn() == 1
    assert table.item(1, 0).text() == ("Existing" if existing else "New")


@pytest.mark.parametrize("choice", ["Cancel", "Save", "Save and Clear"])
def test_catalog_save_dialog_choices(window: MainWindow, choice: str) -> None:
    window.load_model(str(SAMPLE))
    tab = window._catalog_tab
    tab._name.setText("My pipes")
    tab._currency.setText("USD")
    tab.add_row("PVC", "100", "130", "12")
    seen = []

    def choose() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QMessageBox)
        seen.extend(button.text().replace("&", "") for button in dialog.buttons())
        next(button for button in dialog.buttons() if button.text().replace("&", "") == choice).click()

    QTimer.singleShot(0, choose)
    tab._mode_buttons["Save"].click()
    assert set(seen) == {"Cancel", "Save", "Save and Clear"}
    if choice == "Cancel":
        assert tab._store.names() == []
        assert tab.is_dirty and tab._name.text() == "My pipes"
        assert tab._table.item(0, 1).text() == "PVC"
    else:
        assert [entry.diameter for entry in tab._store.load("My pipes").entries] == [100]
        assert tab.current_set == "My pipes"
        assert tab._available_table.item(0, 0).text() == "PVC"
        if choice == "Save":
            assert tab._name.text() == "My pipes"
            assert tab._table.item(0, 1).text() == "PVC"
            assert not tab.is_dirty
        else:
            assert tab._name.text() == "" and tab._currency.text() == ""
            assert tab._table.rowCount() == 1 and tab._table.item(0, 0).text() == "New"
            assert tab._table.item(0, 1).text() == "" and not tab.is_dirty


def test_save_and_clear_does_not_clear_invalid_draft(window: MainWindow) -> None:
    tab = window._catalog_tab
    tab._name.setText("Incomplete")
    tab._table.item(0, 1).setText("PVC")

    def choose_clear() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QMessageBox)
        next(button for button in dialog.buttons() if button.text() == "Save and Clear").click()

    QTimer.singleShot(0, choose_clear)
    tab._mode_buttons["Save"].click()
    assert tab._store.names() == []
    assert tab._name.text() == "Incomplete"
    assert tab._table.item(0, 1).text() == "PVC"
    assert window.warnings


def test_save_and_clear_existing_set_starts_new_draft(window: MainWindow) -> None:
    window.load_model(str(SAMPLE))
    tab = window._catalog_tab
    tab._name.setText("Existing pipes")
    tab._mode_buttons["Existing set"].click()
    tab.add_row("CI", "125", "90", "")

    def choose_clear() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QMessageBox)
        next(button for button in dialog.buttons() if button.text() == "Save and Clear").click()

    QTimer.singleShot(0, choose_clear)
    tab._mode_buttons["Save"].click()
    assert [entry.diameter for entry in tab._existing_store.load("Existing pipes").entries] == [125]
    assert tab._sets.currentText() == "Existing: Existing pipes"
    assert not tab.current_is_existing and tab._table.item(0, 0).text() == "New"
    assert tab._name.text() == "" and tab._table.rowCount() == 1


def test_catalog_export_buttons_share_row_with_add_and_remove(window: MainWindow) -> None:
    tab = window._catalog_tab
    window._tabs.setCurrentWidget(tab)
    window.show()
    QApplication.processEvents()
    buttons = {button.text(): button for button in tab.findChildren(QPushButton)}
    row = [buttons[name] for name in ("Add row", "Remove selected rows", "Export file…", "Excel template…")]
    assert len({button.geometry().center().y() for button in row}) == 1
    assert row[1].geometry().right() < row[2].geometry().left()


def test_allocation_checkboxes_are_centered_and_clickable(window: MainWindow) -> None:
    window.load_model(str(SAMPLE))
    window._tabs.setCurrentIndex(2)
    window.show()
    design = window._design_tab
    design._add_allocation_row()
    table = design._alloc_table
    table.setColumnWidth(2, 120)
    table.setColumnWidth(3, 120)
    QApplication.processEvents()

    for column in (2, 3):
        index = table.model().index(1, column)
        cell = table.visualRect(index)
        option = QStyleOptionViewItem()
        option.rect = cell
        table.itemDelegateForIndex(index).initStyleOption(option, index)
        indicator = table.style().subElementRect(
            QStyle.SubElement.SE_ItemViewItemCheckIndicator, option, table
        )
        assert indicator.center() == cell.center()
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=indicator.center())
        assert table.item(1, column).checkState() == Qt.CheckState.Checked

    assert table.item(0, 2).checkState() == Qt.CheckState.Unchecked
    assert design._allocation_rows()[1].is_default
    assert design._allocation_rows()[1].is_existing


def test_save_as_creates_a_copy_and_keeps_original_pipe_set(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    window.load_model(str(SAMPLE))
    fill_catalog(window)
    tab = window._catalog_tab
    tab._name.setText("Original")
    assert tab._save()
    original = tab._store.load("Original")

    tab._table.item(0, 4).setText("99")
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_k: ("Copy", True))
    assert tab._save_as()

    assert tab.current_set == "Copy"
    assert 'Design pipe set: “Copy”' in tab._state.text()
    assert tab._store.load("Original") == original
    assert tab._store.load("Copy").entries[0].cost_per_metre == 99


def test_unsaved_pipe_set_state_is_bold_and_tracks_set_type(window: MainWindow) -> None:
    tab = window._catalog_tab

    assert tab._state.text() == "New pipe set: <b>unsaved</b>"
    assert tab._state.textFormat() == Qt.TextFormat.RichText

    tab._mode_buttons["Existing set"].click()

    assert tab._state.text() == "Existing pipe set: <b>unsaved</b>"


def test_save_as_cannot_overwrite_the_active_pipe_set(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    window.load_model(str(SAMPLE))
    fill_catalog(window)
    tab = window._catalog_tab
    tab._name.setText("Active set")
    assert tab._save()
    original = tab._store.load("Active set")

    tab._table.item(0, 4).setText("99")
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_k: ("Active set", True))
    assert not tab._save_as()

    assert tab._store.load("Active set") == original
    assert "different name" in window.warnings[-1]


def test_user_can_switch_between_sets_and_start_a_new_one(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    window.load_model(str(SAMPLE))
    tab = window._catalog_tab
    fill_catalog(window)
    tab._name.setText("Set A")
    tab._save()
    tab._new_set()
    assert tab.current_set == "Set A" and tab._table.rowCount() == 1
    tab._currency.setText("EUR")
    tab.add_row("DI", "150", "0.1", "55")
    tab._name.setText("Set B")
    tab._save()
    assert tab._sets.count() == 2
    tab._on_selected(tab._sets.findText("Set A"))
    assert tab.current_set == "Set A" and tab._currency.text() == "EUR"
    assert tab._available_details.text().startswith("Design pipe set: Set A")


def test_switching_available_sets_keeps_the_new_set_draft(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    window.load_model(str(SAMPLE))
    tab = window._catalog_tab
    fill_catalog(window)
    tab._name.setText("Set A")
    tab._save()
    tab._new_set()
    tab.add_row("DI", "150", "0.1", "55")
    tab._currency.setText("EUR")
    tab._name.setText("Set B")
    tab._save()
    tab.add_row("DI", "250", "0.1", "75")
    tab._on_selected(tab._sets.findText("Set A"))
    assert tab.current_set == "Set A" and tab._table.rowCount() == 3 and tab.is_dirty
    assert tab._name.text() == "Set B" and tab._currency.text() == "EUR"
    assert tab._available_table.item(0, 0).text() == "PVC"
    assert tab._table.item(0, 1).text() == "DI"


@pytest.mark.parametrize(
    "button",
    [
        "Import file…", "Import CSV…", "Import workbook…", "Delete set", "Save as…",
        "New set", "Existing set", "Save", "Export file…", "Excel template…",
    ],
)
def test_catalog_actions_keep_saved_allocation_options_with_incomplete_draft(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, button: str
) -> None:
    window.load_model(str(SAMPLE))
    tab = window._catalog_tab
    for name in ("PVC", "DI"):
        tab._store.save(name, PipeCatalog("USD", (CatalogEntry(name, 100, 130, 10),), "mm"))
    tab._refresh_sets()
    tab._open_set("PVC")
    window._tabs.setCurrentIndex(2)
    combo = window._design_tab._alloc_table.cellWidget(0, 1)
    combo.setCurrentIndex(combo.findData("design:PVC"))
    window._tabs.setCurrentIndex(1)
    tab._currency.setText("USD")  # An incomplete new draft, separate from saved sets.
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.No)
    monkeypatch.setattr(QMessageBox, "information", lambda *_a, **_k: None)
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_k: ("", False))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_k: ("", ""))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_k: ("", ""))
    monkeypatch.setattr(QMessageBox, "exec", lambda _box: 0)
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: box.button(QMessageBox.StandardButton.Cancel))
    tab._mode_buttons[button].click()
    window._tabs.setCurrentIndex(2)

    assert combo.findData("design:PVC") >= 0
    assert combo.findData("design:DI") >= 0
    assert combo.currentData() == "design:PVC"
    assert "Catalog problem" in window._design_tab._notice.text()


def test_incomplete_edits_preserve_allocation_selection_until_fixed(window: MainWindow) -> None:
    window.load_model(str(SAMPLE))
    tab = window._catalog_tab
    fill_catalog(window)
    design = window._design_tab
    combo = design._alloc_table.cellWidget(0, 1)
    assert combo.currentData() == "design:Unsaved pipe set"
    tab._table.item(0, 2).setText("")
    assert combo.currentData() == "design:Unsaved pipe set"
    assert "Catalog problem" in design._notice.text()
    assert "Catalog problem" in design._catalog_status.text()
    assert "Catalog problem" in design.evaluation_problems()[0]
    assert window._prepare() is None
    assert "Catalog problem" in window.warnings[-1]
    tab._table.item(0, 2).setText("100")
    assert combo.currentData() == "design:Unsaved pipe set"
    assert combo.findData("design:Unsaved pipe set") >= 0
    assert design._notice.text() == ""


@pytest.mark.parametrize("button", ["Import file…", "Import CSV…", "Import workbook…"])
def test_cancelled_import_dialog_keeps_allocation_choices(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, button: str
) -> None:
    window.load_model(str(SAMPLE))
    tab = window._catalog_tab
    for name in ("PVC", "DI"):
        tab._store.save(name, PipeCatalog("USD", (CatalogEntry(name, 100, 130, 10),), "mm"))
    tab._refresh_sets()
    tab._open_set("PVC")
    window._tabs.setCurrentIndex(2)
    combo = window._design_tab._alloc_table.cellWidget(0, 1)
    combo.setCurrentIndex(combo.findData("design:PVC"))
    window._tabs.setCurrentIndex(1)
    calls = []
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *_a, **_k: (calls.append(True) or "", "")
    )
    tab._mode_buttons[button].click()
    window._tabs.setCurrentIndex(2)
    assert calls == [True]
    assert combo.currentData() == "design:PVC"
    assert combo.findData("design:DI") >= 0


def test_add_and_remove_incomplete_row_keep_saved_allocation_options(window: MainWindow) -> None:
    window.load_model(str(SAMPLE))
    tab = window._catalog_tab
    tab._store.save("PVC", PipeCatalog("USD", (CatalogEntry("PVC", 100, 130, 10),), "mm"))
    tab._refresh_sets()
    tab._open_set("PVC")
    buttons = {button.text(): button for button in tab.findChildren(QPushButton)}
    buttons["Add row"].click()
    tab._table.item(0, 1).setText("Partial")
    combo = window._design_tab._alloc_table.cellWidget(0, 1)
    assert combo.findData("design:PVC") >= 0
    assert "Catalog problem" in window._design_tab._catalog_status.text()
    tab._table.selectRow(0)
    buttons["Remove selected rows"].click()
    assert combo.findData("design:PVC") >= 0


def test_invalid_draft_does_not_replace_selected_unsaved_set_with_saved_set(
    window: MainWindow,
) -> None:
    window.load_model(str(SAMPLE))
    tab = window._catalog_tab
    tab._store.save("Saved", PipeCatalog("USD", (CatalogEntry("PVC", 100, 130, 10),), "mm"))
    fill_catalog(window)
    combo = window._design_tab._alloc_table.cellWidget(0, 1)
    combo.setCurrentIndex(combo.findData("design:Unsaved pipe set"))
    tab._table.item(0, 2).setText("")
    assert combo.currentData() == "design:Unsaved pipe set"
    assert "unavailable" in combo.currentText()
    assert combo.findData("design:Saved") >= 0
    tab._table.item(0, 2).setText("100")
    assert combo.currentData() == "design:Unsaved pipe set"
    assert "unavailable" not in combo.currentText()


def test_invalid_draft_preserves_forced_and_existing_diameters(window: MainWindow) -> None:
    window.load_model(str(SAMPLE))
    tab = window._catalog_tab
    tab._existing_store.save(
        ExistingPipeSet("Old", (CatalogEntry("CI", 125, 90, 0),), "mm")
    )
    fill_catalog(window)
    design = window._design_tab
    default_combo = design._alloc_table.cellWidget(0, 1)
    default_combo.setCurrentIndex(default_combo.findData("design:Unsaved pipe set"))
    design._add_allocation_row()
    design._alloc_table.item(1, 0).setText("P3")
    combo = design._alloc_table.cellWidget(1, 1)
    combo.setCurrentIndex(combo.findData("existing:Old"))
    design._existing_table.cellWidget(0, 3).setCurrentIndex(1)
    p1 = next(row for row in range(design._table.rowCount()) if design._table.item(row, 0).text() == "P1")
    design._table.cellWidget(p1, 7).findChild(QRadioButton).setChecked(True)
    design._table.cellWidget(p1, 8).setCurrentIndex(1)
    assert design._forced_dias["P1"] == 200
    assert design._existing_dias["P3"] == 125

    tab._table.item(0, 2).setText("")
    assert design._forced_dias["P1"] == 200
    assert design._existing_dias["P3"] == 125
    tab._table.item(0, 2).setText("100")
    assert design._forced_dias["P1"] == 200
    assert design._existing_dias["P3"] == 125
    assert design._existing_table.cellWidget(0, 3).currentData() == 125
    p1 = next(row for row in range(design._table.rowCount()) if design._table.item(row, 0).text() == "P1")
    assert design._table.cellWidget(p1, 8).currentData() == 200


def test_invalid_named_draft_does_not_replace_unsaved_forced_diameter(window: MainWindow) -> None:
    window.load_model(str(SAMPLE))
    tab = window._catalog_tab
    tab.add_row("PVC", "100", "130", "10")
    tab._currency.setText("USD")
    tab._name.setText("PVC")
    assert tab._save()
    tab.add_row("PVC", "200", "130", "20")
    design = window._design_tab
    p1 = next(row for row in range(design._table.rowCount()) if design._table.item(row, 0).text() == "P1")
    design._table.cellWidget(p1, 7).findChild(QRadioButton).setChecked(True)
    design._table.cellWidget(p1, 8).setCurrentIndex(1)
    tab._table.item(1, 2).setText("")
    assert design._forced_dias["P1"] == 200
    tab._table.item(1, 2).setText("200")
    assert design._forced_dias["P1"] == 200


def test_delete_removes_the_set_from_the_inventory(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    window.load_model(str(SAMPLE))
    fill_catalog(window)
    answer_dialogs(monkeypatch)
    window._catalog_tab._name.setText("Old set")
    window._catalog_tab._save()
    window._catalog_tab._delete_set()
    assert window._catalog_tab._store.names() == []
    assert window._catalog_tab.current_set is None


def test_set_with_other_diameter_unit_is_refused(window: MainWindow, monkeypatch: pytest.MonkeyPatch) -> None:
    window.load_model(str(SAMPLE))
    fill_catalog(window)
    window._catalog_tab._name.setText("Metric")
    window._catalog_tab._save()
    window._catalog_tab._data_unit = "in"
    window._catalog_tab._update_state()
    with pytest.raises(ValueError, match="model uses mm"):
        window._catalog_tab.catalog()
    assert "WARNING" in window._catalog_tab._note.text()


def test_invalid_set_names_and_invalid_tables_are_not_saved(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    window.load_model(str(SAMPLE))
    window._catalog_tab._name.setText("..\\evil")
    fill_catalog(window)
    window._catalog_tab._save()
    assert window._catalog_tab._store.names() == [] and window.warnings
    window._catalog_tab.add_row("PVC", "abc", "1", "1")
    window._catalog_tab._name.setText("Fine name")
    window._catalog_tab._save()
    assert window._catalog_tab._store.names() == []


def test_loads_sample_and_lists_pipes(window: MainWindow) -> None:
    window.load_model(str(SAMPLE))
    assert window._network is not None
    assert window._design_tab._table.rowCount() == 35
    assert "Total pipes: 35" in window._design_tab._totals.text()
    assert "Final multiplier" in window._network_tab._basis_text.text()


def test_review_column_widths_fit_requested_values_after_refresh_and_font_change(
    window: MainWindow,
) -> None:
    window.load_model(str(SAMPLE))
    window._tabs.setCurrentWidget(window._design_tab.review_page)
    window.show()
    table = window._design_tab._table
    examples = {
        0: ("P9999", "J9999"),
        1: ("P9999", "J9999"),
        2: ("P9999", "J9999"),
        3: ("9999.50 m",),
        5: ("1000 mm",),
        9: ("Closed",),
    }

    def check_widths() -> None:
        QApplication.processEvents()
        for column, values in examples.items():
            option = QStyleOptionViewItem()
            option.initFrom(table)
            option.rect = QRect(0, 0, table.columnWidth(column), table.rowHeight(0))
            option.features |= QStyleOptionViewItem.ViewItemFeature.HasDisplay
            text_rect = table.style().subElementRect(
                QStyle.SubElement.SE_ItemViewItemText, option, table
            )
            for value in values:
                assert text_rect.width() >= table.fontMetrics().horizontalAdvance(value)
        header = table.verticalHeader()
        option = QStyleOptionHeader()
        option.initFrom(header)
        option.rect = QRect(0, 0, header.width(), table.rowHeight(0))
        option.text = "9999"
        text_rect = header.style().subElementRect(QStyle.SubElement.SE_HeaderLabel, option, header)
        assert text_rect.width() >= header.fontMetrics().horizontalAdvance("9999")

    check_widths()
    font = table.font()
    font.setPointSize(font.pointSize() + 4)
    table.setFont(font)
    window._refresh_catalog()
    check_widths()
    window.resize(600, 760)
    check_widths()


def test_network_summary_separates_model_path_and_uses_model_length_units(
    window: MainWindow, tmp_path: Path
) -> None:
    window.load_model(str(SAMPLE))
    network = window._network
    assert network is not None
    tab = window._network_tab
    assert tab._path_label.text() == f"EPANET file: {SAMPLE}"
    assert f"{network.reservoir.head:g} m" in tab._summary.text()
    assert str(SAMPLE) not in tab._summary.text()
    assert "<span style=" in tab._summary.text()

    us_model = tmp_path / "us_model.inp"
    text = SAMPLE.read_text(encoding="utf-8-sig")
    assert "LPS" in text
    us_model.write_text(text.replace("LPS", "GPM"), encoding="utf-8")
    window.load_model(str(us_model))
    network = window._network
    assert network is not None and network.options.flow_units == "GPM"
    assert f"{network.reservoir.head:g} ft" in tab._summary.text()


def test_network_summary_displays_resolved_demands_patterns_and_physical_loops(
    window: MainWindow,
) -> None:
    result = parse_inp_text(make_inp(
        JUNCTIONS="J1 0 10 P\nJ2 0 5 P",
        RESERVOIRS="R&1 16",
        PIPES=(
            "P1 R&1 J1 100 200 130\n"
            "P2 J1 J2 100 150 130\n"
            "P3 R&1 J2 100 150 130 0 Closed"
        ),
        DEMANDS="J1 2 P\nJ1 3 P",
        PATTERNS="P 0.5 2\nP 1.5",
        OPTIONS="Units LPM\nHeadloss H-W\nPattern P\nDemand Multiplier 1.5\nDemand Model DDA",
    ))
    assert result.network is not None
    tab = window._network_tab
    tab.show_result("model.inp", result.network, result.report)
    document = QTextDocument()
    document.setHtml(tab._summary.text())
    text = document.toPlainText().replace("\xa0", " ")
    for expected in (
        "Network Summary", "Sources: 1", "ID: R&1", "Head: 16 m",
        "Junctions: 2", "Pipes: 3", "Independent loops (all pipes): 1",
        "Total base demand: 10 LPM", "Tanks: 0", "Hydraulic options",
        "Flow units: LPM", "Headloss formula: H-W", "Default pattern: P",
        "Maximum value of default pattern: 2", "Demand multiplier: 1.5",
        "Demand model: DDA",
    ):
        assert expected in text


def test_network_summary_shows_missing_default_pattern_and_clears_on_error(
    window: MainWindow,
) -> None:
    result = parse_inp_text(make_inp())
    assert result.network is not None
    tab = window._network_tab
    tab.show_result("model.inp", result.network, result.report)
    document = QTextDocument()
    document.setHtml(tab._summary.text())
    text = document.toPlainText().replace("\xa0", " ")
    assert "Independent loops (all pipes): 0" in text
    assert "Default pattern: 1 (not defined)" in text
    assert "Maximum value of default pattern: Not defined" in text

    invalid = parse_inp_text(make_inp(TANKS="T1 10 5 0 10 20"))
    assert invalid.network is None
    tab.show_result("invalid.inp", invalid.network, invalid.report)
    assert "The model is not usable" in tab._summary.text()
    assert "Hydraulic options" not in tab._summary.text()


def test_csv_import_fills_table(window: MainWindow, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    window.load_model(str(SAMPLE))
    csv_file = tmp_path / "pipes.csv"
    csv_file.write_text("Material,Diameter,Roughness,Cost\nPVC,100,130,10\nPVC,200,130,20\n", encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_k: (str(csv_file), ""))
    answer_dialogs(monkeypatch)
    catalog_tab = window._catalog_tab
    catalog_tab._currency.setText("USD")
    catalog_tab._import_csv()
    assert [e.diameter for e in catalog_tab.catalog().entries] == [100, 200]
    assert catalog_tab.catalog().currency == "USD" and catalog_tab.is_dirty
    csv_file.write_text("Material,Diameter\nPVC,100\n", encoding="utf-8")
    catalog_tab._import_csv()
    assert "missing" in window.warnings[-1]


def test_csv_import_retains_us_units_and_roughness(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tab = window._catalog_tab
    tab.set_units("in", "D-W, mm", "D-W")
    csv_file = tmp_path / "us.csv"
    csv_file.write_text(
        'Material,Diameter (in),"Roughness (D-W, mm)",Cost per foot\nSteel,4,0.1524,12\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_k: (str(csv_file), ""))
    tab._currency.setText("USD")
    tab._import_csv()
    tab._name.setText("CSV US")
    assert tab._save()
    saved = tab._store.load("CSV US")
    assert (saved.diameter_unit, saved.roughness_formula, saved.cost_unit) == ("in", "D-W", "ft")
    assert saved.entries[0].roughness == pytest.approx(0.1524)
    assert saved.display_cost(saved.entries[0]) == pytest.approx(12)


def test_import_workbook_saves_multiple_sets_and_skips_exact_duplicates(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    workbook_path = tmp_path / "sets.xlsx"
    create_catalog_workbook(
        workbook_path,
        [("DIK9", "DIK9", 10, "December 2026"), ("AC50", "AC50", 20, "June 2027")],
    )
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_k: (str(workbook_path), ""))
    messages: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, text: messages.append(text))

    catalog_tab = window._catalog_tab
    catalog_tab._import_workbook()

    assert catalog_tab._store.names() == ["AC50", "DIK9"]
    assert catalog_tab._store.load("DIK9").entries[0].cost_per_metre == 10
    assert "Imported 2 new set(s)" in messages[-1]

    workbook = load_workbook(workbook_path)
    sheet = workbook["DIK9"]
    header_row = next(
        row
        for row in range(1, sheet.max_row + 1)
        if sheet.cell(row, 1).value == "Material"
    )
    for column in range(1, 5):
        first = sheet.cell(header_row + 1, column).value
        sheet.cell(header_row + 1, column).value = sheet.cell(header_row + 2, column).value
        sheet.cell(header_row + 2, column).value = first
    workbook.save(workbook_path)
    workbook.close()
    catalog_tab._import_workbook()
    assert catalog_tab._store.names() == ["AC50", "DIK9"]
    assert "skipped 2" in messages[-1]


def test_import_workbook_lets_user_rename_or_replace_changed_set(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    original = tmp_path / "original.xlsx"
    changed = tmp_path / "changed.xlsx"
    create_catalog_workbook(original, [("DIK9", "DIK9", 10, "December 2026")])
    create_catalog_workbook(changed, [("DIK9", "DIK9", 100, "June 2027")])
    paths = iter([(str(original), ""), (str(changed), "")])
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_k: next(paths))
    messages: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, text: messages.append(text))
    catalog_tab = window._catalog_tab
    catalog_tab._import_workbook()

    monkeypatch.setattr(
        catalog_tab,
        "_resolve_workbook_conflict",
        lambda *_args: ("rename", "DIK9 - June 2027"),
    )
    catalog_tab._import_workbook()
    assert catalog_tab._store.load("DIK9").entries[0].cost_per_metre == 10
    assert catalog_tab._store.load("DIK9 - June 2027").entries[0].cost_per_metre == 100

    create_catalog_workbook(changed, [("DIK9", "DIK9", 200, "December 2027")])
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_k: (str(changed), ""))
    monkeypatch.setattr(catalog_tab, "_resolve_workbook_conflict", lambda *_args: ("replace", None))
    catalog_tab._import_workbook()
    assert catalog_tab._store.load("DIK9").entries[0].cost_per_metre == 200
    assert "replaced 1" in messages[-1]


def test_workbook_conflict_prompt_supports_skip_replace_rename_and_cancel(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    from epanet_opl.core.catalog_workbook import ImportedPipeSet

    incoming = ImportedPipeSet("DIK9", PipeCatalog("USD", (CatalogEntry("DI", 100, 130, 10),), "mm"), "June 2027")
    response = {"label": "Skip"}
    monkeypatch.setattr(
        QMessageBox,
        "exec",
        lambda box: next(button for button in box.buttons() if button.text() == response["label"]).click(),
    )
    catalog_tab = window._catalog_tab
    occupied = {"dik9"}
    assert catalog_tab._resolve_workbook_conflict(incoming, "DIK9", occupied) == ("skip", None)
    response["label"] = "Replace"
    assert catalog_tab._resolve_workbook_conflict(incoming, "DIK9", occupied) == ("replace", None)
    response["label"] = "Cancel import"
    assert catalog_tab._resolve_workbook_conflict(incoming, "DIK9", occupied) == ("cancel", None)
    response["label"] = "Rename…"
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_k: ("DIK9 - June 2027", True))
    assert catalog_tab._resolve_workbook_conflict(incoming, "DIK9", occupied) == (
        "rename", "DIK9 - June 2027"
    )


def test_exports_bundled_excel_template(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    destination = tmp_path / "template.xlsx"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_k: (str(destination), ""))
    window._catalog_tab._export_workbook_template()
    workbook = load_workbook(destination)
    assert workbook.sheetnames == ["PipeSetTemplate", "Instructions"]
    sheet = workbook["PipeSetTemplate"]
    assert sheet["B5"].value == "H-W"
    assert sheet["B7"].value == "New"
    assert "Roughness H-W C" in sheet["C8"].value
    assert "millifeet" in sheet["C8"].value
    assert "Existing" in sheet["D9"].value
    assert {str(dv.sqref): dv.formula1 for dv in sheet.data_validations.dataValidation} == {
        "B3": '"mm,in"', "B5": '"H-W,D-W"', "B6": '"m,ft"', "B7": '"New,Existing"',
    }
    workbook.close()


def test_import_workbook_saves_existing_set_and_resolves_conflicts(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from openpyxl import Workbook

    path = tmp_path / "existing.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Set name", "Old"])
    sheet.append(["Diameter unit", "in"])
    sheet.append(["Roughness formula", "D-W"])
    sheet.append(["Set type", "Existing"])
    sheet.append(["Material", "Diameter", "Roughness D-W (millifeet)", "Cost"])
    sheet.append(["Steel", 4, 0.5, 123])
    workbook.save(path)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_k: (str(path), ""))
    messages: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, text: messages.append(text))
    tab = window._catalog_tab
    tab._import_workbook()
    saved = tab._existing_store.load("Old")
    assert saved.entries[0].roughness == pytest.approx(0.1524)
    assert saved.entries[0].cost_per_metre == 0
    assert tab._store.names() == []
    tab._import_workbook()
    assert "skipped 1" in messages[-1]

    sheet["C6"] = 1
    workbook.save(path)
    monkeypatch.setattr(tab, "_resolve_workbook_conflict", lambda *_args: ("rename", "Old copy"))
    tab._import_workbook()
    assert tab._existing_store.load("Old copy").entries[0].roughness == pytest.approx(0.3048)
    monkeypatch.setattr(tab, "_resolve_workbook_conflict", lambda *_args: ("replace", None))
    tab._import_workbook()
    assert tab._existing_store.load("Old").entries[0].roughness == pytest.approx(0.3048)


def test_tabs_are_numbered_in_the_new_order(window: MainWindow) -> None:
    titles = [window._tabs.tabText(i) for i in range(window._tabs.count())]
    assert titles == [
        "1. Network", "2. Pipe catalog", "3. Pipe set allocation",
        "4. Review Pipes", "5. Design and evaluation", "6. Optimize",
    ]


def test_existing_pipes_and_set_dia_flow_into_review_table(window: MainWindow) -> None:
    window.load_model(str(SAMPLE))
    design = window._design_tab
    design.set_pipe_sets(
        {"PVC": PipeCatalog("USD", (CatalogEntry("PVC", 100, 130, 10), CatalogEntry("PVC", 200, 130, 20)), "mm")},
        {"Old": ExistingPipeSet("Old", (CatalogEntry("CI", 125, 90, 0), CatalogEntry("CI", 150, 95, 0)), "mm")},
        "PVC",
    )
    assert design._existing_table.rowCount() == 0
    design._add_allocation_row()
    design._alloc_table.item(1, 0).setText("P3, P4")
    design._alloc_table.cellWidget(1, 1).setCurrentIndex(design._alloc_table.cellWidget(1, 1).findData("existing:Old"))

    table = design._existing_table
    assert table.rowCount() == 2
    assert [table.item(r, 1).text() for r in range(2)] == ["P3", "P4"]
    assert table.item(0, 0).text() == "1" and table.item(0, 2).text() == "Existing: Old"
    with pytest.raises(ValueError, match="existing pipe P"):
        design.fixed_pipe_settings()
    assert any("P3" in p for p in design.evaluation_problems())
    table.cellWidget(0, 3).setCurrentIndex(table.cellWidget(0, 3).findData(150.0))
    table.cellWidget(1, 3).setCurrentIndex(table.cellWidget(1, 3).findData(125.0))
    assert design.fixed_pipe_settings() == {"P3": PipeSetting(150, 95), "P4": PipeSetting(125, 90)}

    review = design._table
    assert [review.horizontalHeaderItem(c).text() for c in range(review.columnCount())] == [
        "Pipe Id", "Start", "End", "Length", "New/Existing", "Dia.", "Pipe Set",
        "Dia. Option", "Set Dia.", "Status",
    ]
    p3 = next(r for r in range(review.rowCount()) if review.item(r, 0).text() == "P3")
    p1 = next(r for r in range(review.rowCount()) if review.item(r, 0).text() == "P1")
    pipe = next(pipe for pipe in window._network.pipes if pipe.id == "P1")
    assert review.item(p1, 1).text() == pipe.start_node
    assert review.item(p1, 2).text() == pipe.end_node
    assert review.item(p1, 3).text() == f"{pipe.length:g} {design._units.length}"
    assert review.item(p3, 4).text() == "E" and review.item(p3, 5).text() == "150 mm"
    assert review.cellWidget(p3, 7) is None
    assert review.item(p1, 4).text() == "N" and review.item(p1, 9).text() in {"Open", "Closed"}
    assert "New pipes: 33" in design._totals.text() and "Existing pipes: 2" in design._totals.text()
    assert "P3" not in design.resizable_pipe_ids() and "P1" in design.resizable_pipe_ids()

    # Forcing a diameter removes the pipe from the optimized list but keeps it costed.
    review.cellWidget(p1, 7).findChild(QRadioButton).setChecked(True)
    review.cellWidget(p1, 8).setCurrentIndex(1)
    assert "P1" not in design.resizable_pipe_ids()
    assert design.forced_entries()["P1"].diameter == 200
    assert "Set Dia. pipes: 1" in design._totals.text()
    design.set_pipe_sets(design._pipe_sets, design._existing_sets, "PVC")
    p1 = next(r for r in range(review.rowCount()) if review.item(r, 0).text() == "P1")
    assert review.cellWidget(p1, 8).currentData() == 200 and review.cellWidget(p1, 8).isEnabled()
    review.cellWidget(p1, 7).findChild(QRadioButton).setChecked(False)
    assert "P1" in design.resizable_pipe_ids() and not design.forced_entries()


def test_evaluation_only_reports_entry_mismatches(window: MainWindow) -> None:
    window.load_model(str(SAMPLE))
    fill_catalog(window)
    window._evaluate()
    assert "MISMATCHES FOUND" in window._design_tab._result.toPlainText()
    assert "minimum pressure" in window._design_tab._result.toPlainText().lower()
    window._design_tab._min_pressure.setText("10")
    window._network_tab._confirm.setChecked(True)
    window._evaluate()
    text = window._design_tab._result.toPlainText()
    assert "NO MISMATCHES FOUND" in text and "Pipes in network: 35" in text
    assert window._thread is None


def test_pipe_set_allocations_update_effective_pipe_types_and_catalog_options(
    window: MainWindow,
) -> None:
    window.load_model(str(SAMPLE))
    default_catalog = PipeCatalog(
        "USD",
        (CatalogEntry("PVC", 100, 130, 10), CatalogEntry("PVC", 200, 130, 20)),
        "mm",
    )
    alternate_catalog = PipeCatalog(
        "USD",
        (CatalogEntry("DI", 150, 110, 30), CatalogEntry("DI", 250, 110, 50), CatalogEntry("DI", 350, 110, 70)),
        "mm",
    )
    window._catalog_tab._store.save("PVC", default_catalog)
    window._catalog_tab._store.save("DI", alternate_catalog)
    window._catalog_tab._existing_store.save(
        ExistingPipeSet(
            "Old cast iron",
            (
                CatalogEntry("Cast iron", 125, 90, 0),
                CatalogEntry("Cast iron", 100, 100, 0),
            ),
            "mm",
        )
    )
    window._catalog_tab._refresh_sets()
    window._catalog_tab._open_set("PVC")
    window._refresh_catalog()

    design = window._design_tab
    assert design._alloc_table.item(0, 0).text() == "P1-P35"
    assert design._alloc_table.item(0, 4).text() == "35"
    assert design._allocation_rows()[0].is_default
    assert design._allocation_rows()[0].pipe_ids == ""
    design._alloc_table.cellWidget(0, 1).setCurrentIndex(
        design._alloc_table.cellWidget(0, 1).findData("design:PVC")
    )
    assert design.effective_pipe_sets()["P1"] == "design:PVC"
    design._add_allocation_row()
    design._alloc_table.item(1, 0).setText("P1-P2")
    design._alloc_table.cellWidget(1, 1).setCurrentIndex(
        design._alloc_table.cellWidget(1, 1).findData("design:DI")
    )

    assignments = design.effective_pipe_sets()
    assert assignments["P1"] == assignments["P2"] == "design:DI"
    assert assignments["P3"] == "design:PVC"
    p1_row = next(row for row in range(design._table.rowCount()) if design._table.item(row, 0).text() == "P1")
    p3_row = next(row for row in range(design._table.rowCount()) if design._table.item(row, 0).text() == "P3")
    assert design._table.item(p1_row, 6).text() == "Design: DI"
    assert design._table.cellWidget(p1_row, 8).count() == 3
    assert design._table.item(p3_row, 6).text() == "Design: PVC"
    assert design._table.cellWidget(p3_row, 8).count() == 2
    assert design.catalogs_for_pipes(["P1", "P3"]) == {
        "P1": alternate_catalog,
        "P3": default_catalog,
    }
    design._add_allocation_row()
    design._alloc_table.item(2, 0).setText("P3, P4")
    design._alloc_table.item(2, 3).setCheckState(Qt.CheckState.Checked)
    design._alloc_table.cellWidget(2, 1).setCurrentIndex(
        design._alloc_table.cellWidget(2, 1).findData("existing:Old cast iron")
    )
    assert design._alloc_table.item(2, 3).checkState() == Qt.CheckState.Checked
    assert design.effective_pipe_sets()["P3"] == "existing:Old cast iron"
    assert design._table.item(p3_row, 6).text() == "Existing: Old cast iron"
    assert design._table.item(p3_row, 4).text() == "E"
    assert design._table.cellWidget(p3_row, 7) is None
    assert "P3" not in design.resizable_pipe_ids()
    design._existing_table.cellWidget(0, 3).setCurrentIndex(
        design._existing_table.cellWidget(0, 3).findData(125.0)
    )
    design._existing_table.cellWidget(1, 3).setCurrentIndex(
        design._existing_table.cellWidget(1, 3).findData(100.0)
    )
    assert design.fixed_pipe_settings() == {
        "P3": PipeSetting(125, 90),
        "P4": PipeSetting(100, 100),
    }
    assert design.existing_pipe_set_names() == {
        "P3": "Old cast iron",
        "P4": "Old cast iron",
    }
    with pytest.raises(ValueError, match="P3"):
        design.catalogs_for_pipes(["P3"])


def test_pipe_allocation_default_range_and_counts_recalculate_immediately(
    window: MainWindow,
) -> None:
    window.load_model(str(SAMPLE))
    design = window._design_tab
    design.set_pipe_sets(
        {
            "PVC": PipeCatalog("USD", (CatalogEntry("PVC", 100, 130, 10),), "mm"),
            "DI": PipeCatalog("USD", (CatalogEntry("DI", 150, 110, 30),), "mm"),
        },
        {},
        "PVC",
    )
    assert design._alloc_table.item(0, 0).text() == "P1-P35"

    design._add_allocation_row()
    design._alloc_table.item(1, 0).setText("P19-P24")

    assert design._alloc_table.item(0, 0).text() == "P1-P18, P25-P35"
    assert design._alloc_table.item(0, 4).text() == "29"
    assert design._alloc_table.item(1, 0).text() == "P19-P24"
    assert design._alloc_table.item(1, 4).text() == "6"
    design._alloc_table.cellWidget(1, 1).setCurrentIndex(
        design._alloc_table.cellWidget(1, 1).findData("design:DI")
    )
    assert design.effective_pipe_sets()["P19"] == "design:DI"
    assert design._alloc_table.item(0, 0).text() == "P1-P18, P25-P35"


def test_allocation_status_only_shows_errors(window: MainWindow) -> None:
    window.load_model(str(SAMPLE))
    design = window._design_tab
    design.set_pipe_sets(
        {"PVC": PipeCatalog("USD", (CatalogEntry("PVC", 100, 130, 10),), "mm")},
        {},
        "PVC",
    )
    assert design._alloc_status.text() == ""

    design._add_allocation_row()
    assert "enter pipe IDs" in design._alloc_status.text()
    design._alloc_table.item(1, 0).setText("P19-P24")
    assert design._alloc_status.text() == ""

    design._alloc_table.item(1, 0).setText("P99")
    assert "no such pipe" in design._alloc_status.text()
    design._alloc_table.item(1, 0).setText("P1")
    assert design._alloc_status.text() == ""
    design._alloc_table.item(1, 2).setCheckState(Qt.CheckState.Checked)
    assert design._alloc_status.text() == ""
    design._alloc_table.selectRow(1)
    design._remove_allocation_rows()
    assert "exactly one allocation row must be marked as the default" in design._alloc_status.text()
    design._alloc_table.item(0, 2).setCheckState(Qt.CheckState.Checked)
    assert design._alloc_status.text() == ""


def test_pipe_id_range_formatting_preserves_gaps() -> None:
    assert _format_pipe_ids(
        [*(f"P{i}" for i in range(1, 25)), *(f"P{i}" for i in range(26, 36))]
    ) == "P1-P24, P26-P35"
    ids = [f"P{i}" for i in range(1, 239) if i not in (148, 149)]
    assert _format_pipe_ids(list(reversed(ids))) == "P1-P147, P150-P238"
    assert _format_pipe_ids(["P11", "P2", "P1", "P10", "Q2", "Q1", "Valve"]) == (
        "P1-P2, P10-P11, Q1-Q2, Valve"
    )


def test_default_allocation_shows_sorted_ranges_for_unsorted_network_with_gaps(
    window: MainWindow,
) -> None:
    window.load_model(str(SAMPLE))
    network = window._network
    assert network is not None
    pipe = network.pipes[0]
    ids = [f"P{i}" for i in range(238, 0, -1) if i not in (148, 149)]
    network = replace(network, pipes=tuple(replace(pipe, id=pipe_id) for pipe_id in ids))
    design = window._design_tab
    design.set_network(network, window._units)
    assert design._alloc_table.item(0, 0).text() == "P1-P147, P150-P238"
    assert design._alloc_table.item(0, 4).text() == "236"
    assert [design._table.item(row, 0).text() for row in range(147, 150)] == ["P150", "P151", "P152"]


def test_unsorted_network_shows_sorted_pipe_ids_and_keeps_pipe_controls(window: MainWindow) -> None:
    window.load_model(str(SAMPLE))
    original = window._network
    assert original is not None
    shuffled = replace(original, pipes=tuple(reversed(original.pipes)))
    design = window._design_tab
    design.set_pipe_sets(
        {"PVC": PipeCatalog("USD", (CatalogEntry("PVC", 100, 130, 10), CatalogEntry("PVC", 200, 130, 20)), "mm")},
        {"Old": ExistingPipeSet("Old", (CatalogEntry("CI", 125, 90, 0),), "mm")},
        "PVC",
    )
    design.set_network(shuffled, window._units)
    assert design._alloc_table.item(0, 0).text() == "P1-P35"
    review = design._table
    assert [review.item(row, 0).text() for row in range(review.rowCount())] == [
        f"P{i}" for i in range(1, 36)
    ]
    assert [pipe.id for pipe in shuffled.pipes] == [pipe.id for pipe in reversed(original.pipes)]

    design._add_allocation_row()
    design._alloc_table.item(1, 0).setText("P10, P2")
    combo = design._alloc_table.cellWidget(1, 1)
    combo.setCurrentIndex(combo.findData("existing:Old"))
    assert design._alloc_table.item(0, 0).text() == "P1, P3-P9, P11-P35"
    assert design._alloc_table.item(1, 0).text() == "P10, P2"
    assert [design._existing_table.item(row, 1).text() for row in range(2)] == ["P2", "P10"]
    design._existing_table.cellWidget(0, 3).setCurrentIndex(1)
    design._existing_table.cellWidget(1, 3).setCurrentIndex(1)
    assert design.fixed_pipe_settings()["P10"] == PipeSetting(125, 90)
    p3_row = next(row for row in range(review.rowCount()) if review.item(row, 0).text() == "P3")
    review.cellWidget(p3_row, 7).findChild(QRadioButton).setChecked(True)
    review.cellWidget(p3_row, 8).setCurrentIndex(1)
    assert design.forced_entries()["P3"].diameter == 200


def test_overlapping_pipe_set_assignments_block_design_resolution(window: MainWindow) -> None:
    window.load_model(str(SAMPLE))
    design = window._design_tab
    design.set_pipe_sets(
        {
            "PVC": PipeCatalog(
                "USD", (CatalogEntry("PVC", 100, 130, 10),), "mm"
            ),
            "DI": PipeCatalog(
                "USD", (CatalogEntry("DI", 150, 110, 30),), "mm"
            ),
        },
        {},
        "PVC",
    )
    design._add_allocation_row()
    design._alloc_table.item(1, 0).setText("P1-P3")
    design._alloc_table.cellWidget(1, 1).setCurrentIndex(
        design._alloc_table.cellWidget(1, 1).findData("design:DI")
    )
    design._add_allocation_row()
    design._alloc_table.item(2, 0).setText("P3")
    design._alloc_table.cellWidget(2, 1).setCurrentIndex(
        design._alloc_table.cellWidget(2, 1).findData("design:PVC")
    )

    with pytest.raises(ValueError, match="P3 is assigned more than once"):
        design.effective_pipe_sets()
    assert "P3 is assigned more than once" in design._alloc_status.text()


def test_invalid_pipe_set_allocation_blocks_run(window: MainWindow) -> None:
    window.load_model(str(SAMPLE))
    fill_catalog(window)
    window._dll.setText(str(ROOT / "missing.dll"))
    window._design_tab._min_pressure.setText("10")
    design = window._design_tab
    design._add_allocation_row()
    design._alloc_table.item(1, 0).setText("P99")
    design._alloc_table.cellWidget(1, 1).setCurrentIndex(
        design._alloc_table.cellWidget(1, 1).findData("design:Catalog")
    )
    window._evaluate()
    assert "no such pipe" in window._design_tab._result.toPlainText().lower()
    window._optimize()
    assert "no such pipe" in window.warnings[-1].lower()


def test_existing_checkbox_requires_a_named_existing_pipe_set(window: MainWindow) -> None:
    window.load_model(str(SAMPLE))
    design = window._design_tab
    design.set_pipe_sets(
        {"PVC": PipeCatalog("USD", (CatalogEntry("PVC", 100, 130, 10),), "mm")},
        {},
        "PVC",
    )
    design._add_allocation_row()
    design._alloc_table.item(1, 0).setText("P1")
    design._alloc_table.item(1, 3).setCheckState(Qt.CheckState.Checked)

    with pytest.raises(ValueError, match="Existing checkbox must match"):
        design.effective_pipe_sets()
    assert "Existing checkbox must match" in design._alloc_status.text()


def test_incompatible_model_disables_design(window: MainWindow, tmp_path: Path) -> None:
    bad = tmp_path / "bad.inp"
    bad.write_text("[JUNCTIONS]\n J1 0 1\n[END]\n", encoding="utf-8")
    window.load_model(str(bad))
    assert window._network is None
    assert not window._design_tab._evaluate.isEnabled()


def wait_for_worker(window: MainWindow, app: QApplication) -> None:
    assert window._thread is not None
    while window._thread is not None:
        app.processEvents()


def test_optimize_requires_valid_settings_and_inputs(window: MainWindow) -> None:
    window.load_model(str(SAMPLE))
    window._optimize_tab._elite.setValue(5)
    window._optimize_tab._population.setValue(2)
    window._optimize()
    assert "elite" in window.warnings[-1]
    window._optimize_tab._population.setValue(10)
    window._optimize()
    assert "catalog" in window.warnings[-1].lower()


def test_optimization_updates_ui_on_gui_thread(
    window: MainWindow, app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeSolver:
        def evaluate(self, network, pipe_settings, demand_multiplier):
            return HydraulicResult(
                {junction.id: 50.0 for junction in network.junctions},
                {pipe.id: 1.0 for pipe in network.pipes},
                True,
            )

        def topology_pipe_indices(self, pipe_ids):
            return tuple(range(1, len(pipe_ids) + 1))

        def baseline_flow_topology(self, pipe_indices, baseline_diameter, fixed_settings):
            return 1, [(index, 1, index + 1, 1.0) for index in pipe_indices], ()

    window.load_model(str(SAMPLE))
    fill_catalog(window)
    window._dll.setText("fake.dll")
    window._design_tab._min_pressure.setText("5")
    monkeypatch.setattr(window, "_solver_for", lambda _path: FakeSolver())
    tab = window._optimize_tab
    tab._population.setValue(8)
    tab._generations.setValue(200)
    tab._stall.setValue(0)

    gui_thread = app.thread()
    progress_threads = []
    result_threads = []
    add_progress = tab.add_progress
    show_result = tab.show_result

    def record_progress(*args):
        thread = QThread.currentThread()
        progress_threads.append(thread)
        if thread == gui_thread:
            add_progress(*args)

    def record_result(*args):
        thread = QThread.currentThread()
        result_threads.append(thread)
        if thread == gui_thread:
            show_result(*args)

    monkeypatch.setattr(tab, "add_progress", record_progress)
    monkeypatch.setattr(tab, "show_result", record_result)
    window._optimize()
    assert not window.warnings
    wait_for_worker(window, app)

    assert len(progress_threads) == 201
    assert all(thread == gui_thread for thread in progress_threads)
    assert result_threads == [gui_thread]
    assert "Generation 200:" in tab._log.toPlainText()
    assert "Generations run: 200" in tab._result.toPlainText()

    window._optimize()
    window._stop_optimization()
    wait_for_worker(window, app)
    assert result_threads == [gui_thread, gui_thread]
    assert "Stopped: stopped by the user" in tab._result.toPlainText()
    assert tab._run.isEnabled() and not tab._stop.isEnabled()


def test_optimization_failure_is_reported_on_gui_thread(
    window: MainWindow, app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_run(*_args):
        raise RuntimeError("test solver failure")

    window.load_model(str(SAMPLE))
    fill_catalog(window)
    window._dll.setText("fake.dll")
    window._design_tab._min_pressure.setText("5")
    monkeypatch.setattr(window, "_solver_for", lambda _path: object())
    monkeypatch.setattr(S2GAOptimizer, "run", fail_run)
    tab = window._optimize_tab
    result_threads = []
    show_result = tab.show_result

    def record_result(text):
        result_threads.append(QThread.currentThread())
        if QThread.currentThread() == app.thread():
            show_result(text)

    monkeypatch.setattr(tab, "show_result", record_result)
    window._optimize()
    wait_for_worker(window, app)

    assert result_threads == [app.thread()]
    assert tab._result.toPlainText() == "Optimization failed: RuntimeError: test solver failure"
    assert tab._run.isEnabled() and not tab._stop.isEnabled()
    assert window._open.isEnabled()


@pytest.mark.skipif(not DEV_DLL.is_file(), reason="EPANET 2.2 64-bit DLL not available")
def test_optimization_history_compares_compatible_runs_across_sessions(
    window: MainWindow, app: QApplication
) -> None:
    window.load_model(str(SAMPLE))
    fill_catalog(window)
    window._dll.setText(str(DEV_DLL))
    window._design_tab._min_pressure.setText("0")
    tab = window._optimize_tab
    assert tab._engine.count() == 4
    assert tab._engine.currentData() == "S2OGA"
    tab._population.setValue(8)
    tab._generations.setValue(1)
    tab._seed.setValue(1)
    window._optimize()
    wait_for_worker(window, app)
    assert tab._previous_cost.text() == "None"
    first = window._last_run[0].best_feasible.total_cost
    assert tab._current_cost.text() == f"{first:,.2f} USD"
    assert tab._previous_cost.isReadOnly() and tab._current_cost.isReadOnly()
    assert window._run_history.path.is_file()
    records = [json.loads(line) for line in window._run_history.path.read_text(encoding="utf-8").splitlines()]
    assert len(records) == 1 and records[0]["engine"] == "S2OGA"

    tab._seed.setValue(2)
    window._optimize()
    wait_for_worker(window, app)
    second = window._last_run[0].best_feasible.total_cost
    text = tab._result.toPlainText()
    assert tab._previous_cost.text() == f"{first:,.2f} USD"
    assert tab._current_cost.text() == f"{second:,.2f} USD"
    assert f"Lowest comparable cost including this run: {min(first, second):,.2f} USD" in text

    second_window = new_window(window.tmp_path)
    second_window.load_model(str(SAMPLE))
    fill_catalog(second_window)
    second_window._dll.setText(str(DEV_DLL))
    second_window._design_tab._min_pressure.setText("0")
    second_window._optimize_tab._population.setValue(8)
    second_window._optimize_tab._generations.setValue(1)
    second_window._optimize()
    wait_for_worker(second_window, app)
    assert second_window._optimize_tab._previous_cost.text() == f"{min(first, second):,.2f} USD"
    second_window._design_tab._min_pressure.setText("100000")
    second_window._optimize()
    wait_for_worker(second_window, app)
    assert "NO FEASIBLE DESIGN FOUND" in second_window._optimize_tab._result.toPlainText()
    assert second_window._optimize_tab._previous_cost.text() == "None"
    assert second_window._optimize_tab._current_cost.text() == "No feasible design"
    assert len(window._run_history.path.read_text(encoding="utf-8").splitlines()) == 3
    second_window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_optimization_cost_fields_are_above_result_and_reset(window: MainWindow) -> None:
    window._tabs.setCurrentWidget(window._optimize_tab)
    window.show()
    QApplication.processEvents()
    tab = window._optimize_tab
    assert tab._previous_cost.isReadOnly() and tab._current_cost.isReadOnly()
    assert tab._previous_cost.geometry().bottom() < tab._result.geometry().top()
    assert tab._current_cost.geometry().bottom() < tab._result.geometry().top()
    assert tab._result.height() > tab._log.height()
    tab.show_costs("10 USD", "20 USD")
    tab.start_display()
    assert not tab._previous_cost.text() and not tab._current_cost.text()
    tab.show_costs("10 USD", "20 USD")
    window.load_model(str(SAMPLE))
    assert not tab._previous_cost.text() and not tab._current_cost.text()


def test_saves_current_and_lowest_comparable_runs(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    context, template = make_run()
    evaluator, _ = build(min_pressure=0)
    low = evaluator.evaluate({"P1": 0, "P2": 0, "P3": 0})
    high = evaluator.evaluate({"P1": 2, "P2": 2, "P3": 2})
    assert low.total_cost < high.total_cost
    window._active_run_context = context
    window._active_engine = "S2OGA"
    window._on_optimized(replace(template, best_feasible=low))
    window._on_optimized(replace(template, best_feasible=high))
    tab = window._optimize_tab
    assert tab._save.isEnabled() and tab._save_current.isEnabled()

    best_path = tmp_path / "best.inp"
    current_path = tmp_path / "current.inp"
    paths = iter([(str(best_path), ""), (str(current_path), "")])
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_k: next(paths))
    tab._save.click()
    tab._save_current.click()
    assert "P1  R1  J1  100  100  140" in best_path.read_text(encoding="utf-8")
    assert "P1  R1  J1  100  300  140" in current_path.read_text(encoding="utf-8")
    assert f"Total: {low.total_cost:,.2f}" in (tmp_path / "best_report.txt").read_text(encoding="utf-8")
    assert f"Total: {high.total_cost:,.2f}" in (tmp_path / "current_report.txt").read_text(encoding="utf-8")
    assert not window.warnings


def test_legacy_history_export_and_report_overwrite_confirmation(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    context, result = make_run()
    window._active_run_context = context
    window._active_engine = "S2OGA"
    window._on_optimized(result)
    record = json.loads(window._run_history.path.read_text(encoding="utf-8"))
    record.pop("report")
    window._run_history.path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    window._last_run = None
    inp = tmp_path / "legacy.inp"
    report = tmp_path / "legacy_report.txt"
    report.write_text("keep", encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_k: (str(inp), ""))
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.No)
    window._save_results()
    assert not inp.exists() and report.read_text(encoding="utf-8") == "keep"
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.Yes)
    window._save_results()
    assert inp.exists()
    assert "full original report and convergence history were not stored" in report.read_text(encoding="utf-8")


def test_best_saved_across_sessions_and_after_infeasible_run(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    context, feasible = make_run()
    infeasible_evaluator, _ = build_s2oga(min_pressure=1000)
    infeasible = S2GAOptimizer(infeasible_evaluator, feasible.settings).run()
    window._active_run_context = context
    window._active_engine = "S2OGA"
    window._on_optimized(feasible)
    other = new_window(tmp_path)
    other._active_run_context = context
    other._active_engine = "S2OGA"
    other._on_optimized(infeasible)
    inp = tmp_path / "previous.inp"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_k: (str(inp), ""))
    other._save_results()
    assert inp.exists()
    report = (tmp_path / "previous_report.txt").read_text(encoding="utf-8")
    assert f"Total: {feasible.best_feasible.total_cost:,.2f}" in report
    assert "NO FEASIBLE DESIGN FOUND" not in report
    other.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_history_write_failure_retains_session_best(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    context, result = make_run()
    evaluator, _ = build(min_pressure=0)
    low = evaluator.evaluate({"P1": 0, "P2": 0, "P3": 0})
    high = evaluator.evaluate({"P1": 2, "P2": 2, "P3": 2})
    window._active_run_context = context
    window._active_engine = "S2OGA"

    def fail(_record):
        raise OSError("history is read-only")

    monkeypatch.setattr(window._run_history, "append", fail)
    window._on_optimized(replace(result, best_feasible=low))
    window._on_optimized(replace(result, best_feasible=high))
    assert "history is read-only" in window.warnings[-1]
    inp = tmp_path / "session.inp"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_k: (str(inp), ""))
    window._save_results()
    assert "P1  R1  J1  100  100  140" in inp.read_text(encoding="utf-8")


def test_progress_snapshot_can_be_saved_during_optimization(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    context, result = make_run()
    window._active_run_context = context
    window._active_settings = result.settings
    window._progress_history = []
    evaluator, _ = build_s2oga(min_pressure=0)
    progress = []
    S2GAOptimizer(evaluator, result.settings).run(
        on_generation=progress.append, should_stop=lambda: True
    )
    stats = progress[0]
    window._on_optimization_progress(stats)
    assert window._optimize_tab._save_current.isEnabled()
    inp = tmp_path / "running.inp"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_k: (str(inp), ""))
    window._save_current_result()
    assert inp.exists()
    report = (tmp_path / "running_report.txt").read_text(encoding="utf-8")
    assert "optimization in progress" in report
    assert f"Total: {stats.best_feasible.total_cost:,.2f}" in report


def test_best_save_rejects_bad_history_and_reports_partial_write_failure(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    context, result = make_run()
    window._active_run_context = context
    window._last_run = (result, context)
    window._run_history.path.parent.mkdir(parents=True, exist_ok=True)
    window._run_history.path.write_text("invalid\n", encoding="utf-8")
    inp = tmp_path / "output.inp"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_k: (str(inp), ""))
    window._save_results()
    assert not inp.exists()
    assert "least-cost design is unknown" in window.warnings[-1]

    report_path = tmp_path / "output_report.txt"
    original_write = Path.write_text

    def write_text(path, data, *args, **kwargs):
        if path == report_path:
            raise OSError("report disk failure")
        return original_write(path, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", write_text)
    window._save_current_result()
    assert inp.exists() and not report_path.exists()
    assert "design was saved" in window.warnings[-1]
    assert "report disk failure" in window.warnings[-1]


@pytest.mark.skipif(not DEV_DLL.is_file(), reason="EPANET 2.2 64-bit DLL not available")
def test_s2oga_selected_engine_runs_and_exports_report(
    window: MainWindow, app: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    window.load_model(str(SAMPLE))
    fill_catalog(window)
    window._dll.setText(str(DEV_DLL))
    window._design_tab._min_pressure.setText("0")
    tab = window._optimize_tab
    tab._population.setValue(8)
    tab._generations.setValue(2)
    tab._seed.setValue(7)
    tab._engine.setCurrentIndex(tab._engine.findData("S2OGA"))
    window._optimize()
    assert not tab._engine.isEnabled()
    wait_for_worker(window, app)
    assert not window.warnings
    assert tab._engine.isEnabled()
    assert "Optimization technique: S2OGA" in tab._result.toPlainText()
    assert window._last_run[0].best_feasible is not None
    records = [json.loads(line) for line in window._run_history.path.read_text(encoding="utf-8").splitlines()]
    assert records[-1]["engine"] == "S2OGA"
    report_path = tmp_path / "s2oga_report.txt"
    inp_path = tmp_path / "s2oga.inp"
    paths = iter([(str(inp_path), ""), (str(report_path), "")])
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args, **_kwargs: next(paths))
    window._save_results()
    assert inp_path.is_file()
    assert "Optimization (S2OGA, single objective" in report_path.read_text(encoding="utf-8")

    tab._engine.setCurrentIndex(tab._engine.findData("S2ODE"))
    tab._population.setValue(8)
    tab._generations.setValue(1)
    tab._stall.setValue(0)
    window._optimize()
    wait_for_worker(window, app)
    assert tab._previous_cost.text() != "None"
    assert "Optimization technique: S2ODE" in tab._result.toPlainText()


@pytest.mark.skipif(not DEV_DLL.is_file(), reason="EPANET 2.2 64-bit DLL not available")
def test_optimization_history_write_failure_is_reported(
    window: MainWindow, app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    window.load_model(str(SAMPLE))
    fill_catalog(window)
    window._dll.setText(str(DEV_DLL))
    window._design_tab._min_pressure.setText("0")
    window._optimize_tab._population.setValue(3)
    window._optimize_tab._generations.setValue(1)

    def fail(_record):
        raise OSError("history is read-only")

    monkeypatch.setattr(window._run_history, "append", fail)
    window._optimize()
    wait_for_worker(window, app)
    assert "history is read-only" in window.warnings[-1]
    assert "Run history unavailable" in window._optimize_tab._result.toPlainText()
    assert window._optimize_tab._previous_cost.text() == "None"
    assert window._optimize_tab._current_cost.text().endswith(" USD")
    assert window._optimize_tab._save.isEnabled()


@pytest.mark.parametrize("generations", [3, 200])
@pytest.mark.skipif(not DEV_DLL.is_file(), reason="EPANET 2.2 64-bit DLL not available")
def test_optimizes_sample_network_in_background(
    window: MainWindow, app: QApplication, generations: int
) -> None:
    window.load_model(str(SAMPLE))
    fill_catalog(window)
    window._dll.setText(str(DEV_DLL))
    window._design_tab._min_pressure.setText("5")
    tab = window._optimize_tab
    tab._population.setValue(8)
    tab._generations.setValue(generations)
    tab._stall.setValue(0)
    window._optimize()
    assert not window.warnings
    assert not tab._run.isEnabled() and tab._stop.isEnabled()
    wait_for_worker(window, app)
    text = tab._result.toPlainText()
    assert text.startswith(("BEST FEASIBLE DESIGN FOUND", "NO FEASIBLE DESIGN FOUND"))
    assert f"Generations run: {generations}" in text
    assert "seed" in text and f"Generation {generations}:" in tab._log.toPlainText()
    assert tab._run.isEnabled() and not tab._stop.isEnabled()
    assert window._open.isEnabled()


@pytest.mark.skipif(not DEV_DLL.is_file(), reason="EPANET 2.2 64-bit DLL not available")
def test_saves_exported_design_and_report(
    window: MainWindow, app: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    window.load_model(str(SAMPLE))
    fill_catalog(window)
    window._dll.setText(str(DEV_DLL))
    window._design_tab._min_pressure.setText("5")
    for row in range(window._design_tab._table.rowCount()):
        if window._design_tab._table.item(row, 0).text() in {"P7", "P8", "P9"}:
            window._design_tab._table.cellWidget(row, 7).findChild(QRadioButton).setChecked(True)
    tab = window._optimize_tab
    tab._population.setValue(8)
    tab._generations.setValue(3)
    tab._stall.setValue(0)
    assert not tab._save.isEnabled()
    window._optimize()
    wait_for_worker(window, app)
    assert tab._save.isEnabled()

    inp_out, report_out = tmp_path / "best.inp", tmp_path / "best_report.txt"
    paths = iter([(str(inp_out), ""), (str(report_out), "")])
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_k: next(paths))
    source_before = SAMPLE.read_bytes()
    window._save_results()
    assert not window.warnings
    assert SAMPLE.read_bytes() == source_before
    report = report_out.read_text(encoding="utf-8")
    for heading in ("1. INPUTS AND LIMITS", "2. PIPE CATALOG USED", "4. CONVERGENCE HISTORY"):
        assert heading in report
    assert "Pipes in model: 35; optimized: 32" in report
    assert "Excluded by the user" not in report
    if window._last_run[0].best_feasible is not None:  # type: ignore[index]
        assert inp_out.is_file() and str(inp_out) in report
        rows = {line.split()[0]: line.split()[1] for line in report.splitlines() if line.startswith("P")}
        assert rows["P7"] == "N" and rows["P1"] == "N"

    paths = iter([(str(SAMPLE), ""), (str(tmp_path / "r.txt"), "")])
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_k: next(paths))
    window._save_results()
    assert SAMPLE.read_bytes() == source_before
    assert "overwrite" in window.warnings[-1].lower()
