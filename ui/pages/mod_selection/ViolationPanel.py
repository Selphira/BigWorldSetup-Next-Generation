import logging

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.ComponentReference import ComponentReference, IndexManager
from core.RuleManager import RuleManager
from core.Rules import OptionalDependencyRule, RuleViolation, distinct_violations
from core.TranslationManager import tr
from core.ValidationOrchestrator import ValidationOrchestrator
from ui.pages.mod_selection.ComponentContextMenu import ComponentContextMenu
from ui.pages.mod_selection.TreeItem import TreeItem
from ui.ReferenceLabels import component_label
from ui.Stylesheet import (
    COLOR_ERROR,
    COLOR_INFO,
    COLOR_WARNING,
    ICON_ERROR,
    ICON_INFO,
    ICON_WARNING,
    SPACING_SMALL,
)
from ui.widgets.HoverTableWidget import HoverTableWidget

logger = logging.getLogger(__name__)


class ViolationPanel(QWidget):
    """Panel displaying violations with table and actions."""

    # Emitted after each update: True when the displayed component has violations.
    violations_display_changed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)

        self._context_menu: ComponentContextMenu | None = None
        self._orchestrator: ValidationOrchestrator | None = None
        self._rule_manager: RuleManager | None = None
        self._indexes = IndexManager.get_indexes()
        self._current_reference: ComponentReference | None = None

        self._lbl_title: QLabel | None = None
        self._table: HoverTableWidget | None = None

        self._create_widgets()
        self._connect_signals()

    def set_context_menu(self, context_menu: ComponentContextMenu):
        """Set the context menu builder to use."""
        self._context_menu = context_menu

    def set_orchestrator(self, orchestrator) -> None:
        """Inject the orchestrator."""
        self._orchestrator = orchestrator

    def set_rule_manager(self, rule_manager: RuleManager) -> None:
        """Set the rules naming the optional dependencies of the components."""
        self._rule_manager = rule_manager

    def _create_widgets(self) -> None:
        """Create the UI."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING_SMALL)

        header_layout = QHBoxLayout()

        self._lbl_title = QLabel()
        self._lbl_title.setWordWrap(True)
        header_layout.addWidget(self._lbl_title)

        layout.addLayout(header_layout)

        # Violations table
        self._table = HoverTableWidget()
        self._table.setColumnCount(3)
        self._table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        self._table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        self._table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self._table.verticalHeader().setVisible(False)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.setMinimumHeight(120)
        self._table.setMouseTracking(True)

        layout.addWidget(self._table)

        self._hide_panel()

    def _connect_signals(self) -> None:
        """Connect to controller signals."""
        self._table.customContextMenuRequested.connect(self._show_row_context_menu)
        self._table.cellEntered.connect(self._on_cell_entered)

    def update_for_reference(self, reference: ComponentReference | None) -> None:
        """Update the table for a specific reference.

        The panel is hidden when the reference is not a component or has neither
        violations nor optional dependencies.
        """
        self._current_reference = reference

        violations = self._get_violations(reference)
        if not violations:
            self._hide_panel()
            self.violations_display_changed.emit(False)
            return

        self._show_panel()
        self._table.clearSelection()

        self._lbl_title.setText(self._get_component_name(reference))
        self._populate_table(violations)

        self.violations_display_changed.emit(True)

    def _get_violations(self, reference: ComponentReference | None) -> list[RuleViolation]:
        """Distinct violations of a component reference, then its optional dependencies; none for a mod."""
        if not reference or reference.is_mod():
            return []

        violations = distinct_violations(
            self._indexes.get_selection_violations(reference), reference
        )
        if self._rule_manager:
            violations += [
                RuleViolation(rule=rule, affected_components=(reference, *rule.targets))
                for rule in self._rule_manager.optional_dependencies(reference)
            ]
        return violations

    def _get_component_name(self, reference: ComponentReference) -> str:
        component = self._indexes.resolve(reference)
        return component_label(component.key, component.text) if component else str(reference)

    def _hide_panel(self) -> None:
        """Hide the panel completely."""
        self._lbl_title.hide()
        self._table.hide()
        self._table.setRowCount(0)

    def _show_panel(self) -> None:
        """Show the panel."""
        self._lbl_title.show()
        self._table.show()

    def _populate_table(self, violations: list[RuleViolation]) -> None:
        self._table.setRowCount(len(violations))

        for row, violation in enumerate(violations):
            type_key = violation.rule.kind
            if isinstance(violation.rule, OptionalDependencyRule):
                icon = ICON_INFO
                color = QColor(COLOR_INFO)
                type_key = "notice"
            elif violation.is_error:
                icon = ICON_ERROR
                color = QColor(COLOR_ERROR)
            else:
                icon = ICON_WARNING
                color = QColor(COLOR_WARNING)

            # Column 0: Severity icon
            icon_item = QTableWidgetItem()
            icon_item.setText(icon)
            icon_item.setForeground(color)
            icon_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._table.setItem(row, 0, icon_item)

            # Column 1: Type
            type_item = QTableWidgetItem(tr(f"page.selection.violation.type_{type_key}"))
            type_item.setForeground(color)
            type_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._table.setItem(row, 1, type_item)

            # Column 2: Description
            desc_item = QTableWidgetItem(
                violation.get_message(self._current_reference, self._indexes.selection_index)
            )
            self._table.setItem(row, 2, desc_item)

            # Store violation in row data
            self._table.item(row, 0).setData(Qt.ItemDataRole.UserRole, violation)

    def _on_cell_entered(self, row: int, column: int) -> None:
        item = self._table.item(row, 0)
        violation = item.data(Qt.ItemDataRole.UserRole) if item else None
        self._table.viewport().setToolTip(
            violation.get_message(
                self._current_reference, self._indexes.selection_index, multiline=True
            )
            if violation
            else ""
        )

    def _show_row_context_menu(self, position) -> None:
        """Display context menu for a row."""
        if not self._orchestrator or not self._current_reference:
            return

        row = self._table.rowAt(position.y())
        if row < 0:
            return

        item = self._table.item(row, 0)
        violation: RuleViolation | None = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not violation:
            return

        reference = self._current_reference  # La référence actuellement affichée
        item = IndexManager.get_indexes().get_tree_item(reference)

        if isinstance(item, TreeItem):
            global_pos = self._table.viewport().mapToGlobal(position)
            self._context_menu.show_menu(item, global_pos, specific_violation=violation)

    def retranslate_ui(self) -> None:
        """Update texts after language change."""
        if self._current_reference:
            self.update_for_reference(self._current_reference)

        self._table.setHorizontalHeaderLabels(
            [
                "",
                tr("page.selection.violation_type"),
                tr("page.selection.violation_description"),
            ]
        )
