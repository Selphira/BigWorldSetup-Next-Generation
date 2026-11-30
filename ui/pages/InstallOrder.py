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

from constants import (
    COLOR_BACKGROUND_ERROR,
    COLOR_BACKGROUND_WARNING,
    COLOR_BLEND_BROAD_RULE_ROW,
    ICON_ERROR,
    ICON_WARNING,
    JSON_FILE_FILTER,
    MARGIN_SMALL,
    MARGIN_STANDARD,
    ORDER_MOVE_BUTTON_SIZE,
    ROLE_COMPONENT,
    ROLE_LABEL,
    SPACING_MEDIUM,
    SPACING_SMALL,
    WEIDU_LOG_FILE_FILTER,
)
from core.ComponentReference import ComponentReference
from core.GameModels import GameDefinition, GameSequence
from core.models.PauseEntry import PAUSE_PREFIX, PauseEntry
from core.OrderIgnores import OrderIgnores
from core.OrderImportExportManager import OrderImportError, OrderImportExportManager
from core.OrderPlacement import OrderPlacement
from core.OrderSelection import OrderSelection, SelectionMove
from core.Rules import Rule
from core.StateManager import StateManager
from core.TranslationManager import tr
from core.WeiDULogParser import WeiDULogParser
from ui.ButtonIcons import button_icon
from ui.ColorHelpers import blend
from ui.layouts.LayoutHelpers import clear_layout
from ui.pages.BasePage import BasePage
from ui.pages.install_order.DraggableTable import DraggableTableWidget
from ui.pages.install_order.MoveTargetDialog import MoveTargetDialog
from ui.pages.install_order.OrderSearchBar import OrderSearchBar
from ui.pages.install_order.OrderTableWidget import MOVE_ACTIONS, OrderTableWidget
from ui.pages.install_order.OrderViolationPanel import OrderViolationPanel
from ui.ReferenceLabels import component_label, mod_label
from ui.widgets.ValidationOverrides import ValidationOverrides

logger = logging.getLogger(__name__)

# ============================================================================
# Constants
# ============================================================================

# Data columns of both tables: mod, then component
ORDERED_COLUMN_COUNT = 2
UNORDERED_COLUMN_COUNT = 2


# ============================================================================
# Validation System
# ============================================================================


class ValidationResult:
    """Order validation issues of one sequence, indexed by component reference.

    Errors and warnings are kept apart: a component flagged with both still
    counts as a warning, so ignoring errors alone does not hide it.
    """

    COLOR_VALID = QColor("transparent")
    COLOR_WARNING = QColor(COLOR_BACKGROUND_WARNING)
    COLOR_ERROR = QColor(COLOR_BACKGROUND_ERROR)

    def __init__(self) -> None:
        self._errors: set[ComponentReference] = set()
        self._warnings: set[ComponentReference] = set()

    def add_warning(self, reference: ComponentReference) -> None:
        self._warnings.add(reference)

    def add_error(self, reference: ComponentReference) -> None:
        self._errors.add(reference)

    @property
    def has_errors(self) -> bool:
        return bool(self._errors)

    @property
    def has_warnings(self) -> bool:
        return bool(self._warnings)

    def get_component_indicator(self, reference: ComponentReference) -> tuple[QColor, str]:
        """Return the row background color and icon for a component."""
        if reference in self._errors:
            return self.COLOR_ERROR, ICON_ERROR
        if reference in self._warnings:
            return self.COLOR_WARNING, ICON_WARNING
        return self.COLOR_VALID, ""

    def clear(self) -> None:
        self._errors.clear()
        self._warnings.clear()


# ============================================================================
# Sequence Data Model
# ============================================================================


@dataclass
class SequenceData:
    """Data model for a single installation sequence.

    Attributes:
        ordered: Components in installation order [(mod_id, comp_key), ...]
        unordered: Components not yet ordered [(mod_id, comp_key), ...]
        validation: Validation result for this sequence
    """

    ordered: list[ComponentReference]
    unordered: list[ComponentReference]
    validation: ValidationResult

    @property
    def total_count(self) -> int:
        """Get total number of components.

        Returns:
            Sum of ordered and unordered components
        """
        return len(self.ordered) + len(self.unordered)

    @property
    def is_complete(self) -> bool:
        """Check if all components are ordered.

        Returns:
            True if unordered list is empty, False otherwise
        """
        return len(self.unordered) == 0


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

    def __init__(self, state_manager: StateManager) -> None:
        """Initialize install order page.

        Args:
            state_manager: State manager instance
        """
        super().__init__(state_manager)

        self._mod_manager = self.state_manager.get_mod_manager()
        self._game_manager = self.state_manager.get_game_manager()
        self._rule_manager = self.state_manager.get_rule_manager()
        self._import_export_manager = OrderImportExportManager(WeiDULogParser())

        # Game state
        self._current_game: str | None = None
        self._game_def: GameDefinition | None = None

        # Sequence data
        self._sequences_data: dict[int, SequenceData] = {}
        self._current_sequence_idx = 0
        self._missing_selection: list[str] = []

        # Widget containers
        self._main_container: QWidget | None = None
        self._main_layout: QVBoxLayout | None = None
        self._phase_tabs: QTabWidget | None = None
        self._sequence_widgets: dict[int, SequenceWidgets] = {}

        # Action buttons
        self._btn_default: QPushButton | None = None
        self._btn_import: QToolButton | None = None
        self._btn_export: QPushButton | None = None
        self._btn_reset: QPushButton | None = None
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
        self._btn_default = self._create_action_button(self._import_order_default)
        self._btn_import, self._action_import_file, self._action_import_weidu = (
            self._create_import_button(self._import_order_file, self._import_order_weidu)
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
        if reference.mod_id == PAUSE_PREFIX:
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
        """Load selected components from state manager."""
        self._missing_selection = []
        selected = self.state_manager.get_selected_components()
        if not selected:
            logger.warning("No components selected")
            return

        if not self._game_def:
            logger.error("No game definition available")
            return

        self._sequences_data.clear()

        # Initialize sequence data
        for seq_idx in range(self._game_def.sequence_count):
            self._sequences_data[seq_idx] = SequenceData(
                ordered=[], unordered=[], validation=ValidationResult()
            )

        # Distribute components to sequences
        missing = []
        for ref in selected:
            try:
                reference = ComponentReference.from_string(ref)
            except ValueError:
                missing.append(ref)
                continue
            if reference.mod_id not in ["weidu64", "weidu"] and reference.is_component():
                mod = self._mod_manager.get_mod_by_id(reference.mod_id)
                component = mod.get_component(reference.comp_key) if mod else None
                if not component or not self._place_component_in_sequences(reference):
                    missing.append(ref)

        self._missing_selection = missing
        if missing:
            QMessageBox.warning(
                self,
                tr("page.order.import_error_title"),
                tr("page.selection.missing_references", references=", ".join(missing)),
            )

        self._refresh_all_tables()

    def _place_component_in_sequences(self, reference: ComponentReference) -> bool:
        """Place a component in allowed sequences."""
        # Extract simple key (before first dot for SUB components)
        simple_key = reference.get_base_component_key()
        mod_id = reference.mod_id
        placed = False

        for seq_idx, sequence in enumerate(self._game_def.sequences):
            if not sequence.is_mod_allowed(mod_id):
                continue

            if not sequence.is_component_allowed(mod_id, simple_key):
                continue

            self._sequences_data[seq_idx].unordered.append(reference)

            placed = True

        if not placed:
            logger.warning(f"Component not allowed in any sequence: {reference}")
        return placed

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

        PauseEntry.reset_counter()

        pool = {
            reference: reference
            for reference in (seq_data.ordered + seq_data.unordered)
            if reference.mod_id != PAUSE_PREFIX
        }

        # Apply order
        new_ordered = []
        for reference in order:
            if PauseEntry.is_pause(str(reference)):
                new_ordered.append(reference)
                continue

            if reference in pool:
                new_ordered.append(pool[reference])
                del pool[reference]

        # Remaining components
        new_unordered = list(pool.values())

        seq_data.ordered = new_ordered
        seq_data.unordered = new_unordered

        self._refresh_sequence_tables(seq_idx)

        logger.info(
            f"Sequence {seq_idx}: {len(new_ordered)} ordered "
            f"(including pauses), {len(new_unordered)} unordered"
        )

    def _load_default_order(self) -> None:
        """Load default order from game definition."""
        if not self._game_def:
            return

        cycles = []
        for seq_idx, sequence in enumerate(self._game_def.sequences):
            if seq_idx in self._sequences_data:
                base_order = ComponentReference.from_string_list(list(sequence.order))
                seq_data = self._sequences_data[seq_idx]
                active = {
                    ref
                    for ref in seq_data.ordered + seq_data.unordered
                    if not PauseEntry.is_pause(str(ref))
                }
                editorial = [
                    ref for ref in base_order if ref in active or PauseEntry.is_pause(str(ref))
                ]
                earlier = {
                    ref
                    for idx, seq in self._sequences_data.items()
                    if idx < seq_idx
                    for ref in seq.ordered
                }
                selected = set(
                    ComponentReference.from_string_list(
                        self.state_manager.get_selected_components()
                    )
                )
                preferred = self._rule_manager.editorial_order(editorial, earlier, selected)
                self._set_sequence_order(seq_idx, preferred.components)
                if preferred.cycle:
                    cycles.append(preferred.cycle)

        self._validate_all_sequences()
        for cycle in cycles:
            QMessageBox.warning(
                self,
                tr("page.order.title"),
                tr("page.order.cycle", path=" → ".join(map(str, cycle))),
            )

        logger.info("Loaded default order for all sequences")

    def _reset_order(self) -> None:
        if not self._confirm_order_replacement(
            tr("page.order.reset_order_confirm_title"),
            tr("page.order.reset_order_confirm_message"),
        ):
            return

        self._apply_orders({seq_idx: [] for seq_idx in self._sequences_data})
        logger.info("Order reseted")

    def _import_order_default(self) -> None:
        if not self._confirm_order_replacement(
            tr("page.order.import_default_confirm_title"),
            tr("page.order.import_default_confirm_message"),
        ):
            return

        self._load_default_order()
        logger.info("Default order loaded")

    def _confirm_order_replacement(self, title: str, message: str) -> bool:
        """Ask before replacing an order; True at once if nothing is ordered yet."""
        if not any(seq_data.ordered for seq_data in self._sequences_data.values()):
            return True
        return self._confirm(
            title, message, refusal=QMessageBox.StandardButton.Cancel, refuse_by_default=True
        )

    def _confirm_importable_order(self, order: dict[int, list[ComponentReference]]) -> bool:
        """Reject incompatible orders before replacing any sequence."""
        unavailable = []
        for idx, refs in order.items():
            sequence = self._sequences_data.get(idx)
            pool = set(sequence.ordered + sequence.unordered) if sequence else set()
            for ref in refs:
                if sequence and PauseEntry.is_pause(str(ref)):
                    continue
                if ref in pool:
                    pool.remove(ref)
                else:
                    unavailable.append(f"{idx + 1} / {ref}")
        if unavailable:
            QMessageBox.warning(
                self,
                tr("page.order.import_error_title"),
                tr("page.selection.missing_references", references=", ".join(unavailable)),
            )
        return not unavailable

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
            imported_order_list = self._import_export_manager.import_from_weidu_log(file_path)
            if not self._confirm_importable_order(
                {self._current_sequence_idx: imported_order_list}
            ):
                return
            self._apply_orders({self._current_sequence_idx: imported_order_list})

            seq_data = self._sequences_data[self._current_sequence_idx]
            self._show_import_success(len(seq_data.ordered), len(seq_data.unordered))
        except OrderImportError as e:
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
            imported_order = self._import_export_manager.import_from_json(file_path)

            if not self._confirm_importable_order(imported_order):
                return

            self._apply_orders(
                {
                    seq_idx: order_list
                    for seq_idx, order_list in imported_order.items()
                    if seq_idx in self._sequences_data
                }
            )

            stats = self._import_export_manager.get_order_statistics(imported_order)

            self._show_import_success(
                stats["total_components"],
                sum(len(seq.unordered) for seq in self._sequences_data.values()),
            )

            logger.info(
                "Imported %d components and %d pauses from %s",
                stats["component_count"],
                stats["pause_count"],
                file_path,
            )
        except OrderImportError as e:
            logger.error(f"Import failed: {e}")
            self._show_import_error(e)

    def _show_import_success(self, ordered: int, unordered: int) -> None:
        QMessageBox.information(
            self,
            tr("page.order.import_success_title"),
            tr("page.order.import_success_message", ordered=ordered, unordered=unordered),
        )

    def _show_import_error(self, error: OrderImportError) -> None:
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
        stats = self._import_export_manager.get_order_statistics(install_order)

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
            self._import_export_manager.export_to_json(install_order, file_path)

            QMessageBox.information(
                self,
                tr("page.order.export_success_title"),
                tr(
                    "page.order.export_success_message",
                    count=stats["total_components"],
                    path=str(file_path),
                ),
            )
        except OrderImportError as e:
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

        moved_components = set(moved_components) if moved_components else None
        components = []
        if sequence.ordered:
            components = [ref for ref in sequence.ordered if ref.mod_id != PAUSE_PREFIX]

        violations = self._rule_manager.validate_order(
            self._current_game,
            seq_idx,
            components,
            moved_components,
            earlier={
                ref
                for idx, seq in self._sequences_data.items()
                if idx < seq_idx
                for ref in seq.ordered
            },
            later={
                ref
                for idx, seq in self._sequences_data.items()
                if idx > seq_idx
                for ref in seq.ordered
            },
            selection=set(
                ComponentReference.from_string_list(
                    self.state_manager.get_selected_components()
                )
            ),
        )

        sequence.validation.clear()

        for violation in violations:
            for reference in violation.affected_components:
                if violation.is_error:
                    sequence.validation.add_error(reference)
                elif violation.is_warning:
                    sequence.validation.add_warning(reference)

        self._apply_visual_indicators(seq_idx)

        widgets = self._sequence_widgets.get(seq_idx)
        if widgets and widgets.ignores.refresh():
            self._on_violation_ignored(seq_idx)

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

            color, icon = seq_data.validation.get_component_indicator(reference)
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
            if (reference := table.reference_at(row)) and reference.mod_id != PAUSE_PREFIX
        ]
        widgets.violation_panel.update_for_references(
            references, table.references(), widgets.ignores.ignored
        )

    def _on_violation_ignored(self, seq_idx: int) -> None:
        """Refresh visual indicators and the violation panel when an ignore is toggled."""
        self._apply_visual_indicators(seq_idx)
        self._on_ordered_selection_changed(seq_idx)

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
        has_default_order = any(sequence.order for sequence in self._game_def.sequences)
        return [
            self._btn_reset,
            *([self._btn_default] if has_default_order else []),
            self._btn_import,
            self._btn_export,
        ]

    def can_go_to_next_page(self) -> bool:
        """Check if can proceed to next page.

        All sequences must have:
        - All components in ordered list
        - No validation errors
        - Warnings OK if ignored

        Returns:
            True if all conditions met, False otherwise
        """
        if self._missing_selection:
            return False
        for seq_data in self._sequences_data.values():
            # Check all components are ordered
            if not seq_data.is_complete:
                return False

            validation = seq_data.validation
            if self._validation_overrides.blocks(
                validation.has_errors, validation.has_warnings
            ):
                return False

        return True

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
            self.state_manager.set_page_option(
                self.get_page_id(), "unmatched_order", install_order
            )
            QMessageBox.warning(
                self,
                tr("page.order.import_error_title"),
                tr("page.order.import_error_message", error=str(error)),
            )
            return False
        if not self._confirm_importable_order(orders):
            self.state_manager.set_page_option(
                self.get_page_id(), "unmatched_order", install_order
            )
            orders = {idx: refs for idx, refs in orders.items() if idx in self._sequences_data}
        self._apply_orders(orders)

        return True

    def retranslate_ui(self) -> None:
        """Update UI text for language change."""
        # Update buttons
        self._btn_default.setText(tr("page.order.btn_default"))
        self._btn_import.setText(tr("page.order.btn_import"))
        self._btn_export.setText(tr("page.order.btn_export"))
        self._btn_reset.setText(tr("page.order.btn_reset"))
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
        self._validation_overrides.load_state(self.state_manager, self.get_page_id())

    def save_state(self) -> None:
        """Save page data to state manager."""
        super().save_state()

        self.state_manager.set_install_order(
            {
                seq_idx: [str(reference) for reference in seq_data.ordered]
                for seq_idx, seq_data in self._sequences_data.items()
            }
        )
        self._validation_overrides.save_state(self.state_manager, self.get_page_id())
