"""Display the loaded network, compatibility report and design-demand basis.

``NetworkWidget`` presents model units and summary data, switches between
steady-state and peak-pattern modes, and asks for confirmation when an unused
pattern governs the peak. The actual demand rules are implemented in the core
module, not the widget. Dependencies: PySide6, standard-library HTML escaping,
and core network, compatibility, demand and unit types.
"""

from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QCheckBox,
    QGroupBox,
    QLabel,
    QPlainTextEdit,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from epanet_opl.core.compatibility import CompatibilityReport
from epanet_opl.core.demand import DemandBasis, DemandMode, resolve_demand_basis
from epanet_opl.core.network import Network
from epanet_opl.core.units import unit_labels


def describe_demand_basis(basis: DemandBasis) -> str:
    """Plain-language statement of the multiplier basis, as required for user verification."""
    lines = [f"Demand Multiplier in the model: {basis.source_multiplier:g}"]
    if basis.mode is DemandMode.STEADY_STATE:
        lines.append("Steady-state design: the demand multiplier is used as provided in the model.")
    else:
        if basis.unpatterned_factor_governs:
            lines.append(
                "Some demands have no pattern (factor 1.0) and every defined pattern peaks below 1.0, "
                "so the peak factor is set to 1.0."
            )
        elif basis.governing_pattern_id is not None:
            lines.append(
                f"Peak pattern factor: {basis.max_pattern_factor:g} (pattern {basis.governing_pattern_id})"
            )
        else:
            lines.append("No patterns are defined; the peak factor is 1.0.")
        if basis.requires_confirmation:
            lines.append(
                f"WARNING: pattern {basis.governing_pattern_id} sets the maximum but no demand uses it."
            )
    lines.append(f"Final multiplier used for design: {basis.final_multiplier:g}")
    return "\n".join(lines)


class NetworkWidget(QWidget):
    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._network: Network | None = None
        self._path_label = QLabel("No model loaded.")
        self._path_label.setWordWrap(True)
        self._path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        path_palette = self._path_label.palette()
        path_palette.setColor(QPalette.ColorRole.WindowText, path_palette.color(QPalette.ColorRole.Mid))
        self._path_label.setPalette(path_palette)

        self._summary = QLabel()
        self._summary.setWordWrap(True)
        self._summary.setTextFormat(Qt.TextFormat.RichText)
        self._report = QPlainTextEdit()
        self._report.setReadOnly(True)

        self._steady = QRadioButton("Steady-state: use the model's Demand Multiplier")
        self._peak = QRadioButton("Extended-period: Demand Multiplier × maximum pattern factor")
        self._steady.setChecked(True)
        self._basis_text = QLabel()
        self._basis_text.setWordWrap(True)
        self._confirm = QCheckBox("I confirm this governing pattern should set the design demand")
        self._confirm.setVisible(False)
        group = QGroupBox("Design demand")
        box = QVBoxLayout(group)
        for widget in (self._steady, self._peak, self._basis_text, self._confirm):
            box.addWidget(widget)

        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        layout.addWidget(self._path_label)
        layout.addWidget(self._summary)
        layout.addWidget(group)
        report_heading = QLabel("Compatibility report:")
        report_heading.setStyleSheet("font-weight: 600;")
        layout.addWidget(report_heading)
        layout.addWidget(self._report)

        self._steady.toggled.connect(self._refresh_basis)
        self._confirm.toggled.connect(lambda _checked: self.changed.emit())
        group.setEnabled(False)
        self._group = group

    def show_result(self, path: str, network: Network | None, report: CompatibilityReport) -> None:
        self._network = network
        self._group.setEnabled(network is not None)
        issues = [str(issue) for issue in report.issues]
        self._report.setPlainText("\n".join(issues) if issues else "No compatibility issues.")
        self._path_label.setText(f"EPANET file: {path}")
        if network is None:
            self._summary.setText(
                "<b>Network Summary</b><br>"
                "The model is not usable. Fix the compatibility errors below; "
                "the source file is untouched."
            )
            self._basis_text.setText("")
        else:
            options = network.options
            length_unit = unit_labels(options.flow_units).length
            value_color = self.palette().color(QPalette.ColorRole.Link).name()

            def item(label: str, value: str) -> str:
                return (
                    f"<b>{escape(label)}:</b> "
                    f"<span style=\"color: {value_color};\">{escape(value)}</span>"
                )

            default_id = options.effective_default_pattern_id
            default_pattern = next((p for p in network.patterns if p.id == default_id), None)
            default_pattern_text = default_id if default_pattern else f"{default_id} (not defined)"
            default_peak = f"{max(default_pattern.multipliers):g}" if default_pattern else "Not defined"
            total_demand = sum(d.demand for d in network.effective_demands())
            # Compatible networks are connected and have one reservoir.
            loops = len(network.pipes) - len(network.junctions)
            network_info = [
                item("Sources", "1"),
                item("ID", network.reservoir.id),
                item("Head", f"{network.reservoir.head:g} {length_unit}"),
                item("Junctions", str(len(network.junctions))),
                item("Pipes", str(len(network.pipes))),
                item("Independent loops (all pipes)", str(loops)),
                item("Total base demand", f"{total_demand:g} {options.flow_units}"),
                item("Tanks", "0"),
            ]
            hydraulic_info = [
                item("Flow units", options.flow_units),
                item("Headloss formula", options.headloss_formula),
                item("Default pattern", default_pattern_text),
                item("Maximum value of default pattern", default_peak),
                item("Demand multiplier", f"{options.demand_multiplier:g}"),
                item("Demand model", options.demand_model),
            ]
            separator = " &nbsp;&nbsp; "
            self._summary.setText(
                "<b>Network Summary:</b><br>"
                + separator.join(network_info)
                + "<br><br><b>Hydraulic options:</b><br>"
                + separator.join(hydraulic_info)
            )
            self._refresh_basis()

    def demand_basis(self) -> DemandBasis | None:
        if self._network is None:
            return None
        mode = DemandMode.PEAK_PATTERN if self._peak.isChecked() else DemandMode.STEADY_STATE
        return resolve_demand_basis(self._network, mode)

    def confirmed_basis(self) -> DemandBasis | None:
        """The basis to design with, or None if absent or awaiting the user's confirmation."""
        basis = self.demand_basis()
        if basis is None or (basis.requires_confirmation and not self._confirm.isChecked()):
            return None
        return basis

    def _refresh_basis(self) -> None:
        basis = self.demand_basis()
        if basis is None:
            return
        self._basis_text.setText(describe_demand_basis(basis))
        # Confirmation is relevant only when the chosen governing pattern needs it.
        self._confirm.setVisible(basis.requires_confirmation)
        if not basis.requires_confirmation:
            self._confirm.setChecked(False)
        self.changed.emit()
