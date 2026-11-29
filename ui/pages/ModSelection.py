"""
ModSelection - Page for selecting mods and components with filtering capabilities.

This module provides the main selection interface with category navigation,
search functionality, and hierarchical component selection.
"""

import json
import logging
from typing import cast

from PySide6.QtCore import QEvent, QModelIndex, Qt, QTimer
from PySide6.QtGui import QAction, QHelpEvent, QTextDocument
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from constants import (
    COLOR_BACKGROUND_HIGHLIGHT,
    COLOR_TEXT_HIGHLIGHT,
    FLAGS_DIR,
    JSON_FILE_FILTER,
    MARGIN_SMALL,
    MARGIN_STANDARD,
    MAX_SEARCH_LENGTH,
    MIN_SEARCH_LENGTH,
    SEARCH_DEBOUNCE_DELAY,
    SPACING_LARGE,
    SPACING_MEDIUM,
    SPACING_SMALL,
)
from core.ComponentReference import ComponentReference, IndexManager
from core.CustomModScanner import CustomModScanner
from core.enums.CategoryEnum import CategoryEnum
from core.ModManager import ModManager
from core.RuleManager import RuleManager
from core.SelectionImport import SelectionImport
from core.StateManager import StateManager
from core.TranslationManager import get_supported_languages, get_translator, tr
from core.ValidationOrchestrator import ValidationOrchestrator
from core.WeiDULogParser import WeiDULogParser
from ui.pages.BasePage import BasePage, ButtonConfig
from ui.pages.mod_selection.ComponentContextMenu import ComponentContextMenu
from ui.pages.mod_selection.ComponentSelector import ComponentSelector
from ui.pages.mod_selection.ModDetailsPanel import ModDetailsPanel
from ui.pages.mod_selection.ModScanDialog import ModScanDialog, scan_summary
from ui.pages.mod_selection.SelectionController import SelectionController
from ui.pages.mod_selection.TreeItem import TreeItem
from ui.pages.mod_selection.ViolationPanel import ViolationPanel
from ui.widgets.CategoryButton import CategoryButton
from ui.widgets.MultiSelectComboBox import MultiSelectComboBox

logger = logging.getLogger(__name__)


# ============================================================================
# Highlight Delegate
# ============================================================================


class HighlightDelegate(QStyledItemDelegate):
    """Delegate that highlights search text in tree view items.

    Features:
    - Highlights matching text with yellow background
    - Shows tooltip for truncated text
    """

    # Rendering constants
    TEXT_HORIZONTAL_OFFSET = 27  # Space for checkbox/icon

    def __init__(self, parent=None):
        super().__init__(parent)
        self._search_text = ""

    def set_search_text(self, text: str) -> None:
        """Set text to highlight."""
        self._search_text = text.lower().strip()

    # ========================================
    # Tooltip Support
    # ========================================

    def helpEvent(
        self, event: QHelpEvent, view: QWidget, option: QStyleOptionViewItem, index: QModelIndex
    ) -> bool:
        """Show tooltip if text is truncated."""
        if event.type() != QEvent.Type.ToolTip or not index.isValid():
            return False

        text = index.data()
        if not text:
            return False

        # Check if text is truncated
        if option.fontMetrics.horizontalAdvance(text) > option.rect.width():
            QToolTip.showText(event.globalPos(), text, view)
            return True

        return False

    # ========================================
    # Custom Painting
    # ========================================

    def paint(self, painter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        """Paint item with search text highlighting."""
        # Remove focus outline
        option.state &= ~QStyle.StateFlag.State_HasFocus

        # No search active - use default rendering
        if not self._search_text:
            super().paint(painter, option, index)
            return

        text = index.data(Qt.ItemDataRole.DisplayRole)
        if not text:
            super().paint(painter, option, index)
            return

        # Find search text position
        search_pos = text.lower().find(self._search_text)

        # Search text not found - use default rendering
        if search_pos == -1:
            super().paint(painter, option, index)
            return

        # Render with highlighting
        self._paint_with_highlight(painter, option, index, text, search_pos)

    def _paint_with_highlight(
        self,
        painter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
        text: str,
        search_pos: int,
    ) -> None:
        """Paint item with highlighted search text."""
        style = option.widget.style() if option.widget else QStyle()

        # Draw background, checkbox, icon (but not text)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        opt.features = opt.features & ~QStyleOptionViewItem.ViewItemFeature.HasDisplay
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, option.widget)

        # Get text area rectangle
        text_rect = style.subElementRect(
            QStyle.SubElement.SE_ItemViewItemText, option, option.widget
        )

        # Create HTML with highlighting
        html = self._create_highlighted_html(text, search_pos, len(self._search_text), option)

        # Render HTML text
        self._render_html_text(painter, text_rect, html, option)

    @staticmethod
    def _create_highlighted_html(
        text: str, match_start: int, match_length: int, option: QStyleOptionViewItem
    ) -> str:
        """Create HTML with highlighted match."""
        before = text[:match_start]
        match = text[match_start : match_start + match_length]
        after = text[match_start + match_length :]

        # Get text color based on selection state
        if option.state & QStyle.StateFlag.State_Selected:
            text_color = option.palette.highlightedText().color().name()
        else:
            text_color = option.palette.text().color().name()

        return (
            f'<span style="color: {text_color};">{before}</span>'
            f'<span style="background-color: {COLOR_BACKGROUND_HIGHLIGHT}; '
            f'color: {COLOR_TEXT_HIGHLIGHT}; font-weight: bold;">{match}</span>'
            f'<span style="color: {text_color};">{after}</span>'
        )

    def _render_html_text(
        self, painter, text_rect, html: str, option: QStyleOptionViewItem
    ) -> None:
        """Render HTML text in the text rectangle."""
        doc = QTextDocument()
        doc.setDefaultFont(option.font)
        doc.setHtml(html)
        doc.setTextWidth(text_rect.width())
        doc.setDocumentMargin(0)

        painter.save()

        # Position in text area
        painter.translate(text_rect.topLeft())

        # Vertical centering
        font_metrics = option.fontMetrics
        available_height = text_rect.height()
        font_height = font_metrics.height()
        vertical_offset = (
            (available_height - font_height) / 2 + font_metrics.ascent() - font_metrics.ascent()
        )

        painter.translate(self.TEXT_HORIZONTAL_OFFSET, vertical_offset)

        # Clip to prevent overflow
        painter.setClipRect(0, 0, text_rect.width(), text_rect.height())

        doc.drawContents(painter)

        painter.restore()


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
    """

    # Layout constants
    LEFT_PANEL_WIDTH = 300

    def __init__(self, state_manager: StateManager) -> None:
        super().__init__(state_manager)

        self._mod_manager: ModManager = self.state_manager.get_mod_manager()
        self._rule_manager: RuleManager = self.state_manager.get_rule_manager()
        self._indexes = IndexManager.get_indexes()
        self._category_buttons: dict[CategoryEnum, CategoryButton] = {}
        self._current_category = CategoryEnum.ALL
        self._weidu_parser: WeiDULogParser = WeiDULogParser()
        self._current_game: str | None = None

        # Search debouncing
        self._search_timer = QTimer()
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._apply_search_filter)

        # Validation debounce
        self._validation_timer = QTimer()
        self._validation_timer.setSingleShot(True)
        self._validation_timer.timeout.connect(self._trigger_validation)

        self._selection_controller = SelectionController(self._rule_manager)
        self._validation_orchestrator = ValidationOrchestrator(
            self._rule_manager, self._selection_controller
        )

        self._context_menu = ComponentContextMenu(
            self._selection_controller, self._validation_orchestrator
        )
        self._unresolved_selection: set[str] = set()

        self._component_selector: ComponentSelector | None = None
        self._violation_panel: ViolationPanel | None = None
        self._details_panel: ModDetailsPanel | None = None
        self._right_splitter: QSplitter | None = None
        self._violation_section: QWidget | None = None
        self._right_splitter_sizes: list[int] = []

        self._chk_ignore_warnings: QCheckBox | None = None
        self._chk_ignore_errors: QCheckBox | None = None
        self._chk_show_violations: QCheckBox | None = None

        # Additional buttons
        self._btn_import: QToolButton | None = None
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

        layout.addWidget(self._create_category_panel())
        layout.addWidget(self._create_components_panel())

        return panel

    def _create_category_panel(self) -> QFrame:
        panel = QFrame()
        panel.setFrameShape(QFrame.Shape.StyledPanel)
        panel.setFixedWidth(self.LEFT_PANEL_WIDTH)

        layout = QVBoxLayout(panel)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSpacing(SPACING_SMALL)
        layout.setContentsMargins(0, 0, 10, 0)

        # Title
        self._left_title = self._create_section_title()
        layout.addWidget(self._left_title)

        # Scrollable category list
        scroll = self._create_category_scroll()
        layout.addWidget(scroll)

        return panel

    def _create_category_scroll(self) -> QScrollArea:
        """Create scrollable category list."""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        scroll_content = QWidget()
        layout = QVBoxLayout(scroll_content)
        layout.setSpacing(0)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setContentsMargins(0, 0, 0, 0)

        all_button = self._create_category_button(CategoryEnum.ALL, selected=True)
        layout.addWidget(all_button)

        # Other categories
        for category in CategoryEnum.list_without_all():
            button = self._create_category_button(category)
            layout.addWidget(button)

        scroll.setWidget(scroll_content)
        return scroll

    def _create_category_button(
        self, category: CategoryEnum, selected: bool = False
    ) -> CategoryButton:
        """Create and register a category button."""
        button = CategoryButton(category, 0, selected)
        button.clicked.connect(self._on_category_clicked)
        self._category_buttons[category] = button
        return button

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

        # Validation options
        options_layout = QHBoxLayout()
        options_layout.addStretch()

        self._chk_ignore_warnings = QCheckBox(tr("page.selection.ignore_warnings"))
        options_layout.addWidget(self._chk_ignore_warnings)

        self._chk_ignore_errors = QCheckBox(tr("page.selection.ignore_errors"))
        options_layout.addWidget(self._chk_ignore_errors)

        layout.addLayout(options_layout)

        self._mod_details_title = self._create_section_title()
        layout.addWidget(self._mod_details_title)

        self._details_panel = ModDetailsPanel(self._mod_manager)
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

        self._violation_panel = ViolationPanel(self._selection_controller)
        self._violation_panel.set_orchestrator(self._validation_orchestrator)
        self._violation_panel.set_context_menu(self._context_menu)
        layout.addWidget(self._violation_panel, stretch=1)

        self._violation_section = panel

        return panel

    def _create_additional_buttons(self):
        """Create additional buttons."""
        # Import selection
        self._btn_import = QToolButton()
        self._btn_import.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_import.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)

        menu = QMenu(self._btn_import)

        self._action_import_file = QAction("", self._btn_import)
        self._action_import_file.triggered.connect(self._import_selection_file)
        self._action_import_weidu = QAction("", self._btn_import)
        self._action_import_weidu.triggered.connect(self._import_selection_weidu)

        menu.addAction(self._action_import_file)
        menu.addAction(self._action_import_weidu)

        self._btn_import.setMenu(menu)
        self._btn_import.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)

        # Export selection
        self._btn_export = self._create_action_button(self._export_selection)

        self._btn_scan_mods = self._create_action_button(self._scan_game_folders)

        # Export selection
        self._btn_deselect_all = self._create_action_button(self._deselect_all)

    def _create_filters_section(self) -> QWidget:
        """Create filters section avec recherche, langues ET violations."""
        filters_widget = QWidget()
        filters_layout = QVBoxLayout(filters_widget)
        filters_layout.setContentsMargins(0, 0, 0, 0)
        filters_layout.setSpacing(SPACING_SMALL)

        # Search bar
        self._search_input = QLineEdit()
        self._search_input.setPlaceholderText(tr("page.selection.search_placeholder"))
        self._search_input.setClearButtonEnabled(True)
        self._search_input.setMaxLength(MAX_SEARCH_LENGTH)
        self._search_input.textChanged.connect(self._on_search_changed)
        filters_layout.addWidget(self._search_input)

        sub_filters_layout = QHBoxLayout()
        sub_filters_layout.setContentsMargins(0, 0, 0, 0)
        sub_filters_layout.setSpacing(SPACING_SMALL)

        # Languages
        self._lang_label = QLabel()
        sub_filters_layout.addWidget(self._lang_label)

        self._lang_select = MultiSelectComboBox(show_text_selection=False)
        self._lang_select.setMinimumWidth(120)
        self._lang_select.selection_changed.connect(self._apply_all_filters)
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
        self._component_selector.item_clicked_signal.connect(self._on_item_clicked)
        self._violation_panel.violation_resolved.connect(self._on_violation_resolved)
        self._violation_panel.violations_display_changed.connect(
            self._set_violation_section_visible
        )
        self._chk_ignore_warnings.stateChanged.connect(self._on_validation_option_changed)
        self._chk_ignore_errors.stateChanged.connect(self._on_validation_option_changed)

    # ========================================
    # Event Handlers
    # ========================================

    def _on_category_clicked(self, category: CategoryEnum) -> None:
        """Handle category button click."""
        # Update button states
        for cat, button in self._category_buttons.items():
            button.set_selected(cat == category)

        self._current_category = category
        self._apply_all_filters()

        logger.debug(f"Category selected: {category.value}")

    def _on_search_changed(self, text: str) -> None:
        """Handle search text change with debouncing."""
        self._search_timer.stop()

        # Only apply filter if text is empty or meets minimum length
        if len(text) == 0 or len(text) >= MIN_SEARCH_LENGTH:
            self._search_timer.start(SEARCH_DEBOUNCE_DELAY)

    def _apply_search_filter(self) -> None:
        """Apply search filter after debounce delay."""
        text = self._search_input.text()

        # Update highlight delegate
        self._highlight_delegate.set_search_text(text)

        # Apply all filters
        self._apply_all_filters()

        # Refresh view to show highlights
        self._component_selector.viewport().update()

        logger.debug(f"Search filter applied: '{text}'")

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

    def _on_validation_option_changed(self) -> None:
        """Handle validation option change."""
        self.notify_navigation_changed()

    def _on_violation_resolved(self) -> None:
        """Handle violation resolution."""
        current_index = self._component_selector.currentIndex()
        if current_index.isValid():
            source_index = self._component_selector._proxy_model.mapToSource(current_index)
            item = self._component_selector._model.itemFromIndex(source_index)

            if isinstance(item, TreeItem):
                self._violation_panel.update_for_reference(item.reference)

        if self._chk_show_violations.checkState() == Qt.CheckState.Checked:
            self._component_selector._proxy_model.invalidateFilter()

    def _deselect_all(self) -> None:
        # Ask for confirmation
        reply = QMessageBox.question(
            self,
            tr("page.selection.deselect_all_confirm_title"),
            tr("page.selection.deselect_all_confirm_message"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )

        if reply != QMessageBox.StandardButton.Yes:
            return

        self._unresolved_selection.clear()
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
                self._unresolved_selection.clear()
            # Ancestors recorded by export must not select their other children.
            ancestors = set()
            for ref in report.kept:
                parent = indexes.get_parent(ref)
                while parent:
                    ancestors.add(parent)
                    parent = indexes.get_parent(parent)
            existing = self._selection_controller.selection_snapshot()
            leaves = sorted(report.kept - ancestors, key=str)
            for ref in leaves:
                self._selection_controller.select(ref, emit_validation=False)
            if report.unanswered:
                selection = set(self._selection_controller.selection_snapshot())
                for prompt in report.unanswered:
                    supplied = existing.intersection(indexes.get_children(prompt))
                    if not supplied:
                        selection.difference_update(indexes.get_children(prompt))
                self._selection_controller.apply_selection(selection)
            rejected = report.kept - indexes.selection_index
            report.missing.update(map(str, rejected))
            report.kept.difference_update(rejected)
            self._unresolved_selection.update(report.missing | report.ambiguous)
        finally:
            self._validation_orchestrator.enable_validation(True)
            self._trigger_validation()
        return report

    def export_selection(self) -> list[str]:
        selected = self._selection_controller.get_selected_components()
        return sorted(set(map(str, selected)) | self._unresolved_selection)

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
            with open(file_path, "r", encoding="utf-8") as f:
                components_to_select = json.load(f)

            revision = None
            if isinstance(components_to_select, dict):
                revision = components_to_select.get("catalogue_revision")
                components_to_select = components_to_select["components"]
            self._apply_imported_selection(components_to_select, replace, file_path, revision)

        except json.JSONDecodeError as e:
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
            name_filter="WeiDU Log (WeiDU.log);;Log Files (*.log)",
        )

        if not file_path:
            return

        try:
            components_to_select = self._weidu_parser.parse_file(
                file_path, strict=True
            ).get_component_ids()
            self._apply_imported_selection(components_to_select, replace, file_path)

        except Exception as e:
            logger.error("Error importing WeiDU.log: %s", e)
            QMessageBox.critical(
                self,
                tr("page.selection.import_error_title"),
                tr("page.selection.import_error_weidu", error=str(e)),
            )

    def _show_import_dialog(self, title: str, name_filter: str) -> tuple[str | None, bool]:
        """Show file import dialog with replace checkbox.

        Args:
            title: Dialog window title
            name_filter: File type filter string

        Returns:
            Tuple of (file_path, replace_flag). file_path is None if cancelled.
        """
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
        self,
        components_to_select: list[str],
        replace: bool,
        file_path: str,
        revision: str | None = None,
    ) -> None:
        report = self.import_selection(components_to_select, replace)
        changed = bool(
            revision
            and revision != SelectionImport.catalogue_revision(IndexManager.get_indexes())
        )
        self._show_import_report(report, changed)

    def _show_import_report(self, report: SelectionImport, changed: bool) -> None:
        dialog = QMessageBox(self)
        dialog.setWindowTitle(tr("page.selection.import_success_title"))
        summary = tr(
            "page.selection.import_summary",
            kept=len(report.kept),
            remapped=len(report.remapped),
            missing=len(report.missing | set(map(str, report.unanswered))),
            ambiguous=len(report.ambiguous),
        )
        if changed:
            summary += "\n" + tr("page.selection.catalogue_changed")
        dialog.setText(summary)
        dialog.setDetailedText(self._import_report_text(report))
        keep = dialog.addButton(QMessageBox.StandardButton.Ok)
        discard = None
        if report.missing or report.ambiguous:
            discard = dialog.addButton(
                tr("page.selection.discard_unresolved"), QMessageBox.ButtonRole.DestructiveRole
            )
        dialog.setDefaultButton(keep)
        dialog.exec()
        if discard is not None and dialog.clickedButton() == discard:
            self._unresolved_selection.difference_update(report.missing | report.ambiguous)
            self.notify_navigation_changed()

    @staticmethod
    def _import_report_text(report: SelectionImport) -> str:
        return tr(
            "page.selection.import_report",
            kept=", ".join(sorted(map(str, report.kept))) or "—",
            remapped=", ".join(f"{key} → {ref}" for key, ref in report.remapped.items()) or "—",
            missing=", ".join(sorted(report.missing | set(map(str, report.unanswered)))) or "—",
            ambiguous=", ".join(sorted(report.ambiguous)) or "—",
        )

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
        """Apply all active filters to component selector."""
        # Prepare filter parameters
        text = self._search_input.text()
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
        )

        # Expand/collapse based on search
        if text:
            self._component_selector.expandAll()
        else:
            self._component_selector.collapseAll()

        self._update_statistics()

    def _on_violations_filter_changed(self, state) -> None:
        show_only = state == Qt.CheckState.Checked.value

        logger.info(f"Violations filter changed: {show_only}")

        self._component_selector._proxy_model.set_show_violations_only(show_only)

        if show_only:
            self._component_selector.expandAll()
        else:
            self._component_selector.collapseAll()

        self._update_statistics()

    def _on_selection_filter_changed(self, state) -> None:
        show_only = state == Qt.CheckState.Checked.value

        logger.info(f"Selection filter changed: {show_only}")

        self._component_selector._proxy_model.set_show_selection_only(show_only)

        if show_only:
            self._component_selector.expandAll()
        else:
            self._component_selector.collapseAll()

        self._update_statistics()

    def _update_statistics(self) -> None:
        """Update category counters based on current filters."""
        filtered_counts = self._component_selector.get_filtered_mod_count_by_category()

        for category in CategoryEnum:
            count = filtered_counts.get(category.value, 0)
            self._category_buttons[category].update_count(count)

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
            self._btn_scan_mods,
        ]

    def get_previous_button_config(self) -> ButtonConfig:
        """Configure previous button."""
        return ButtonConfig(visible=True, enabled=True, text=tr("button.previous"))

    def can_go_to_next_page(self) -> bool:
        """Check if can proceed to next page."""
        if self._unresolved_selection or self._selection_controller.get_selection_count() == 0:
            return False

        indexes = IndexManager.get_indexes()
        if any(
            ref.is_sub()
            and not any(indexes.is_selected(child) for child in indexes.get_children(ref))
            for ref in indexes.selection_index
        ):
            return False

        orchestrator = self._validation_orchestrator
        blocked_by_errors = (
            orchestrator.has_errors() and not self._chk_ignore_errors.isChecked()
        )
        blocked_by_warnings = (
            orchestrator.has_warnings() and not self._chk_ignore_warnings.isChecked()
        )
        return not (blocked_by_errors or blocked_by_warnings)

    def on_page_shown(self) -> None:
        """Called when page becomes visible."""
        super().on_page_shown()

        selected_game = self.state_manager.get_selected_game()
        if selected_game != self._current_game:
            game = self.state_manager.get_game_manager().get(selected_game)
            self._selection_controller.set_game(game)
            self._component_selector.set_game(selected_game)
            self._apply_all_filters()

        self._search_input.setFocus()

        QTimer.singleShot(200, self._trigger_validation)

    def load_state(self) -> None:
        """Load state from state manager."""
        super().load_state()

        # FIXME: Lorsqu'on annule une installation, cela rajoute les items déjà présents
        # Ajouter uniquement à l'initialisation de la page
        # Avoir un objet Language ?
        languages = self.state_manager.get_languages_order()
        if not languages:
            languages = [code for code, _ in get_supported_languages()]

        language_icons = {
            code: (get_translator().get_language_name(code), str(FLAGS_DIR / f"{code}.png"))
            for code in languages
        }
        self._lang_select.set_items(language_icons)

        selected_languages = self.state_manager.get_page_option(
            self.get_page_id(), "selected_languages", [self.state_manager.get_ui_language()]
        )
        self._lang_select.set_selected_keys(selected_languages)

        self._chk_ignore_errors.setChecked(
            self.state_manager.get_page_option(self.get_page_id(), "ignore_errors", False)
        )
        self._chk_ignore_warnings.setChecked(
            self.state_manager.get_page_option(self.get_page_id(), "ignore_warnings", False)
        )

        selected_components = self.state_manager.get_selected_components()
        self._component_selector.reload()
        report = self.import_selection(selected_components, replace=True)
        current_revision = SelectionImport.catalogue_revision(IndexManager.get_indexes())
        revision = self.state_manager.get_page_option(
            self.get_page_id(), "catalogue_revision", None
        )
        changed = bool(selected_components and revision and revision != current_revision)
        self.state_manager.set_page_option(
            self.get_page_id(), "catalogue_revision", current_revision
        )
        # A catalogue change keeping the whole selection has nothing to report
        if report.remapped or report.missing or report.ambiguous or report.unanswered:
            self._show_import_report(report, changed)

    def save_state(self) -> None:
        """Save state to state manager."""
        super().save_state()

        # Save options
        self.state_manager.set_page_option(
            self.get_page_id(), "selected_languages", self._lang_select.selected_keys()
        )
        self.state_manager.set_page_option(
            self.get_page_id(), "ignore_errors", self._chk_ignore_errors.isChecked()
        )
        self.state_manager.set_page_option(
            self.get_page_id(), "ignore_warnings", self._chk_ignore_warnings.isChecked()
        )

        # Save selection
        selection = self.export_selection()
        self.state_manager.set_selected_components(selection)
        self.state_manager.set_page_option(
            self.get_page_id(),
            "catalogue_revision",
            SelectionImport.catalogue_revision(IndexManager.get_indexes()),
        )

    def retranslate_ui(self) -> None:
        """Update UI text for language change."""
        self._lang_label.setText(tr("page.selection.desired_languages"))
        self._left_title.setText(tr("page.selection.select_category"))
        self._btn_export.setText(tr("page.selection.btn_export"))
        self._btn_import.setText(tr("page.selection.btn_import"))
        self._btn_deselect_all.setText(tr("page.selection.btn_deselect_all"))
        self._btn_scan_mods.setText(tr("page.selection.btn_scan_mods"))
        self._btn_scan_mods.setToolTip(tr("page.selection.btn_scan_mods_tooltip"))
        self._mod_details_title.setText(tr("page.selection.mod_details_title"))
        self._violation_title.setText(tr("page.selection.violation_title"))
        self._action_import_file.setText(tr("page.selection.action_import_file"))
        self._action_import_weidu.setText(tr("page.selection.action_import_weidu"))
        self._search_input.setPlaceholderText(tr("page.selection.search_placeholder"))
        self._chk_ignore_warnings.setText(tr("page.selection.ignore_warnings"))
        self._chk_ignore_errors.setText(tr("page.selection.ignore_errors"))
        self._chk_show_violations.setText(tr("page.selection.filter.violation_only"))
        self._chk_show_violations.setToolTip(tr("page.selection.filter.violation_only_tooltip"))
        self._chk_show_selection.setText(tr("page.selection.filter.selection_only"))
        self._chk_show_selection.setToolTip(tr("page.selection.filter.selection_only_tooltip"))

        # Update category buttons
        for button in self._category_buttons.values():
            button.retranslate_ui()

        self._violation_panel.retranslate_ui()
        self._component_selector.retranslate_ui()
        self._details_panel.retranslate_ui()

        # Reapply filters to update display
        self._apply_all_filters()
        self._trigger_validation()

    # ========================================
    # Game folder scan
    # ========================================

    def _scan_game_folders(self) -> None:
        """Add the mods extracted in the game folders to the catalogue, then show the summary."""
        game_code = self.state_manager.get_selected_game()
        game_dirs = self.state_manager.get_game_paths(game_code) if game_code else []
        if not game_dirs:
            QMessageBox.warning(
                self,
                tr("page.selection.mod_scan.title"),
                tr("page.selection.mod_scan.no_game_folder"),
            )
            return

        scanner = CustomModScanner.for_catalogue(
            self.state_manager.get_mod_manager(), game_dirs, game_code
        )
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

        self._publish_scanned_mods(report.changed_mod_ids)
        QMessageBox.information(
            self, tr("page.selection.mod_scan.summary_title"), scan_summary(report)
        )

    def _publish_scanned_mods(self, mod_ids: list[str]) -> None:
        """Load the written custom definitions into the catalogue, without a full reload."""
        if not mod_ids:
            return

        mod_manager = self.state_manager.get_mod_manager()
        for mod_id in mod_ids:
            if not mod_manager.add_mod(mod_id):
                QMessageBox.critical(
                    self,
                    tr("page.selection.mod_scan.title"),
                    tr("page.selection.mod_scan.load_failed", mod_id=mod_id),
                )

        # Wildcards of the loaded rules must cover the added mods
        self._rule_manager.rebuild_indexes()

        self._component_selector.reload()
        self._apply_all_filters()
        self._update_statistics()
        self._trigger_validation()

        logger.info(f"Component selector reloaded with scanned mods: {mod_ids}")
