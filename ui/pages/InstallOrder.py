"""
InstallOrderPage - Page for managing component installation order.

This module provides an interface for organizing mod installation order
with drag-and-drop support, automatic ordering, and validation rules.
Supports EET dual-sequence installation (BG1 and BG2 phases).
"""

from __future__ import annotations

from dataclasses import dataclass
import logging

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QAction, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from constants import JSON_FILE_FILTER, WEIDU_LOG_FILE_FILTER
from core import OrderFile
from core.AppServices import AppServices
from core.ComponentReference import ComponentReference
from core.GameModels import GameDefinition, GameSequence
from core.InstallSequences import InstallSequences
from core.models.PauseEntry import PauseEntry
from core.OrderFile import OrderFileError
from core.OrderIgnores import OrderIgnores
from core.OrderPlacement import OrderPlacement
from core.OrderSelection import OrderSelection, SelectionMove
from core.Rules import Rule, RuleSeverity, RuleViolation
from core.StateManager import StateManager
from core.TranslationManager import tr
from ui.ButtonIcons import button_icon
from ui.ColorHelpers import blend
from ui.ItemRoles import ROLE_COMPONENT, ROLE_LABEL
from ui.layouts.LayoutHelpers import clear_layout
from ui.pages.BasePage import BasePage
from ui.pages.install_order.DraggableTable import DraggableTableWidget
from ui.pages.install_order.MoveTargetDialog import MoveTargetDialog
from ui.pages.install_order.OrderSearchBar import OrderSearchBar
from ui.pages.install_order.OrderTableWidget import MOVE_ACTIONS, OrderTableWidget
from ui.pages.install_order.OrderViolationPanel import OrderViolationPanel
from ui.ReferenceLabels import component_label, mod_label
from ui.Stylesheet import (
    COLOR_BACKGROUND_ERROR,
    COLOR_BACKGROUND_WARNING,
    COLOR_BLEND_BROAD_RULE_ROW,
    ICON_ERROR,
    ICON_WARNING,
    MARGIN_SMALL,
    MARGIN_STANDARD,
    SPACING_MEDIUM,
    SPACING_SMALL,
)
from ui.widgets.ValidationOverrides import ValidationOverrides

# Move buttons beside the ordered table
ORDER_MOVE_BUTTON_SIZE = 30


logger = logging.getLogger(__name__)

# ============================================================================
# Constants
# ============================================================================

# Data columns of both tables: mod, then component
ORDERED_COLUMN_COUNT = 2
UNORDERED_COLUMN_COUNT = 2


# Row background and status icon of an ordered component, by its most severe issue
SEVERITY_INDICATORS: dict[RuleSeverity | None, tuple[QColor, str]] = {
    RuleSeverity.ERROR: (QColor(COLOR_BACKGROUND_ERROR), ICON_ERROR),
    RuleSeverity.WARNING: (QColor(COLOR_BACKGROUND_WARNING), ICON_WARNING),
    None: (QColor("transparent"), ""),
}


@dataclass
class SequenceWidgets:
    """Widgets of one sequence, and the violations the user ignores in its order."""

    ordered: OrderTableWidget
    unordered: DraggableTableWidget
    ordered_title: QLabel
    unordered_title: QLabel
    pause_button: QToolButton
    search_bar: OrderSearchBar
    move_buttons: dict[SelectionMove, QToolButton]
    violation_panel: OrderViolationPanel
    ignores: OrderIgnores


# ============================================================================
# Install Order Page
# ============================================================================


class InstallOrderPage(BasePage):
    """Page for managing component installation order.

    Features:
    - Dynamic sequence handling (single or multiple phases)
    - Drag-and-drop reordering with multi-select
    - Automatic ordering from game definition
    - Import/export order
    - WeiDU.log parsing
    - Order validation with rules
    """

    def __init__(self, state_manager: StateManager, services: AppServices) -> None:
        """Initialize install order page.

        Args:
            state_manager: State manager instance
        """
        super().__init__(state_manager, services)

        self._mod_manager = self.services.mods
        self._game_manager = self.services.games
        self._rule_manager = self.services.rules

        # Game state
        self._current_game: str | None = None
        self._game_def: GameDefinition | None = None

        # Sequence data
        self._sequences_data = InstallSequences()
        self._current_sequence_idx = 0

        # Widget containers
        self._main_container: QWidget | None = None
        self._main_layout: QVBoxLayout | None = None
        self._phase_tabs: QTabWidget | None = None
        self._sequence_widgets: dict[int, SequenceWidgets] = {}

        # Action buttons
        self._btn_default: QToolButton | None = None
        self._btn_import: QToolButton | None = None
        self._btn_export: QPushButton | None = None
        self._btn_reset: QPushButton | None = None
        self._action_default_strict: QAction | None = None
        self._action_default_adapted: QAction | None = None
        self._action_import_file: QAction | None = None
        self._action_import_weidu: QAction | None = None
        self._validation_overrides: ValidationOverrides | None = None

        self._create_widgets()
        self._create_additional_buttons()

        logger.info("InstallOrderPage initialized")

    # ========================================
    # Widget Creation
    # ========================================

    def _create_widgets(self) -> None:
        """Create page UI layout."""
        layout = QVBoxLayout(self)
        layout.setSpacing(SPACING_MEDIUM)
        layout.setContentsMargins(
            MARGIN_STANDARD, MARGIN_STANDARD, MARGIN_STANDARD, MARGIN_STANDARD
        )

        # Main container
        self._main_container = QWidget()
        self._main_layout = QVBoxLayout(self._main_container)
        self._main_layout.setContentsMargins(0, 0, 0, 0)

        layout.addWidget(self._main_container, stretch=1)

        self._validation_overrides = ValidationOverrides(
            "page.order.ignore_warnings", "page.order.ignore_errors"
        )
        self._validation_overrides.changed.connect(self.notify_navigation_changed)

    def _create_additional_buttons(self):
        """Create action buttons row."""
        self._btn_reset = self._create_action_button(self._reset_order)
        self._btn_default, self._action_default_strict, self._action_default_adapted = (
            self._create_menu_button(self._import_order_default, self._import_order_adapted)
        )
        self._btn_import, self._action_import_file, self._action_import_weidu = (
            self._create_menu_button(self._import_order_file, self._import_order_weidu)
        )
        self._btn_export = self._create_action_button(self._export_order)

    def _rebuild_ui_for_game(self) -> None:
        """Rebuild UI based on current game configuration."""
        clear_layout(self._main_layout)
        self._sequence_widgets.clear()
        self._phase_tabs = None
        # The sequences of the previous game are reloaded by on_page_shown
        self._sequences_data.clear()

        selected_game = self.state_manager.get_selected_game()
        self._game_def = self._game_manager.get(selected_game)

        if not self._game_def:
            logger.error(f"Game definition not found: {selected_game}")
            return

        logger.info(
            f"Rebuilding UI for {selected_game}: {self._game_def.sequence_count} sequence(s)"
        )

        # Create UI based on sequence count
        if self._game_def.has_multiple_sequences:
            content = self._create_multi_sequence_tabs()
            self._main_layout.addWidget(content)
        else:
            layout = QVBoxLayout()
            layout.setContentsMargins(0, 0, 0, 0)

            checkbox_widget = self._create_checkboxs_widget()
            checkbox_widget.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
            layout.addWidget(checkbox_widget)

            content = self._create_single_sequence_panel(0)
            content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            layout.addWidget(content)
            self._main_layout.addLayout(layout)

    def _create_checkboxs_widget(self) -> QWidget:
        """Wrap the shared overrides in a fresh container, deleted with the previous layout."""
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._validation_overrides)
        return container

    def _create_multi_sequence_tabs(self) -> QWidget:
        """Create tabbed interface for multiple sequences."""
        tabs = QTabWidget()
        tabs.setCornerWidget(self._create_checkboxs_widget())

        for seq_idx, sequence in enumerate(self._game_def.sequences):
            tabs.addTab(
                self._create_single_sequence_panel(seq_idx), self._phase_tab_name(sequence)
            )

        tabs.currentChanged.connect(self._on_sequence_tab_changed)
        self._phase_tabs = tabs

        return tabs

    def _phase_tab_name(self, sequence: GameSequence) -> str:
        return tr("page.order.phase_tab", name=self._game_manager.get(sequence.game).name)

    def _create_single_sequence_panel(self, seq_idx: int) -> QWidget:
        """Create the ordered and unordered panels of a sequence, side by side."""
        widgets = self._create_sequence_widgets(seq_idx)
        self._sequence_widgets[seq_idx] = widgets

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self._create_ordered_panel(widgets))
        splitter.addWidget(self._create_unordered_panel(widgets))

        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setCollapsible(0, False)
        splitter.setCollapsible(1, False)

        return splitter

    def _create_sequence_widgets(self, seq_idx: int) -> SequenceWidgets:
        """Create the tables, buttons and panels of a sequence and connect them to it."""
        ignores = OrderIgnores(self._rule_manager.get_order_violations)

        ordered = OrderTableWidget(
            self._rule_manager, ignores, self._ordered_cells, column_count=ORDERED_COLUMN_COUNT
        )
        ordered.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        ordered.horizontalHeader().setSectionsClickable(False)
        ordered.itemSelectionChanged.connect(
            lambda: self._on_ordered_selection_changed(seq_idx)
        )
        ordered.orderChanged.connect(lambda moved: self._on_order_changed(seq_idx, moved))
        ordered.violationIgnored.connect(lambda: self._on_violation_ignored(seq_idx))
        ordered.moveRequested.connect(lambda move: self._move_selection(seq_idx, move))

        unordered = DraggableTableWidget(
            self._component_items, column_count=UNORDERED_COLUMN_COUNT, accepts_pauses=False
        )
        unordered.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        unordered.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        unordered.setSortingEnabled(True)
        unordered.orderChanged.connect(lambda moved: self._on_order_changed(seq_idx, moved))
        unordered.itemDoubleClicked.connect(
            lambda item: self._on_unordered_double_click(seq_idx, item)
        )

        for table in (ordered, unordered):
            table.set_column_labels(self._column_labels())
            header = table.horizontalHeader()
            header.setSectionResizeMode(table.reference_column, QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(
                table.reference_column + 1, QHeaderView.ResizeMode.Stretch
            )

        pause_button = QToolButton()
        pause_button.setCursor(Qt.CursorShape.PointingHandCursor)
        pause_button.clicked.connect(lambda: self._add_pause_to_sequence(seq_idx))

        violation_panel = OrderViolationPanel(self._mod_manager, self._rule_manager)
        violation_panel.jumpRequested.connect(
            lambda reference: self._show_in_ordered_table(seq_idx, reference)
        )
        violation_panel.fixRequested.connect(
            lambda reference, move, target: self._move_next_to(seq_idx, reference, move, target)
        )
        violation_panel.ignoreToggled.connect(
            lambda reference, rule, ignored: self._set_rule_ignored(
                seq_idx, reference, rule, ignored
            )
        )

        return SequenceWidgets(
            ordered=ordered,
            unordered=unordered,
            ordered_title=self._create_section_title(),
            unordered_title=self._create_section_title(),
            pause_button=pause_button,
            search_bar=OrderSearchBar(ordered),
            move_buttons=self._create_move_buttons(seq_idx),
            violation_panel=violation_panel,
            ignores=ignores,
        )

    @staticmethod
    def _column_labels() -> list[str]:
        return [tr("page.order.col_mod"), tr("page.order.col_component")]

    def _create_move_buttons(self, seq_idx: int) -> dict[SelectionMove, QToolButton]:
        """Buttons moving the selected rows of the ordered table, in MOVE_ACTIONS order."""
        buttons = {}
        for move, icon, _key in MOVE_ACTIONS:
            button = QToolButton()
            button.setIcon(button_icon(icon))
            button.setFixedSize(ORDER_MOVE_BUTTON_SIZE, ORDER_MOVE_BUTTON_SIZE)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setEnabled(False)
            button.clicked.connect(
                lambda _checked=False, m=move: self._move_selection(seq_idx, m)
            )
            buttons[move] = button
        return buttons

    def _create_ordered_panel(self, widgets: SequenceWidgets) -> QWidget:
        """Left panel: title, pause button, search bar, then the table and its move buttons."""
        panel = QFrame()
        panel.setFrameShape(QFrame.Shape.StyledPanel)

        layout = QVBoxLayout(panel)
        layout.setSpacing(SPACING_SMALL)
        layout.setContentsMargins(MARGIN_SMALL, MARGIN_SMALL, MARGIN_SMALL, MARGIN_SMALL)

        header_layout = QHBoxLayout()
        header_layout.addWidget(widgets.ordered_title)
        header_layout.addWidget(widgets.pause_button)
        layout.addLayout(header_layout)
        layout.addWidget(widgets.search_bar)

        move_layout = QVBoxLayout()
        move_layout.setSpacing(SPACING_SMALL)
        move_layout.setContentsMargins(0, 0, 0, 0)
        move_layout.addStretch()
        for move, button in widgets.move_buttons.items():
            move_layout.addWidget(button)
            # Relative moves come apart from the moves to the ends
            if move == SelectionMove.BOTTOM:
                move_layout.addSpacing(SPACING_MEDIUM)
        move_layout.addStretch()

        table_row = QHBoxLayout()
        table_row.setSpacing(SPACING_SMALL)
        table_row.addWidget(widgets.ordered, stretch=1)
        table_row.addLayout(move_layout)
        layout.addLayout(table_row)

        return panel

    @staticmethod
    def _create_unordered_panel(widgets: SequenceWidgets) -> QWidget:
        """Right panel: title, then the unordered table above the violation panel."""
        panel = QFrame()
        panel.setFrameShape(QFrame.Shape.StyledPanel)

        layout = QVBoxLayout(panel)
        layout.setSpacing(SPACING_SMALL)
        layout.setContentsMargins(MARGIN_SMALL, MARGIN_SMALL, MARGIN_SMALL, MARGIN_SMALL)
        layout.addWidget(widgets.unordered_title)

        # The violations take the room the user gives them, the table keeps the rest
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(widgets.unordered)
        splitter.addWidget(widgets.violation_panel)
        layout.addWidget(splitter, stretch=1)

        return panel

    def _add_pause_to_sequence(self, seq_idx: int) -> None:
        """Insert a pause after the selected rows, or at the end."""
        table = self._ordered_table(seq_idx)
        if table is None:
            return

        selected_rows = table.selected_rows()
        table.insert_pause(selected_rows[-1] + 1 if selected_rows else table.rowCount())

    # ========================================
    # Row cells
    # ========================================

    def _ordered_cells(self, reference: ComponentReference) -> list[QTableWidgetItem]:
        """Cells of a row of the ordered table: a component or a pause."""
        if reference.is_pause():
            return self._pause_cells(reference)
        return self._component_items(reference)

    @staticmethod
    def _pause_cells(reference: ComponentReference) -> list[QTableWidgetItem]:
        _, description = PauseEntry.parse(str(reference))

        pause_item = QTableWidgetItem(f"⏸ {tr('page.order.pause_label')}")
        pause_item.setData(ROLE_COMPONENT, reference)
        description_item = QTableWidgetItem(description or tr("page.order.pause_description"))
        return [pause_item, description_item]

    def _component_items(self, reference: ComponentReference) -> list[QTableWidgetItem]:
        """Build the mod and component cells shared by both order tables."""
        mod = self._mod_manager.get_mod_by_id(reference.mod_id)
        component = mod.get_component(reference.comp_key) if mod else None

        label = mod_label(reference.mod_id, mod)
        mod_item = QTableWidgetItem(label)
        mod_item.setData(ROLE_COMPONENT, reference)
        mod_item.setData(ROLE_LABEL, label)

        comp_text = component.get_name() if component else ""
        comp_item = QTableWidgetItem(component_label(reference.comp_key, comp_text))

        return [mod_item, comp_item]

    # ========================================
    # Order Management
    # ========================================

    def _load_components(self) -> None:
        """Distribute the selected components, all unordered, among the sequences.

        The tables are filled by the order applied next.
        """
        selected = self.state_manager.get_selected_components()
        if not selected:
            logger.warning("No components selected")
            return

        if not self._game_def:
            logger.error("No game definition available")
            return

        self._sequences_data, missing = InstallSequences.distribute(
            self._game_def, selected, self._mod_manager
        )
        if missing:
            logger.info("Unavailable references removed from the selection: %s", missing)
            removed = set(missing)
            self.state_manager.set_selected_components(
                [entry for entry in selected if entry not in removed]
            )

    def _apply_orders(self, orders: dict[int, list[ComponentReference]]) -> None:
        """Apply the order of these sequences, then validate every sequence once."""
        for seq_idx, order in orders.items():
            self._set_sequence_order(seq_idx, order)
        self._validate_all_sequences()

    def _set_sequence_order(self, seq_idx: int, order: list[ComponentReference]) -> None:
        """Order a sequence from a list of references, the others left unordered."""
        seq_data = self._sequences_data.get(seq_idx)
        if not seq_data:
            return

        seq_data.apply_order(order)
        self._refresh_sequence_tables(seq_idx)

        logger.info(
            f"Sequence {seq_idx}: {len(seq_data.ordered)} ordered "
            f"(including pauses), {len(seq_data.unordered)} unordered"
        )

    def _default_orders(self) -> dict[int, list[ComponentReference]]:
        """Order defined by the game for each sequence, restricted to its components."""
        if not self._game_def:
            return {}

        return {
            seq_idx: self._sequences_data[seq_idx].editorial_entries(
                ComponentReference.from_string_list(list(sequence.order))
            )
            for seq_idx, sequence in enumerate(self._game_def.sequences)
            if seq_idx in self._sequences_data
        }

    def _load_default_order(self) -> None:
        """Load the order exactly as the game definition gives it."""
        self._apply_orders(self._default_orders())
        logger.info("Loaded default order for all sequences")

    def _load_adapted_order(self) -> None:
        """Load the order of the game definition, rearranged to follow the rules of the mods."""
        selection = self._selection()
        cycles = []
        for seq_idx, editorial in self._default_orders().items():
            adapted = self._rule_manager.editorial_order(
                editorial, self._sequences_data.ordered_before(seq_idx), selection
            )
            self._set_sequence_order(seq_idx, adapted.components)
            if adapted.cycle:
                cycles.append(adapted.cycle)

        self._validate_all_sequences()
        for cycle in cycles:
            QMessageBox.warning(
                self,
                tr("page.order.title"),
                tr("page.order.cycle", path=" → ".join(map(str, cycle))),
            )

        logger.info("Loaded default order adapted to the rules for all sequences")

    def _reset_order(self) -> None:
        if not self._confirm_order_replacement(
            tr("page.order.reset_order_confirm_title"),
            tr("page.order.reset_order_confirm_message"),
        ):
            return

        self._apply_orders({seq_idx: [] for seq_idx in self._sequences_data})
        logger.info("Order reseted")

    def _import_order_default(self) -> None:
        if self._confirm_default_order():
            self._load_default_order()

    def _import_order_adapted(self) -> None:
        if self._confirm_default_order():
            self._load_adapted_order()

    def _confirm_default_order(self) -> bool:
        return self._confirm_order_replacement(
            tr("page.order.import_default_confirm_title"),
            tr("page.order.import_default_confirm_message"),
        )

    def _confirm_order_replacement(self, title: str, message: str) -> bool:
        """Ask before replacing an order; True at once if nothing is ordered yet."""
        if not self._sequences_data.has_ordered:
            return True
        return self._confirm(
            title, message, refusal=QMessageBox.StandardButton.Cancel, refuse_by_default=True
        )

    def _selection(self) -> set[ComponentReference]:
        """Whole selection, SUB answers included."""
        return set(
            ComponentReference.from_string_list(self.state_manager.get_selected_components())
        )

    def _import_order_weidu(self) -> None:
        """Load order from WeiDU.log file."""
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            tr("page.order.select_weidu_log"),
            "",
            WEIDU_LOG_FILE_FILTER,
        )

        if not file_path:
            return

        try:
            imported_order_list = OrderFile.import_weidu_log(file_path)
            self._apply_orders({self._current_sequence_idx: imported_order_list})

            seq_data = self._sequences_data[self._current_sequence_idx]
            self._show_import_success(len(seq_data.ordered), len(seq_data.unordered))
        except OrderFileError as e:
            logger.error(f"Error parsing WeiDU.log: {e}", exc_info=True)
            self._show_import_error(e)

    def _import_order_file(self) -> None:
        """Import order from JSON file."""
        if not self._game_def:
            return

        file_path, _ = QFileDialog.getOpenFileName(
            self,
            tr("page.order.import_select_file"),
            "",
            JSON_FILE_FILTER,
        )

        if not file_path:
            return

        try:
            imported_order = OrderFile.import_json(file_path)

            self._apply_orders(
                {
                    seq_idx: order_list
                    for seq_idx, order_list in imported_order.items()
                    if seq_idx in self._sequences_data
                }
            )

            # Entries left out of the selection are dropped: only the applied order counts
            stats = OrderFile.order_statistics(
                {
                    seq_idx: self._sequences_data[seq_idx].ordered
                    for seq_idx in imported_order
                    if seq_idx in self._sequences_data
                }
            )

            self._show_import_success(
                stats["total_components"], self._sequences_data.unordered_count
            )

            logger.info(
                "Imported %d components and %d pauses from %s",
                stats["component_count"],
                stats["pause_count"],
                file_path,
            )
        except OrderFileError as e:
            logger.error(f"Import failed: {e}")
            self._show_import_error(e)

    def _show_import_success(self, ordered: int, unordered: int) -> None:
        QMessageBox.information(
            self,
            tr("page.order.import_success_title"),
            tr("page.order.import_success_message", ordered=ordered, unordered=unordered),
        )

    def _show_import_error(self, error: OrderFileError) -> None:
        QMessageBox.critical(
            self,
            tr("page.order.import_error_title"),
            tr("page.order.import_error_message", error=str(error)),
        )

    def _export_order(self) -> None:
        """Export current order to JSON file."""
        self.save_state()

        install_order_strings = self.state_manager.get_install_order()
        install_order = {
            seq_idx: ComponentReference.from_string_list(order_strings)
            for seq_idx, order_strings in install_order_strings.items()
        }
        stats = OrderFile.order_statistics(install_order)

        if stats["total_components"] == 0:
            QMessageBox.warning(
                self,
                tr("page.order.export_empty_title"),
                tr("page.order.export_empty_message"),
            )
            return

        selected_game = self.state_manager.get_selected_game()
        file_path = self._ask_json_save_path(
            tr("page.order.export_select_file"), f"{selected_game}_order.json"
        )
        if file_path is None:
            return

        try:
            OrderFile.export_json(install_order, file_path)

            QMessageBox.information(
                self,
                tr("page.order.export_success_title"),
                tr(
                    "page.order.export_success_message",
                    count=stats["total_components"],
                    path=str(file_path),
                ),
            )
        except OrderFileError as e:
            logger.error(f"Export failed: {e}")
            QMessageBox.critical(
                self,
                tr("page.order.export_error_title"),
                tr("page.order.export_error_message", error=str(e)),
            )

    # ========================================
    # UI Updates
    # ========================================

    def _refresh_all_tables(self) -> None:
        """Refresh tables for all sequences."""
        for seq_idx in self._sequences_data:
            self._refresh_sequence_tables(seq_idx)

    def _refresh_sequence_tables(self, seq_idx: int) -> None:
        """Refresh tables for a specific sequence."""
        seq_data = self._sequences_data.get(seq_idx)
        widgets = self._sequence_widgets.get(seq_idx)
        if not seq_data or not widgets:
            return

        with QSignalBlocker(widgets.ordered), QSignalBlocker(widgets.unordered):
            widgets.ordered.set_references(seq_data.ordered)
            widgets.unordered.set_references(seq_data.unordered)

        self._update_sequence_counters(seq_idx)

    def _update_sequence_counters(self, seq_idx: int) -> None:
        """Update component counters for a sequence."""
        seq_data = self._sequences_data.get(seq_idx)
        widgets = self._sequence_widgets.get(seq_idx)
        if not seq_data or not widgets:
            return

        widgets.ordered_title.setText(
            tr(
                "page.order.ordered_title",
                count=len(seq_data.ordered),
                total=seq_data.total_count,
            )
        )
        widgets.unordered_title.setText(
            tr("page.order.unordered_title", count=len(seq_data.unordered))
        )

    # ========================================
    # Validation
    # ========================================

    def _validate_all_sequences(self) -> None:
        for seq_idx in self._sequences_data:
            self._validate_sequence(seq_idx)

    def _validate_sequence(
        self, seq_idx: int, moved_components: list[ComponentReference] | None = None
    ) -> None:
        """Validate a sequence."""
        sequence = self._sequences_data.get(seq_idx)
        if not sequence:
            return

        violations = self._rule_manager.validate_order(
            self._current_game,
            seq_idx,
            sequence.ordered_components(),
            set(moved_components) if moved_components else None,
            earlier=self._sequences_data.ordered_before(seq_idx),
            later=self._sequences_data.ordered_after(seq_idx),
            selection=self._selection(),
        )
        sequence.validation.record(violations)

        self._apply_visual_indicators(seq_idx)

        widgets = self._sequence_widgets.get(seq_idx)
        if widgets and widgets.ignores.refresh():
            self._on_violation_ignored(seq_idx)
        else:
            self._publish_pending_violations()

    def _pending_violations(self) -> list[RuleViolation]:
        """Violations of every sequence, the ones ignored by the user left out."""
        return [
            violation
            for seq_idx, widgets in self._sequence_widgets.items()
            if (sequence := self._sequences_data.get(seq_idx))
            for violation in widgets.ignores.pending(
                sequence.validation.violations, set(sequence.ordered)
            )
        ]

    def _publish_pending_violations(self) -> None:
        """Update what depends on the pending violations: their counts and the navigation."""
        self._validation_overrides.show_counts(self._pending_violations())
        self.notify_navigation_changed()

    def _apply_visual_indicators(self, seq_idx: int) -> None:
        """Apply visual indicators to ordered table."""
        seq_data = self._sequences_data.get(seq_idx)
        widgets = self._sequence_widgets.get(seq_idx)
        if not seq_data or not widgets:
            return

        table = widgets.ordered
        for row in range(table.rowCount()):
            mod_item = table.item(row, table.reference_column)
            if not mod_item:
                continue

            reference = mod_item.data(ROLE_COMPONENT)
            violations = self._rule_manager.get_order_violations(reference)

            if not widgets.ignores.has_new_violations(reference, violations):
                self._set_status_icon(mod_item, "")
                self._paint_row(table, row, Qt.GlobalColor.transparent)
                continue

            color, icon = SEVERITY_INDICATORS[seq_data.validation.severity(reference)]
            if all(v.is_broad_rule() for v in violations):
                color = blend(color, COLOR_BLEND_BROAD_RULE_ROW)

            self._set_status_icon(mod_item, icon)
            self._paint_row(table, row, color)

    @staticmethod
    def _set_status_icon(mod_item: QTableWidgetItem, icon: str) -> None:
        """Prefix the item label with a status icon, or restore the bare label."""
        label = mod_item.data(ROLE_LABEL)
        if label is None:
            return
        mod_item.setText(f"{icon} {label}" if icon else label)

    @staticmethod
    def _paint_row(table: QTableWidget, row: int, color: QColor | Qt.GlobalColor) -> None:
        """Set the background color of every cell in a row."""
        for col in range(table.columnCount()):
            item = table.item(row, col)
            if item:
                item.setBackground(color)

    # ========================================
    # Event Handlers
    # ========================================

    def _on_order_changed(
        self, seq_idx: int, moved_components: list[ComponentReference] | None = None
    ) -> None:
        """Read the order back from the tables of a sequence, then validate it."""
        seq_data = self._sequences_data.get(seq_idx)
        widgets = self._sequence_widgets.get(seq_idx)
        if not seq_data or not widgets:
            return

        previously_ordered = set(seq_data.ordered)
        seq_data.ordered = widgets.ordered.references()
        seq_data.unordered = widgets.unordered.references()

        self._update_sequence_counters(seq_idx)
        self._validate_sequence(seq_idx, moved_components)

        # The other sequences only see the ordered components of this one, not their order
        if set(seq_data.ordered) != previously_ordered:
            for other in self._sequences_data:
                if other != seq_idx:
                    self._validate_sequence(other)

    def _on_ordered_selection_changed(self, seq_idx: int) -> None:
        """Update violation panel when ordered table selection changes."""
        widgets = self._sequence_widgets.get(seq_idx)
        if not widgets:
            return

        table = widgets.ordered
        self._update_move_buttons(seq_idx)

        references = [
            reference
            for row in table.selected_rows()
            if (reference := table.reference_at(row)) and not reference.is_pause()
        ]
        widgets.violation_panel.update_for_references(
            references, table.references(), widgets.ignores.ignored
        )

    def _on_violation_ignored(self, seq_idx: int) -> None:
        """Refresh all that shows or counts violations when an ignore is toggled."""
        self._apply_visual_indicators(seq_idx)
        self._on_ordered_selection_changed(seq_idx)
        self._publish_pending_violations()

    # ========================================
    # Moves of the selection
    # ========================================

    def _move_selection(self, seq_idx: int, move: SelectionMove) -> None:
        """Move the selected rows of the ordered table, asking for the target if needed."""
        table = self._ordered_table(seq_idx)
        if table is None:
            return

        selection = OrderSelection.of(table.references(), table.selected_rows())
        if not selection.can_apply(move):
            return

        target = None
        if move.needs_target:
            target = self._ask_move_target(table, selection, move)
            if target is None:
                return

        self._apply_ordered_selection(seq_idx, selection.moved(move, target))

    def _move_next_to(
        self,
        seq_idx: int,
        reference: ComponentReference,
        move: SelectionMove,
        target: ComponentReference,
    ) -> None:
        """Quick fix of a violation: move a component right before or after another one."""
        table = self._ordered_table(seq_idx)
        if table is None:
            return

        order = table.references()
        if reference not in order or target not in order:
            return

        selection = OrderSelection.of(order, [order.index(reference)])
        self._apply_ordered_selection(seq_idx, selection.moved(move, order.index(target)))

    def _ask_move_target(
        self,
        table: DraggableTableWidget,
        selection: OrderSelection[ComponentReference],
        move: SelectionMove,
    ) -> int | None:
        """Let the user pick the row the selection goes before or after."""
        candidates = [
            (row, self._row_label(table, row))
            for row in range(table.rowCount())
            if selection.is_target(row)
        ]
        dialog = MoveTargetDialog(move, candidates, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return dialog.selected_position()

    @staticmethod
    def _row_label(table: DraggableTableWidget, row: int) -> str:
        """Text of the mod and component cells of a row."""
        columns = (table.reference_column, table.reference_column + 1)
        cells = (table.item(row, column) for column in columns)
        return " — ".join(cell.text() for cell in cells if cell)

    def _apply_ordered_selection(
        self, seq_idx: int, moved: OrderSelection[ComponentReference]
    ) -> None:
        """Show a moved order, keep the moved rows selected and visible, then validate."""
        widgets = self._sequence_widgets.get(seq_idx)
        if widgets is None or list(moved.order) == widgets.ordered.references():
            return

        table = widgets.ordered
        scroll_value = table.verticalScrollBar().value()
        with QSignalBlocker(table):
            table.set_references(list(moved.order))
            table.select_rows(list(moved.selected))
        table.verticalScrollBar().setValue(scroll_value)
        table.scrollTo(table.model().index(moved.selected[0], table.reference_column))

        moved_references = moved.selected_entries
        for reference in moved_references:
            widgets.ignores.clear(reference)

        self._on_order_changed(seq_idx, moved_references)
        self._on_ordered_selection_changed(seq_idx)

    def _show_in_ordered_table(self, seq_idx: int, reference: ComponentReference) -> None:
        """Select the rows of a component, or of every component of a mod, and show them."""
        table = self._ordered_table(seq_idx)
        if table is None:
            return

        rows = OrderPlacement(table.references()).positions_of(reference)
        if not rows:
            return

        table.select_rows(rows)
        table.scrollTo(
            table.model().index(rows[0], table.reference_column),
            QAbstractItemView.ScrollHint.PositionAtCenter,
        )
        table.setFocus()

    def _set_rule_ignored(
        self, seq_idx: int, reference: ComponentReference, rule: Rule, ignored: bool
    ) -> None:
        widgets = self._sequence_widgets.get(seq_idx)
        if widgets is not None:
            widgets.ignores.set_rule_ignored(reference, rule, ignored)
            self._on_violation_ignored(seq_idx)

    def _update_move_buttons(self, seq_idx: int) -> None:
        """Enable the move buttons that can change the order of the selection."""
        widgets = self._sequence_widgets.get(seq_idx)
        if widgets is None:
            return

        table = widgets.ordered
        selection = OrderSelection.of(list(range(table.rowCount())), table.selected_rows())
        for move, button in widgets.move_buttons.items():
            button.setEnabled(selection.can_apply(move))

    def _ordered_table(self, seq_idx: int) -> OrderTableWidget | None:
        widgets = self._sequence_widgets.get(seq_idx)
        return widgets.ordered if widgets else None

    def _on_unordered_double_click(self, seq_idx: int, item: QTableWidgetItem) -> None:
        """Order a component after the selected rows of the ordered table, or at its end."""
        widgets = self._sequence_widgets.get(seq_idx)
        if widgets is None:
            return

        row = item.row()
        reference = widgets.unordered.reference_at(row)
        if reference is None:
            return

        ordered, unordered = widgets.ordered, widgets.unordered
        selected_rows = ordered.selected_rows()
        target_row = selected_rows[-1] + 1 if selected_rows else ordered.rowCount()

        with QSignalBlocker(ordered), QSignalBlocker(unordered):
            ordered.insert_reference(target_row, reference)
            unordered.removeRow(row)

        self._on_order_changed(seq_idx)

    def _on_sequence_tab_changed(self, index: int) -> None:
        """Handle sequence tab change."""
        if index >= 0:
            self._current_sequence_idx = index
            logger.debug(f"Sequence tab changed: {index}")

    # ========================================
    # BasePage Implementation
    # ========================================

    def get_page_id(self) -> str:
        """Get page identifier.

        Returns:
            Page identifier string
        """
        return "install_order"

    def get_page_title(self) -> str:
        """Get page title.

        Returns:
            Translated page title
        """
        return tr("page.order.title")

    def get_additional_buttons(self) -> list[QPushButton]:
        """Get additional buttons."""
        return [
            self._btn_reset,
            *([self._btn_default] if self._game_def.has_default_order else []),
            self._btn_import,
            self._btn_export,
        ]

    def can_go_to_next_page(self) -> bool:
        """Check if can proceed to next page.

        All sequences must have:
        - All components in ordered list
        - No pending error or warning, unless ignored by its row or by its checkbox

        Returns:
            True if all conditions met, False otherwise
        """
        if not self._sequences_data.is_complete:
            return False

        pending = self._pending_violations()
        return not self._validation_overrides.blocks(
            has_errors=any(violation.is_error for violation in pending),
            has_warnings=any(violation.is_warning for violation in pending),
        )

    def on_page_shown(self) -> None:
        """Called when page becomes visible."""
        super().on_page_shown()

        selected_game = self.state_manager.get_selected_game()

        # Check if game has changed
        if selected_game != self._current_game:
            logger.info(f"Game changed: {self._current_game} → {selected_game}")
            self._current_game = selected_game

            # Rebuild UI for new game
            self._rebuild_ui_for_game()
            self.retranslate_ui()

        # Load components and default order
        self._load_components()

        if not self._restore_saved_order():
            self._load_default_order()

    def _restore_saved_order(self) -> bool:
        """Restore the saved installation order; False if there is none or it is unreadable."""
        install_order = self.state_manager.get_install_order()

        if not install_order:
            logger.debug("No saved installation order to restore")
            return False

        logger.info(f"Restoring saved installation order for {len(install_order)} sequence(s)")

        try:
            orders = {
                idx: [ComponentReference.from_string(entry) for entry in entries]
                for idx, entries in install_order.items()
            }
        except ValueError as error:
            # Never read back: a copy in the state file, so that the replaced order can be recovered
            self.state_manager.config.order.unmatched_order = install_order
            QMessageBox.warning(
                self,
                tr("page.order.import_error_title"),
                tr("page.order.import_error_message", error=str(error)),
            )
            return False
        unavailable = self._sequences_data.unavailable(orders)
        if unavailable:
            logger.info(
                "Unavailable references left out of the saved order: %s",
                [f"{idx + 1} / {ref}" for idx, ref in unavailable],
            )
            self.state_manager.config.order.unmatched_order = install_order
        # A sequence missing from the saved order is filled too, all unordered
        self._apply_orders({idx: orders.get(idx, []) for idx in self._sequences_data})

        return True

    def retranslate_ui(self) -> None:
        """Update UI text for language change."""
        # Update buttons
        self._btn_default.setText(tr("page.order.btn_default"))
        self._btn_import.setText(tr("page.order.btn_import"))
        self._btn_export.setText(tr("page.order.btn_export"))
        self._btn_reset.setText(tr("page.order.btn_reset"))
        self._action_default_strict.setText(tr("page.order.action_default_strict"))
        self._action_default_adapted.setText(tr("page.order.action_default_adapted"))
        self._action_import_file.setText(tr("page.order.action_import_file"))
        self._action_import_weidu.setText(tr("page.order.action_import_weidu"))
        self._validation_overrides.retranslate()

        self._refresh_all_tables()

        for seq_idx in self._sequences_data:
            self._validate_sequence(seq_idx)
            self._on_ordered_selection_changed(seq_idx)

        if self._game_def and self._game_def.has_multiple_sequences and self._phase_tabs:
            for seq_idx, sequence in enumerate(self._game_def.sequences):
                self._phase_tabs.setTabText(seq_idx, self._phase_tab_name(sequence))

        for widgets in self._sequence_widgets.values():
            widgets.pause_button.setText(tr("page.order.btn_add_pause"))
            widgets.pause_button.setToolTip(tr("page.order.pause_tooltip"))
            widgets.ordered.set_column_labels(self._column_labels())
            widgets.unordered.set_column_labels(self._column_labels())
            widgets.search_bar.retranslate()
            for move, _icon, key in MOVE_ACTIONS:
                widgets.move_buttons[move].setToolTip(tr(key))
            widgets.violation_panel.retranslate_ui()

    def load_state(self) -> None:
        """Load state from state manager."""
        super().load_state()
        self._validation_overrides.load_state(self.state_manager.config.order)

    def save_state(self) -> None:
        """Save page data to state manager."""
        super().save_state()

        self.state_manager.set_install_order(
            {
                seq_idx: [str(reference) for reference in seq_data.ordered]
                for seq_idx, seq_data in self._sequences_data.items()
            }
        )
        self._validation_overrides.save_state(self.state_manager.config.order)
