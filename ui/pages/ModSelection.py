"""
ModSelection - Page for selecting mods and components with filtering capabilities.

This module provides the main selection interface with category navigation,
search functionality, and hierarchical component selection.
"""

from collections.abc import Callable, Iterable
from json import JSONDecodeError
import logging
from pathlib import Path
from typing import cast

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from constants import FLAGS_DIR, JSON_FILE_FILTER, WEIDU_LOG_FILE_FILTER
from core.AppServices import AppServices
from core.ComponentReference import ComponentReference, IndexManager
from core.CustomArchiveImporter import CustomArchiveImporter
from core.CustomModScanner import CustomModScanner, ScanReport
from core.enums.CategoryEnum import CategoryEnum
from core.ModManager import ModManager
from core.RuleManager import RuleManager
from core.SelectionImport import SelectionImport
from core.StateManager import StateManager
from core.TranslationManager import get_supported_languages, get_translator, tr
from core.ValidationOrchestrator import ValidationOrchestrator
from core.WeiDULogParser import WeiDULogParser
from ui.pages.BasePage import BasePage, ButtonConfig
from ui.pages.installation_type.ArchiveImportDialog import import_archive
from ui.pages.mod_selection.CategoryPanel import CategoryPanel
from ui.pages.mod_selection.ComponentContextMenu import ComponentContextMenu
from ui.pages.mod_selection.ComponentSelector import ComponentSelector
from ui.pages.mod_selection.HighlightDelegate import HighlightDelegate
from ui.pages.mod_selection.ModDetailsPanel import ModDetailsPanel
from ui.pages.mod_selection.ModScanDialog import ModScanDialog, scan_summary
from ui.pages.mod_selection.SelectionController import SelectionController
from ui.pages.mod_selection.ViolationPanel import ViolationPanel
from ui.Stylesheet import (
    MARGIN_SMALL,
    MARGIN_STANDARD,
    SPACING_LARGE,
    SPACING_MEDIUM,
    SPACING_SMALL,
)
from ui.widgets.ArchiveDialogs import select_archive_file
from ui.widgets.MultiSelectComboBox import MultiSelectComboBox
from ui.widgets.ValidationOverrides import ValidationOverrides

# Wait after the last key or the last author or language ticked before filtering,
# and length bounds of the searched text
FILTER_DEBOUNCE_DELAY_MS = 300
MIN_SEARCH_LENGTH = 3
MAX_SEARCH_LENGTH = 100

AUTHOR_FILTER_WIDTH = 220

# Detailed text of the import report: one line per mod, readable without scrolling sideways
IMPORT_DETAILS_INDENT = "    "
IMPORT_DETAILS_MIN_WIDTH = 640
IMPORT_DETAILS_HEIGHT = 360


logger = logging.getLogger(__name__)


# ============================================================================
# Mod Selection Page
# ============================================================================


class ModSelectionPage(BasePage):
    """Main page for mod and component selection.

    Features:
    - Category-based filtering
    - Text search with highlighting
    - Hierarchical component selection
    - Real-time statistics
    - Collapsible mod details panel
    - Category panel collapsible to its icons
    """

    def __init__(self, state_manager: StateManager, services: AppServices) -> None:
        super().__init__(state_manager, services)

        self._mod_manager: ModManager = self.services.mods
        self._rule_manager: RuleManager = self.services.rules
        self._category_panel: CategoryPanel | None = None
        self._current_category = CategoryEnum.ALL
        self._weidu_parser: WeiDULogParser = WeiDULogParser()
        self._current_game: str | None = None
        self._catalogue_revision = self._mod_manager.revision

        # Filter debouncing: search text, authors and languages
        self._filter_timer = QTimer()
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(FILTER_DEBOUNCE_DELAY_MS)
        self._filter_timer.timeout.connect(self._apply_all_filters)

        # Validation debounce
        self._validation_timer = QTimer()
        self._validation_timer.setSingleShot(True)
        self._validation_timer.timeout.connect(self._trigger_validation)

        self._selection_controller = SelectionController()
        self._validation_orchestrator = ValidationOrchestrator(
            self._rule_manager, self._selection_controller
        )

        self._context_menu = ComponentContextMenu(
            self._selection_controller, self._validation_orchestrator
        )

        self._component_selector: ComponentSelector | None = None
        self._violation_panel: ViolationPanel | None = None
        self._details_panel: ModDetailsPanel | None = None
        self._right_splitter: QSplitter | None = None
        self._violation_section: QWidget | None = None
        self._right_splitter_sizes: list[int] = []

        self._validation_overrides: ValidationOverrides | None = None
        self._chk_show_violations: QCheckBox | None = None

        # Additional buttons
        self._btn_import: QToolButton | None = None
        self._btn_add_mods: QToolButton | None = None
        self._btn_export: QPushButton | None = None
        self._btn_deselect_all: QPushButton | None = None

        # Build UI
        self._create_widgets()
        self._create_additional_buttons()
        self._connect_signals()

        self._update_statistics()
        logger.info("ModSelectionPage initialized")

    # ========================================
    # UI Creation
    # ========================================

    def _create_widgets(self) -> None:
        """Create page UI layout."""
        layout = QHBoxLayout(self)
        layout.setSpacing(SPACING_LARGE)
        layout.setContentsMargins(
            MARGIN_STANDARD, MARGIN_STANDARD, MARGIN_STANDARD, MARGIN_STANDARD
        )

        layout.addWidget(self._create_main_splitter(), stretch=1)

    def _create_main_splitter(self) -> QSplitter:
        """Create main splitter with table and operations panels."""
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self._create_left_panel())
        splitter.addWidget(self._create_right_splitter())
        splitter.setStretchFactor(0, 6)
        splitter.setStretchFactor(1, 2)
        splitter.setCollapsible(0, False)
        splitter.setCollapsible(1, False)

        return splitter

    def _create_left_panel(self) -> QWidget:
        """Create left panel with category buttons."""
        panel = QFrame()
        panel.setFrameShape(QFrame.Shape.StyledPanel)

        layout = QHBoxLayout(panel)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSpacing(SPACING_SMALL)
        layout.setContentsMargins(0, 0, 10, 0)

        self._category_panel = CategoryPanel()
        self._category_panel.set_collapsed(
            self.state_manager.get_ui_categories_collapsed(), animated=False
        )
        layout.addWidget(self._category_panel)
        layout.addWidget(self._create_components_panel())

        return panel

    def _create_components_panel(self) -> QFrame:
        """Create center panel with filters and selector."""
        panel = QFrame()
        panel.setFrameShape(QFrame.Shape.StyledPanel)

        layout = QVBoxLayout(panel)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING_MEDIUM)

        # Search filter
        filters_widget = self._create_filters_section()
        layout.addWidget(filters_widget)

        # Component selector with highlight delegate
        self._component_selector = ComponentSelector(
            self._mod_manager, self._selection_controller, self
        )
        self._highlight_delegate = HighlightDelegate(self._component_selector)
        self._component_selector.setItemDelegate(self._highlight_delegate)
        self._component_selector.set_context_menu(self._context_menu)
        self._component_selector.set_rule_manager(self._rule_manager)

        layout.addWidget(self._component_selector)

        return panel

    def _create_right_splitter(self) -> QSplitter:
        """Create main splitter with table and operations panels."""
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self._create_details_panel())
        splitter.addWidget(self._create_violation_panel())
        splitter.setStretchFactor(0, 6)
        splitter.setStretchFactor(1, 2)
        splitter.setCollapsible(0, False)
        splitter.setCollapsible(1, False)

        self._right_splitter = splitter
        self._violation_section.hide()

        return splitter

    def _create_details_panel(self) -> QWidget:
        """Create mod details panel."""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setSpacing(SPACING_SMALL)
        layout.setContentsMargins(MARGIN_SMALL, 0, 0, 0)

        self._validation_overrides = ValidationOverrides(
            "page.selection.ignore_warnings", "page.selection.ignore_errors"
        )
        layout.addWidget(self._validation_overrides)

        self._mod_details_title = self._create_section_title()
        layout.addWidget(self._mod_details_title)

        self._details_panel = ModDetailsPanel()
        layout.addWidget(self._details_panel)

        return panel

    def _create_violation_panel(self) -> QWidget:
        """Create violation panel."""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setSpacing(SPACING_SMALL)
        layout.setContentsMargins(MARGIN_SMALL, 0, 0, 0)

        self._violation_title = self._create_section_title()
        layout.addWidget(self._violation_title)

        self._violation_panel = ViolationPanel()
        self._violation_panel.set_orchestrator(self._validation_orchestrator)
        self._violation_panel.set_rule_manager(self._rule_manager)
        self._violation_panel.set_context_menu(self._context_menu)
        layout.addWidget(self._violation_panel, stretch=1)

        self._violation_section = panel

        return panel

    def _create_additional_buttons(self):
        """Create additional buttons."""
        self._btn_import, self._action_import_file, self._action_import_weidu = (
            self._create_menu_button(self._import_selection_file, self._import_selection_weidu)
        )

        # Export selection
        self._btn_export = self._create_action_button(self._export_selection)

        self._btn_add_mods, self._action_add_archive, self._action_scan_mods = (
            self._create_menu_button(self._add_mods_from_archive, self._scan_game_folders)
        )

        # Export selection
        self._btn_deselect_all = self._create_action_button(self._deselect_all)

    def _create_filters_section(self) -> QWidget:
        """Create filters section avec recherche, langues ET violations."""
        filters_widget = QWidget()
        filters_layout = QVBoxLayout(filters_widget)
        filters_layout.setContentsMargins(0, 0, 0, 0)
        filters_layout.setSpacing(SPACING_SMALL)

        search_layout = QHBoxLayout()
        search_layout.setContentsMargins(0, 0, 0, 0)
        search_layout.setSpacing(SPACING_SMALL)

        # Search bar
        self._search_input = QLineEdit()
        self._search_input.setPlaceholderText(tr("page.selection.search_placeholder"))
        self._search_input.setClearButtonEnabled(True)
        self._search_input.setMaxLength(MAX_SEARCH_LENGTH)
        self._search_input.textChanged.connect(self._on_search_changed)
        search_layout.addWidget(self._search_input)

        # Authors: none checked shows every author
        self._author_select = MultiSelectComboBox(
            min_selection_count=0,
            placeholder_key="page.selection.filter.authors_placeholder",
            searchable=True,
        )
        self._author_select.setFixedWidth(AUTHOR_FILTER_WIDTH)
        self._author_select.selection_changed.connect(self._filter_timer.start)
        search_layout.addWidget(self._author_select)

        filters_layout.addLayout(search_layout)

        sub_filters_layout = QHBoxLayout()
        sub_filters_layout.setContentsMargins(0, 0, 0, 0)
        sub_filters_layout.setSpacing(SPACING_SMALL)

        # Languages
        self._lang_label = QLabel()
        sub_filters_layout.addWidget(self._lang_label)

        self._lang_select = MultiSelectComboBox(show_text_selection=False)
        self._lang_select.setMinimumWidth(120)
        self._lang_select.selection_changed.connect(self._filter_timer.start)
        sub_filters_layout.addWidget(self._lang_select)

        # Spacer
        sub_filters_layout.addStretch()

        self._chk_show_selection = QCheckBox()
        self._chk_show_selection.stateChanged.connect(self._on_selection_filter_changed)
        sub_filters_layout.addWidget(self._chk_show_selection)

        self._chk_show_violations = QCheckBox()
        self._chk_show_violations.stateChanged.connect(self._on_violations_filter_changed)
        sub_filters_layout.addWidget(self._chk_show_violations)

        filters_layout.addLayout(sub_filters_layout)

        return filters_widget

    # ========================================
    # Signal Connections
    # ========================================

    def _connect_signals(self) -> None:
        """Connect all signals."""
        self._selection_controller.validation_needed.connect(self._schedule_validation)
        self._category_panel.category_clicked.connect(self._on_category_clicked)
        self._category_panel.collapse_toggled.connect(
            self.state_manager.set_ui_categories_collapsed
        )
        self._component_selector.item_clicked_signal.connect(self._on_item_clicked)
        self._violation_panel.violations_display_changed.connect(
            self._set_violation_section_visible
        )
        self._validation_overrides.changed.connect(self.notify_navigation_changed)

    # ========================================
    # Event Handlers
    # ========================================

    def _on_category_clicked(self, category: CategoryEnum) -> None:
        """Handle category button click."""
        self._category_panel.set_current_category(category)

        self._current_category = category
        self._apply_all_filters()

        logger.debug(f"Category selected: {category.value}")

    def _on_search_changed(self, text: str) -> None:
        """Handle search text change with debouncing."""
        self._filter_timer.stop()

        # Only apply filter if text is empty or meets minimum length
        if len(text) == 0 or len(text) >= MIN_SEARCH_LENGTH:
            self._filter_timer.start()

    def _on_item_clicked(self, reference: ComponentReference) -> None:
        """Handle item click - update details and violations."""
        self._details_panel.update_for_reference(reference)
        self._violation_panel.update_for_reference(reference)

    def _set_violation_section_visible(self, visible: bool) -> None:
        """Show or hide the whole violation section, keeping the user's splitter sizes."""
        if visible == (not self._violation_section.isHidden()):
            return

        if not visible:
            self._right_splitter_sizes = self._right_splitter.sizes()

        self._violation_section.setVisible(visible)

        if visible and self._right_splitter_sizes:
            self._right_splitter.setSizes(self._right_splitter_sizes)

    def _on_violation_resolved(self) -> None:
        """Show the violations of the current row again, and filter the rows again."""
        reference = self._component_selector.current_reference()
        if reference is not None:
            self._violation_panel.update_for_reference(reference)

        self._component_selector.refresh_state_filters()

    def _deselect_all(self) -> None:
        if not self._confirm(
            tr("page.selection.deselect_all_confirm_title"),
            tr("page.selection.deselect_all_confirm_message"),
            refusal=QMessageBox.StandardButton.Cancel,
            refuse_by_default=True,
        ):
            return

        self._selection_controller.clear_all()

    # ========================================
    # Validation
    # ========================================

    def _schedule_validation(self) -> None:
        """Schedule validation with debounce."""
        self._validation_timer.stop()
        self._validation_timer.start(100)  # 100ms debounce

    def _trigger_validation(self) -> None:
        """Execute validation."""
        logger.debug("=== TRIGGERING VALIDATION ===")

        violations = self._validation_orchestrator.validate_current_selection()

        logger.info(f"Validation complete: {len(violations)} violations found")

        self._validation_overrides.show_counts(violations)
        self._component_selector.viewport().update()
        self._on_violation_resolved()
        self.notify_navigation_changed()

        logger.debug("=== VALIDATION COMPLETE ===")

    # ========================================
    # Import/Export
    # ========================================

    def import_selection(self, references: list[str], replace: bool = False) -> SelectionImport:
        indexes = IndexManager.get_indexes()
        report = SelectionImport.reconcile(references, indexes)
        self._validation_orchestrator.enable_validation(False)
        try:
            if replace:
                self._selection_controller.clear_all()
            report.apply(self._selection_controller, indexes)
        finally:
            self._validation_orchestrator.enable_validation(True)
            self._trigger_validation()
        return report

    def export_selection(self) -> list[str]:
        selected = self._selection_controller.get_selected_components()
        return sorted(map(str, selected))

    # ========================================
    # Import / Export
    # ========================================

    def _import_selection_file(self) -> None:
        """Import selection from JSON file."""
        file_path, replace = self._show_import_dialog(
            title=tr("page.selection.import_select_file"),
            name_filter=JSON_FILE_FILTER,
        )

        if not file_path:
            return

        try:
            components_to_select, revision = SelectionImport.load(Path(file_path))
            self._apply_imported_selection(components_to_select, replace, revision)

        except JSONDecodeError as e:
            logger.error("Invalid JSON file: %s", e)
            QMessageBox.critical(
                self,
                tr("page.selection.import_error_title"),
                tr("page.selection.import_error_invalid_json", error=str(e)),
            )
        except Exception as e:
            logger.error("Error importing selection: %s", e)
            QMessageBox.critical(
                self,
                tr("page.selection.import_error_title"),
                tr("page.selection.import_error_message", error=str(e)),
            )

    def _import_selection_weidu(self) -> None:
        """Import selection from WeiDU.log file."""
        file_path, replace = self._show_import_dialog(
            title=tr("page.selection.import_select_file"),
            name_filter=WEIDU_LOG_FILE_FILTER,
        )

        if not file_path:
            return

        try:
            components_to_select = self._weidu_parser.parse_file(
                file_path, strict=True
            ).get_component_ids()
            self._apply_imported_selection(components_to_select, replace)

        except Exception as e:
            logger.error("Error importing WeiDU.log: %s", e)
            QMessageBox.critical(
                self,
                tr("page.selection.import_error_title"),
                tr("page.selection.import_error_weidu", error=str(e)),
            )

    def _show_import_dialog(self, title: str, name_filter: str) -> tuple[str | None, bool]:
        """Show file import dialog with replace checkbox."""
        dialog = QFileDialog(self)
        dialog.setWindowTitle(title)
        dialog.setNameFilter(name_filter)
        dialog.setOption(QFileDialog.Option.DontUseNativeDialog, True)
        dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptOpen)

        checkbox = QCheckBox(tr("page.selection.import_replace_current_selection"))
        checkbox.setChecked(False)

        container = QWidget(dialog)
        container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 10)
        layout.addStretch()
        layout.addWidget(checkbox)

        grid_layout = cast(QGridLayout, dialog.layout())
        row_count = grid_layout.rowCount()
        grid_layout.addWidget(container, row_count, 0, 1, -1)

        if dialog.exec():
            return dialog.selectedFiles()[0], checkbox.isChecked()
        return None, False

    def _apply_imported_selection(
        self, components_to_select: list[str], replace: bool, revision: str | None = None
    ) -> None:
        report = self.import_selection(components_to_select, replace)
        changed = bool(
            revision
            and revision != SelectionImport.catalogue_revision(IndexManager.get_indexes())
        )
        self._show_import_report(report, changed)

    def _show_import_report(self, report: SelectionImport, changed: bool) -> None:
        """Summarize the import; the unresolved references are already left out of the selection."""
        if report.unresolved:
            logger.info("Unresolved references discarded: %s", sorted(report.unresolved))

        summary = [
            tr(
                "page.selection.import_summary",
                kept=len(report.kept),
                remapped=len(report.remapped),
                missing=len(report.not_selected),
                ambiguous=len(report.ambiguous),
            )
        ]
        if report.unresolved:
            summary.append(
                tr("page.selection.unresolved_discarded", count=len(report.unresolved))
            )
        if changed:
            summary.append(tr("page.selection.catalogue_changed"))

        dialog = QMessageBox(self)
        dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, not self.window().isVisible())
        dialog.setWindowTitle(tr("page.selection.import_success_title"))
        dialog.setText("\n".join(summary))
        dialog.setDetailedText(self._import_report_text(report))
        details = dialog.findChild(QTextEdit)
        if details is not None:
            # A fixed height: above a minimum one, the separator over the text takes the extra
            # height and leaves a gap under the buttons
            details.setMinimumWidth(IMPORT_DETAILS_MIN_WIDTH)
            details.setFixedHeight(IMPORT_DETAILS_HEIGHT)
        dialog.addButton(QMessageBox.StandardButton.Ok)
        dialog.exec()

    @classmethod
    def _import_report_text(cls, report: SelectionImport) -> str:
        """One titled section per change to the saved selection, one line per mod."""
        renamed = report.renamed_mods
        sections = (
            (
                "remapped",
                len(report.remapped),
                cls._mod_lines(report.remapped, lambda mod: f"{mod} → {renamed[mod]}"),
            ),
            ("missing", len(report.not_selected), cls._mod_lines(report.not_selected)),
            ("ambiguous", len(report.ambiguous), cls._mod_lines(report.ambiguous)),
        )
        return "\n\n".join(
            "\n".join([tr(f"page.selection.import_report.{name}", count=count), *lines])
            for name, count, lines in sections
            if count
        )

    @staticmethod
    def _mod_lines(
        references: Iterable[str], mod_label: Callable[[str], str] = str
    ) -> list[str]:
        lines = []
        for mod_id, keys in SelectionImport.group_by_mod(references).items():
            if not keys:
                lines.append(IMPORT_DETAILS_INDENT + mod_id)
                continue
            line = tr(
                "page.selection.import_report.mod",
                mod=mod_label(mod_id),
                components=", ".join(keys),
            )
            lines.append(IMPORT_DETAILS_INDENT + line)
        return lines

    def _export_selection(self) -> None:
        """Export current selection to JSON file."""
        self.save_state()

        selected_components = self.export_selection()
        total = len(selected_components)

        if total == 0:
            QMessageBox.warning(
                self,
                tr("page.selection.export_empty_title"),
                tr("page.selection.export_empty_message"),
            )
            return

        selected_game = self.state_manager.get_selected_game()
        file_path = self._ask_json_save_path(
            tr("page.selection.export_select_file"), f"{selected_game}_selection.json"
        )
        if file_path is None:
            return

        try:
            SelectionImport.export(file_path, selected_components, IndexManager.get_indexes())
        except OSError as e:
            logger.error("Error exporting selection: %s", e, exc_info=True)
            QMessageBox.critical(
                self,
                tr("page.selection.export_error_title"),
                tr("page.selection.export_error_message", error=str(e)),
            )
            return

        logger.info("Exported selection to %s: %d components", file_path, total)
        QMessageBox.information(
            self,
            tr("page.selection.export_success_title"),
            tr("page.selection.export_success_message", count=total, path=str(file_path)),
        )

    # ========================================
    # Filtering
    # ========================================

    def _apply_all_filters(self) -> None:
        """Apply all active filters to component selector.

        A filtering still waiting for its delay is done now, with the same values.
        """
        self._filter_timer.stop()

        # Prepare filter parameters
        text = self._search_input.text()
        self._highlight_delegate.set_search_text(text)
        game = self.state_manager.get_selected_game()
        category = None

        if self._current_category != CategoryEnum.ALL:
            category = self._current_category.value

        # Apply filters in one operation
        self._component_selector.apply_filters(
            text=text,
            category=category,
            game=game,
            languages=set(self._lang_select.selected_keys()),
            authors=set(self._author_select.selected_keys()),
        )

        # Expand/collapse based on search
        if text:
            self._component_selector.expandAll()
        else:
            self._component_selector.collapseAll()

        self._component_selector.viewport().update()
        self._update_statistics()

    def _on_violations_filter_changed(self, state: int) -> None:
        show_only = state == Qt.CheckState.Checked.value
        logger.info(f"Violations filter changed: {show_only}")
        self._component_selector.set_show_violations_only(show_only)
        self._expand_tree(show_only)

    def _on_selection_filter_changed(self, state: int) -> None:
        show_only = state == Qt.CheckState.Checked.value
        logger.info(f"Selection filter changed: {show_only}")
        self._component_selector.set_show_selection_only(show_only)
        self._expand_tree(show_only)

    def _expand_tree(self, expanded: bool) -> None:
        """Expand the tree on the rows a filter keeps, or collapse it back.

        The category counters ignore these filters: they need no update.
        """
        if expanded:
            self._component_selector.expandAll()
        else:
            self._component_selector.collapseAll()

    def _update_statistics(self) -> None:
        """Update category counters based on current filters."""
        filtered_counts = self._component_selector.get_filtered_mod_count_by_category()

        for category in CategoryEnum:
            count = filtered_counts.get(category.value, 0)
            self._category_panel.update_count(category, count)

    # ========================================
    # BasePage Implementation
    # ========================================

    def get_page_id(self) -> str:
        """Get page identifier."""
        return "mod_selection"

    def get_page_title(self) -> str:
        """Get page title."""
        return tr("page.selection.title")

    def get_additional_buttons(self) -> list[QPushButton]:
        """Get additional buttons."""
        return [
            self._btn_deselect_all,
            self._btn_import,
            self._btn_export,
            self._btn_add_mods,
        ]

    def get_previous_button_config(self) -> ButtonConfig:
        """Configure previous button."""
        return ButtonConfig(visible=True, enabled=True, text=tr("button.previous"))

    def can_go_to_next_page(self) -> bool:
        """Check if can proceed to next page."""
        if self._selection_controller.get_selection_count() == 0:
            return False

        if IndexManager.get_indexes().has_unanswered_sub():
            return False

        orchestrator = self._validation_orchestrator
        return not self._validation_overrides.blocks(
            orchestrator.has_errors(), orchestrator.has_warnings()
        )

    def on_page_shown(self) -> None:
        """Called when page becomes visible."""
        super().on_page_shown()

        if self._mod_manager.revision != self._catalogue_revision:
            self._reload_catalogue()

        selected_game = self.state_manager.get_selected_game()
        if selected_game != self._current_game:
            self._apply_game(selected_game)

        self._search_input.setFocus()

        QTimer.singleShot(200, self._trigger_validation)

    def _apply_game(self, game_id: str | None) -> None:
        """Adapt the selection, the mod statuses and the filters to a game."""
        self._current_game = game_id

        game = self.services.games.get(game_id)
        self._selection_controller.set_game(game)
        self._component_selector.set_game(game_id)

        self._reset_author_filter(game_id)
        self._apply_all_filters()

    def _reset_author_filter(self, game_id: str | None) -> None:
        """List the authors of the game's mods, none checked."""
        authors = self._mod_manager.get_authors(game_id) if game_id else []
        self._author_select.set_items({author: author for author in authors})

        # The caller filters the rows again for the new game
        with QSignalBlocker(self._author_select):
            self._author_select.set_selected_keys([])

    def load_state(self) -> None:
        """Load state from state manager."""
        super().load_state()

        languages = self.state_manager.get_languages_order()
        if not languages:
            languages = [code for code, _ in get_supported_languages()]

        language_icons = {
            code: (get_translator().get_language_name(code), str(FLAGS_DIR / f"{code}.png"))
            for code in languages
        }
        self._lang_select.set_items(language_icons)

        options = self.state_manager.config.selection
        selected_languages = options.selected_languages
        if selected_languages is None:
            selected_languages = [self.state_manager.get_ui_language()]
        self._lang_select.set_selected_keys(selected_languages)

        self._validation_overrides.load_state(options)

        selected_components = self.state_manager.get_selected_components()
        self._component_selector.reload()
        self._catalogue_revision = self._mod_manager.revision
        report = self.import_selection(selected_components, replace=True)
        current_revision = SelectionImport.catalogue_revision(IndexManager.get_indexes())
        revision = options.catalogue_revision
        changed = bool(selected_components and revision and revision != current_revision)
        options.catalogue_revision = current_revision
        # A catalogue change keeping the whole selection has nothing to report
        if report.needs_review:
            self._show_import_report(report, changed)

    def save_state(self) -> None:
        """Save state to state manager."""
        super().save_state()

        # Save options
        options = self.state_manager.config.selection
        options.selected_languages = self._lang_select.selected_keys()
        self._validation_overrides.save_state(options)

        # Save selection
        selection = self.export_selection()
        self.state_manager.set_selected_components(selection)
        options.catalogue_revision = SelectionImport.catalogue_revision(
            IndexManager.get_indexes()
        )

    def retranslate_ui(self) -> None:
        """Update UI text for language change."""
        self._lang_label.setText(tr("page.selection.desired_languages"))
        self._btn_export.setText(tr("page.selection.btn_export"))
        self._btn_import.setText(tr("page.selection.btn_import"))
        self._btn_deselect_all.setText(tr("page.selection.btn_deselect_all"))
        self._btn_add_mods.setText(tr("page.selection.btn_add_mods"))
        self._action_add_archive.setText(tr("page.selection.action_add_archive"))
        self._action_add_archive.setToolTip(tr("page.selection.action_add_archive_tooltip"))
        self._action_scan_mods.setText(tr("page.selection.action_scan_mods"))
        self._action_scan_mods.setToolTip(tr("page.selection.action_scan_mods_tooltip"))
        self._mod_details_title.setText(tr("page.selection.mod_details_title"))
        self._violation_title.setText(tr("page.selection.violation_title"))
        self._action_import_file.setText(tr("page.selection.action_import_file"))
        self._action_import_weidu.setText(tr("page.selection.action_import_weidu"))
        self._search_input.setPlaceholderText(tr("page.selection.search_placeholder"))
        self._validation_overrides.retranslate()
        self._lang_select.retranslate_ui()
        self._author_select.retranslate_ui()
        self._author_select.setToolTip(tr("page.selection.filter.authors_tooltip"))
        self._chk_show_violations.setText(tr("page.selection.filter.violation_only"))
        self._chk_show_violations.setToolTip(tr("page.selection.filter.violation_only_tooltip"))
        self._chk_show_selection.setText(tr("page.selection.filter.selection_only"))
        self._chk_show_selection.setToolTip(tr("page.selection.filter.selection_only_tooltip"))

        self._category_panel.retranslate_ui()
        self._violation_panel.retranslate_ui()
        self._component_selector.retranslate_ui()
        self._details_panel.retranslate_ui()

        # Reapply filters to update display
        self._apply_all_filters()
        self._trigger_validation()

    # ========================================
    # Added mods: archive or game folder scan
    # ========================================

    def _add_mods_from_archive(self) -> None:
        """Add the mods of an archive the user chooses to the catalogue, then show the summary."""
        # The page opens only once a game is chosen
        game_code = self.state_manager.get_selected_game()
        if not game_code:
            return

        download_folder = self.state_manager.get_download_folder()
        download_dir = Path(download_folder) if download_folder else None
        if download_dir is None or not download_dir.is_dir():
            QMessageBox.warning(
                self,
                tr("page.type.quick.archive.title"),
                tr("page.type.quick.archive.no_download_folder"),
            )
            return

        archive_path = select_archive_file(self, download_dir)
        if archive_path is None:
            return

        importer = CustomArchiveImporter(
            CustomModScanner.for_catalogue(self.services.mods, [], game_code), download_dir
        )
        report = import_archive(self, importer, archive_path)
        if report is not None:
            self._show_added_mods(report, tr("page.type.quick.archive.title"))

    def _scan_game_folders(self) -> None:
        """Add the mods extracted in the game folders to the catalogue, then show the summary."""
        game_code = self.state_manager.get_selected_game()
        game_dirs = (
            self.services.games.folders_of(game_code, self.state_manager.get_game_folders())
            if game_code
            else []
        )
        if not game_dirs:
            QMessageBox.warning(
                self,
                tr("page.selection.mod_scan.title"),
                tr("page.selection.mod_scan.no_game_folder"),
            )
            return

        scanner = CustomModScanner.for_catalogue(self.services.mods, game_dirs, game_code)
        try:
            report = ModScanDialog(scanner).scan()
        except Exception as error:
            logger.error(f"Game folder scan failed: {error}", exc_info=True)
            QMessageBox.critical(
                self,
                tr("page.selection.mod_scan.title"),
                tr("page.selection.mod_scan.error", error=str(error)),
            )
            return

        if report is None:
            logger.info("Game folder scan cancelled")
            return

        self._show_added_mods(report, tr("page.selection.mod_scan.summary_title"))

    def _show_added_mods(self, report: ScanReport, title: str) -> None:
        """Load the added and updated mods into the catalogue, then summarize them."""
        self._publish_scanned_mods(report.changed_mod_ids)
        QMessageBox.information(self, title, scan_summary(report))

    def _publish_scanned_mods(self, mod_ids: list[str]) -> None:
        """Load the written custom definitions into the catalogue, without a full reload."""
        if not mod_ids:
            return

        mod_manager = self.services.mods
        for mod_id in mod_ids:
            if not mod_manager.add_mod(mod_id):
                QMessageBox.critical(
                    self,
                    tr("page.selection.mod_scan.title"),
                    tr("page.selection.mod_scan.load_failed", mod_id=mod_id),
                )

        self._reload_catalogue()
        logger.info(f"Component selector reloaded with scanned mods: {mod_ids}")

    def _reload_catalogue(self) -> None:
        """Show the mods added to the catalogue since the tree was built."""
        # The rules of the added mods join the loaded ones, whose wildcards must cover them
        self._rule_manager.load_rules(self._mod_manager.current_language)

        self._component_selector.reload()
        self._catalogue_revision = self._mod_manager.revision
        # The rebuilt tree lost the lock of the forced components, the authors miss the new mods
        if self._current_game:
            self._apply_game(self._current_game)
        else:
            self._apply_all_filters()
        self._trigger_validation()
