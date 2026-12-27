"""
ComponentSelector - Hierarchical widget for mod and component selection.

This module provides a tree-based component selector with filtering capabilities,
supporting different component types (STD, MUC, SUB) with their specific behaviors.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import logging

from PySide6.QtCore import QModelIndex, QSortFilterProxyModel, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFontMetrics, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QHeaderView, QStyledItemDelegate, QTreeView

from core.ComponentReference import ComponentReference, IndexManager
from core.enums.CategoryEnum import CategoryEnum
from core.Mod import Component, Mod, MucComponent, SubComponent
from core.ModManager import ModManager
from core.RuleManager import RuleManager
from core.TranslationManager import tr
from ui.ItemRoles import ROLE_COMPONENT, ROLE_MOD, ROLE_PROMPT_KEY
from ui.pages.mod_selection.ComponentContextMenu import ComponentContextMenu
from ui.pages.mod_selection.SelectionController import SelectionController
from ui.pages.mod_selection.TreeItem import TreeItem
from ui.Stylesheet import (
    COLOR_ERROR,
    COLOR_INFO,
    COLOR_STATUS_COMPLETE,
    COLOR_STATUS_NONE,
    COLOR_STATUS_PARTIAL,
    COLOR_WARNING,
    ICON_ERROR,
    ICON_INFO,
    ICON_WARNING,
)

logger = logging.getLogger(__name__)


# ============================================================================
# Enums and Data Classes
# ============================================================================


@dataclass(frozen=True)
class FilterCriteria:
    """Encapsulates all filter criteria."""

    text: str = ""
    game: str = ""
    category: str = ""
    languages: set[str] = field(default_factory=set)
    authors: set[str] = field(default_factory=set)


# ============================================================================
# Filter Engine
# ============================================================================


class FilterEngine:
    """Tells whether a row of the tree matches filter criteria."""

    __slots__ = ("criteria", "_text")

    def __init__(self, criteria: FilterCriteria | None = None) -> None:
        self.criteria = criteria or FilterCriteria()
        self._text = self.criteria.text.lower()

    def matches_item(self, index: QModelIndex) -> bool:
        """Check if an item matches all active filters."""
        criteria = self.criteria

        if self._text and not self._matches_text_in_branch(index):
            return False

        if criteria.game and not self._matches_game(index):
            return False

        if criteria.category and not self._matches_category(index):
            return False

        if criteria.languages:
            mod = index.data(ROLE_MOD)
            if not mod or not mod.supports_language(criteria.languages):
                return False

        if criteria.authors:
            mod = index.data(ROLE_MOD)
            if not mod or criteria.authors.isdisjoint(mod.authors):
                return False

        return True

    def _matches_text_in_branch(self, index: QModelIndex) -> bool:
        """Check if the row, or one of its ancestors, holds the searched text.

        A found row shows all its descendants, so a mod found by its name lists
        its components; the other filters still apply to each of them.
        """
        while index.isValid():
            if self._matches_text(index):
                return True
            index = index.parent()

        return False

    def _matches_text(self, index: QModelIndex) -> bool:
        """Check if the displayed text, or a name of a mod row, holds the searched text."""
        text = index.data(Qt.ItemDataRole.DisplayRole)
        if text and self._text in text.lower():
            return True

        # A mod displayed under its local name is still found by its mod name or its TP2
        mod = index.data(ROLE_MOD)
        return (
            mod is not None
            and index.data(ROLE_COMPONENT) is None
            and (self._text in mod.name.lower() or self._text in mod.tp2)
        )

    def _matches_category(self, index: QModelIndex) -> bool:
        """Check if item is listed under the category filter.

        A mod row only matches through one of its components listed under the
        category and available for the filtered game, so the category never
        shows a mod with nothing to select.
        """
        category = self.criteria.category
        game = self.criteria.game

        component = index.data(ROLE_COMPONENT)
        if component:
            return category in component.get_categories()

        mod = index.data(ROLE_MOD)
        if not mod or category not in mod.categories:
            return False

        model = index.model()
        if not model.hasChildren(index):
            return True

        for row in range(model.rowCount(index)):
            child = model.index(row, 0, index).data(ROLE_COMPONENT)
            if (
                child
                and category in child.get_categories()
                and (not game or child.supports_game(game))
            ):
                return True

        return False

    def _matches_game(self, index: QModelIndex) -> bool:
        """Check if item matches game filter."""
        component = index.data(ROLE_COMPONENT)
        if component:
            return component.supports_game(self.criteria.game)

        mod = index.data(ROLE_MOD)
        if mod:
            return mod.supports_game(self.criteria.game)

        return False


# ============================================================================
# Hierarchical Filter Proxy Model
# ============================================================================


class HierarchicalFilterProxyModel(QSortFilterProxyModel):
    """Proxy model filtering the tree of mods and components.

    Recursive filtering keeps the ancestors of every accepted row: a row only
    has to check itself.

    Sorting and filtering are not dynamic: a check or status change would
    otherwise filter the whole branch of its mod again. The owner sorts after
    renaming the rows and filters again after a selection or validation change;
    each filtering sorts again, since Qt does not put back in order the rows it
    shows again.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._filter_engine = FilterEngine()
        self._indexes = IndexManager.get_indexes()
        self._show_violations_only = False
        self._show_selection_only = False

        # Configuration
        self.setRecursiveFilteringEnabled(True)
        self.setDynamicSortFilter(False)
        self.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.setSortCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.setSortLocaleAware(True)

    # ========================================
    # Public API
    # ========================================

    def set_show_violations_only(self, show: bool) -> None:
        """Toggle violations filter."""
        if self._show_violations_only == show:
            return
        self._show_violations_only = show
        self._filter_again()

    def set_show_selection_only(self, show: bool) -> None:
        """Toggle selection filter."""
        if self._show_selection_only == show:
            return
        self._show_selection_only = show
        self._filter_again()

    def refresh_state_filters(self) -> None:
        """Filter the rows again when a filter depends on the selection or its violations."""
        if self._show_selection_only or self._show_violations_only:
            self._filter_again()

    def set_filter_criteria(self, criteria: FilterCriteria) -> None:
        """Set all filter criteria at once."""
        self._filter_engine = FilterEngine(criteria)
        self._filter_again()

    def sort_mods(self) -> None:
        """Sort the mods by their displayed name."""
        self.sort(0, Qt.SortOrder.AscendingOrder)

    def _filter_again(self) -> None:
        self.invalidateFilter()
        self.sort_mods()

    def get_filter_criteria(self) -> FilterCriteria:
        """Get current filter criteria."""
        return self._filter_engine.criteria

    def lessThan(self, left: QModelIndex, right: QModelIndex) -> bool:
        """Compare two items for sorting.

        Only sorts first level (mods), not children.
        """
        # Don't sort if we're in children (preserve insertion order)
        if left.parent().isValid():
            return left.row() < right.row()

        return super().lessThan(left, right)

    # ========================================
    # Filtering Logic
    # ========================================

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        """Determine if a row should be displayed."""
        source_model = self.sourceModel()
        index = source_model.index(source_row, 0, source_parent)

        if not self._filter_engine.matches_item(index):
            return False

        item = source_model.itemFromIndex(index)
        if item is None:
            return True

        if self._show_selection_only and item.checkState() == Qt.CheckState.Unchecked:
            return False

        return not self._show_violations_only or self._shows_violations(item)

    def _shows_violations(self, item: QStandardItem) -> bool:
        """A mod row through its components' violations, another row through its own.

        Unlike the status icons, the mod's own violations and deeper rows are not
        looked at (AN-03).
        """
        if not isinstance(item, TreeItem):
            return False

        if not item.reference.is_mod():
            return self._indexes.has_selection_violations(item.reference)

        children = (item.child(row, 0) for row in range(item.rowCount()))
        return any(
            isinstance(child, TreeItem)
            and self._indexes.has_selection_violations(child.reference)
            for child in children
        )


class StatusColumnDelegate(QStyledItemDelegate):
    """Delegate for status column with violation icons."""

    ICON_SPACING = 4

    def __init__(self, indexes, rule_manager: RuleManager | None = None, parent=None):
        super().__init__(parent)
        self._indexes = indexes
        self._rule_manager = rule_manager

    def paint(self, painter, option, index):
        super().paint(painter, option, index)

        # Map to source model if needed
        source_index = index
        if hasattr(index.model(), "mapToSource"):
            source_index = index.model().mapToSource(index)

        # Get item from first column (name)
        item = source_index.model().itemFromIndex(source_index.siblingAtColumn(0))
        if not isinstance(item, TreeItem):
            return

        try:
            icons_to_draw = self._get_icons_for_reference(item.reference)
            self._draw_icons(painter, option.rect, icons_to_draw)

        except (ValueError, AttributeError) as e:
            logger.debug(f"Could not render status: {e}")

    def _get_icons_for_reference(
        self, reference: ComponentReference
    ) -> list[tuple[str, QColor]]:
        """Icons of the violations of the reference and all its descendants.

        The information icon is the component's own: it does not rise to its mod.
        """
        has_error, has_warning = self._indexes.branch_severity(reference)

        icons = []
        if has_error:
            icons.append((ICON_ERROR, QColor(COLOR_ERROR)))
        if has_warning:
            icons.append((ICON_WARNING, QColor(COLOR_WARNING)))
        if self._rule_manager and self._rule_manager.optional_dependencies(reference):
            icons.append((ICON_INFO, QColor(COLOR_INFO)))

        return icons

    def _draw_icons(self, painter, rect, icons: list[tuple[str, QColor]]) -> None:
        """Draw icons in the rect."""
        if not icons:
            return

        painter.save()

        font = painter.font()
        font.setBold(True)
        font.setPointSize(font.pointSize() + 1)
        painter.setFont(font)

        fm = QFontMetrics(font)

        # Calculate positions (horizontally centered)
        total_width = sum(fm.horizontalAdvance(icon[0]) for icon in icons)
        total_width += self.ICON_SPACING * (len(icons) - 1)

        x = rect.x() + (rect.width() - total_width) // 2
        y = rect.center().y() + fm.height() // 3

        for icon_text, color in icons:
            painter.setPen(color)
            painter.drawText(x, y, icon_text)
            x += fm.horizontalAdvance(icon_text) + self.ICON_SPACING

        painter.restore()


# ============================================================================
# Main Component Selector Widget
# ============================================================================


class ComponentSelector(QTreeView):
    """Hierarchical widget for mod and component selection."""

    item_clicked_signal = Signal(ComponentReference)

    def __init__(self, mod_manager: ModManager, controller: SelectionController, parent=None):
        super().__init__(parent)

        self._mod_manager = mod_manager
        self._controller = controller
        self._context_menu: ComponentContextMenu | None = None
        self._rule_manager: RuleManager | None = None
        self._indexes = IndexManager.get_indexes()
        self._current_game: str | None = None

        # Check changes of a cascade arrive one by one: each mod status is counted once, after it.
        self._mods_to_count: dict[ComponentReference, TreeItem] = {}
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.setInterval(0)
        self._status_timer.timeout.connect(self._update_pending_mod_statuses)

        # The rows are built by reload(), once the page loads its state
        self._setup_model()
        self._setup_ui()
        self._connect_signals()

        logger.info("ComponentSelector initialized")

    def set_context_menu(self, context_menu: ComponentContextMenu):
        """Set the context menu builder to use."""
        self._context_menu = context_menu

    def set_rule_manager(self, rule_manager: RuleManager) -> None:
        """Set the rules the status column shows the optional dependencies of."""
        self._rule_manager = rule_manager

    # ========================================
    # Initialization
    # ========================================

    def _setup_model(self) -> None:
        """Setup model and proxy."""
        self._model = QStandardItemModel()

        self._proxy_model = HierarchicalFilterProxyModel()
        self._proxy_model.setSourceModel(self._model)
        self._proxy_model.setFilterKeyColumn(-1)

        self.setModel(self._proxy_model)

    def _setup_ui(self) -> None:
        """Configure UI."""
        self.setEditTriggers(QTreeView.EditTrigger.NoEditTriggers)
        self.setExpandsOnDoubleClick(False)

    def _configure_table(self) -> None:
        """Configure tree view header."""
        header = self.header()
        header.setHighlightSections(False)
        header.setSectionsClickable(False)
        header.setSectionsMovable(False)
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        self.setColumnWidth(1, 80)  # Selection
        self.setColumnWidth(2, 50)  # Status

        self._status_delegate = StatusColumnDelegate(self._indexes, self._rule_manager, self)
        self.setItemDelegateForColumn(2, self._status_delegate)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

    def _connect_signals(self) -> None:
        """Connect to controller signals."""
        self.clicked.connect(self._on_item_clicked)
        self.customContextMenuRequested.connect(self._show_row_context_menu)
        self._controller.selection_changed.connect(self._on_controller_selection_changed)
        self._controller.selections_bulk_changed.connect(self._on_controller_bulk_changed)

    # ========================================
    # Data Loading
    # ========================================

    def reload(self) -> None:
        """Build the tree from the catalogue: rows, labels, headers and mod statuses."""
        self._load_data()
        self._configure_table()
        self._set_header_labels()
        self._update_all_mod_statuses()

    def _load_data(self) -> None:
        """Load mods and components into tree.

        The rows are built away from the proxy, which then sorts and filters them once.
        """
        self._mods_to_count.clear()
        self._proxy_model.setSourceModel(None)
        self._model.clear()
        root = self._model.invisibleRootItem()

        for mod in self._mod_manager.get_all_mods().values():
            mod_item = TreeItem.create_mod(mod)
            for component in mod.get_components():
                self._append_row(mod_item, self._create_component_item(mod, component))
            self._append_row(root, mod_item, self._create_selection_item())

        self._proxy_model.setSourceModel(self._model)
        self._proxy_model.sort_mods()

    def _create_component_item(self, mod: Mod, component: Component) -> TreeItem:
        """Component item with its MUC options or its SUB prompts and their answers."""
        item = TreeItem.create_component(mod, component)

        if isinstance(component, MucComponent):
            for option in component.components.values():
                self._append_row(item, TreeItem.create_muc_option(mod, option, option.key))

        elif isinstance(component, SubComponent):
            for prompt in component.prompts.values():
                prompt_item = TreeItem.create_sub_prompt(mod, component, prompt)
                for option_key in prompt.options:
                    option_item = TreeItem.create_sub_option(mod, component, prompt, option_key)
                    self._append_row(prompt_item, option_item)
                self._append_row(item, prompt_item)

        return item

    def _append_row(
        self, parent: QStandardItem, item: TreeItem, selection: QStandardItem | None = None
    ) -> None:
        """Append an item with its label, selection and status cells, indexed by its reference."""
        self._indexes.register_tree_item(item.reference, item)
        item.setText(item.label())
        parent.appendRow([item, selection or QStandardItem(""), QStandardItem("")])

    @staticmethod
    def _create_selection_item() -> QStandardItem:
        """Create status column item."""
        item = QStandardItem(tr("widget.component_selector.selection.none", total=0))
        item.setForeground(QColor(COLOR_STATUS_NONE))
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        return item

    # ========================================
    # Event Handlers
    # ========================================

    def _show_row_context_menu(self, position):
        """Display context menu for a row (all violations)."""
        index = self.indexAt(position)
        if not index.isValid():
            return

        source_index = self._proxy_model.mapToSource(index)
        item = self._model.itemFromIndex(source_index.siblingAtColumn(0))

        if isinstance(item, TreeItem):
            global_pos = self.viewport().mapToGlobal(position)
            self._context_menu.show_menu(item, global_pos)

    def _on_item_clicked(self, index: QModelIndex) -> None:
        """Handle click - distinguish checkbox vs expand."""
        if not index.isValid():
            return

        source_index = self._proxy_model.mapToSource(index)
        item = self._model.itemFromIndex(source_index)

        source_model = index.model().sourceModel()
        root_index = source_index.sibling(source_index.row(), 0)
        root_item = source_model.itemFromIndex(root_index)

        if isinstance(item, TreeItem):
            rect = self.visualRect(index)
            click_pos = self.viewport().mapFromGlobal(QCursor.pos())
            checkbox_zone = rect.left() + 35

            if click_pos.x() <= checkbox_zone:
                old_state = item.checkState()
                success = self._controller.toggle(item.reference)

                if not success:
                    item.setCheckState(old_state)
                return

        else:
            item = root_item
            index = self._proxy_model.mapFromSource(root_index)

        if item.rowCount() > 0:
            self.setExpanded(index, not self.isExpanded(index))

        self.item_clicked_signal.emit(item.reference)

    def _on_controller_selection_changed(
        self, reference: ComponentReference, is_selected: bool
    ) -> None:
        """Check or uncheck the row; its mod status is counted after the cascade."""
        self._set_checked(reference, is_selected)
        self._status_timer.start()

    def _on_controller_bulk_changed(
        self, selected: list[ComponentReference], unselected: list[ComponentReference]
    ) -> None:
        """Check or uncheck every row, then count the status of their mods."""
        for reference in unselected:
            self._set_checked(reference, False)
        for reference in selected:
            self._set_checked(reference, True)

        self._update_pending_mod_statuses()

    def _set_checked(self, reference: ComponentReference, checked: bool) -> None:
        """Show the selection of a row and mark its mod for a status count."""
        item = self._indexes.get_tree_item(reference)
        if not isinstance(item, TreeItem):
            return

        check_state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        if item.checkState() != check_state:
            item.setCheckState(check_state)

        mod_item = self._indexes.get_tree_item(ComponentReference.for_mod(reference.mod_id))
        if isinstance(mod_item, TreeItem):
            self._mods_to_count[mod_item.reference] = mod_item

    # ========================================
    # Status Updates
    # ========================================

    def _update_pending_mod_statuses(self) -> None:
        """Count the status of the mods whose rows changed since the last count."""
        self._status_timer.stop()
        mod_items = list(self._mods_to_count.values())
        self._mods_to_count.clear()

        for mod_item in mod_items:
            self._update_mod_status(mod_item)

    def _update_mod_status(self, mod_item: TreeItem) -> None:
        """Update mod selection status."""
        total_components = 0
        total_checked = 0

        for row in range(mod_item.rowCount()):
            child = mod_item.child(row, 0)
            if not child:
                continue

            if self._current_game:
                component = child.data(ROLE_COMPONENT)
                if component and not component.supports_game(self._current_game):
                    continue

            total_components += 1
            if child.checkState() == Qt.CheckState.Checked:
                total_checked += 1

        parent = mod_item.parent()
        status_item = (
            parent.child(mod_item.row(), 1) if parent else self._model.item(mod_item.row(), 1)
        )

        if not status_item:
            return

        if total_checked == 0:
            text = tr("widget.component_selector.selection.none", total=total_components)
            color = COLOR_STATUS_NONE
            mod_item.setCheckState(Qt.CheckState.Unchecked)
        elif total_checked == total_components:
            text = tr(
                "widget.component_selector.selection.complete",
                count=total_checked,
                total=total_components,
            )
            color = COLOR_STATUS_COMPLETE
            mod_item.setCheckState(Qt.CheckState.Checked)
        else:
            text = tr(
                "widget.component_selector.selection.partial",
                count=total_checked,
                total=total_components,
            )
            color = COLOR_STATUS_PARTIAL
            mod_item.setCheckState(Qt.CheckState.PartiallyChecked)

        status_item.setText(text)
        status_item.setForeground(QColor(color))

    def _update_all_mod_statuses(self) -> None:
        """Update status for all mods."""
        root = self._model.invisibleRootItem()
        for row in range(root.rowCount()):
            mod_item = root.child(row, 0)
            if isinstance(mod_item, TreeItem) and mod_item.reference.is_mod():
                self._update_mod_status(mod_item)

    # ========================================
    # Statistics
    # ========================================

    def get_filtered_mod_count_by_category(self) -> dict[str, int]:
        """Get mod count per category with current filters applied.

        A mod is counted in each category where it would be displayed with the
        other active filters, so a count always matches the visible mods.
        """
        counts: dict[str, int] = {}
        criteria = self._proxy_model.get_filter_criteria()
        any_category = FilterEngine(replace(criteria, category=""))
        mods = set()

        root = self._model.invisibleRootItem()
        for row in range(root.rowCount()):
            mod_item = root.child(row, 0)
            mod = mod_item.data(ROLE_MOD) if mod_item else None
            if not mod:
                continue

            if not self._item_or_children_match(mod_item, any_category):
                continue

            mods.add(mod)
            for category in mod.categories:
                engine = FilterEngine(replace(criteria, category=category))
                if self._item_or_children_match(mod_item, engine):
                    counts[category] = counts.get(category, 0) + 1

        counts[CategoryEnum.ALL.value] = len(mods)

        return counts

    def _item_or_children_match(self, item: QStandardItem, engine: FilterEngine) -> bool:
        """Check if item or any of its children match filter criteria."""
        # Check item itself
        if engine.matches_item(item.index()):
            return True

        # Check children recursively
        for row in range(item.rowCount()):
            child = item.child(row, 0)
            if child and self._item_or_children_match(child, engine):
                return True

        return False

    # ========================================
    # Public API
    # ========================================

    def set_game(self, game_id: str | None) -> None:
        """Set current game for compatibility checks."""
        self._current_game = game_id
        self._update_all_mod_statuses()

    def apply_filters(
        self,
        text: str = "",
        game: str = "",
        category: str = "",
        languages: set[str] | None = None,
        authors: set[str] | None = None,
    ) -> None:
        """Apply all filters at once for better performance."""
        criteria = FilterCriteria(
            text=text,
            game=game,
            category=category,
            languages=languages or set(),
            authors=authors or set(),
        )
        self._proxy_model.set_filter_criteria(criteria)

    def set_show_violations_only(self, show: bool) -> None:
        self._proxy_model.set_show_violations_only(show)

    def set_show_selection_only(self, show: bool) -> None:
        self._proxy_model.set_show_selection_only(show)

    def refresh_state_filters(self) -> None:
        """Filter the rows again after a selection change and its validation."""
        self._proxy_model.refresh_state_filters()

    def current_reference(self) -> ComponentReference | None:
        """Reference of the current row, if it shows a mod or a component."""
        index = self.currentIndex()
        if not index.isValid():
            return None
        item = self._model.itemFromIndex(self._proxy_model.mapToSource(index))
        return item.reference if isinstance(item, TreeItem) else None

    def retranslate_ui(self) -> None:
        """Update UI text for language change."""
        self._set_header_labels()
        self._retranslate_items()
        self._update_all_mod_statuses()
        # The displayed names changed with the language
        self._proxy_model.sort_mods()

    def _set_header_labels(self) -> None:
        self._model.setHorizontalHeaderLabels(
            [
                tr("widget.component_selector.header.type"),
                tr("widget.component_selector.header.selection"),
                tr("widget.component_selector.header.status"),
            ]
        )

    def _retranslate_items(self) -> None:
        """Relabel the rows; an unchanged label is not written, which would repaint the row."""
        for item in self._indexes.tree_item_index.values():
            if not isinstance(item, TreeItem):
                continue

            self._refresh_catalogue_objects(item)
            label = item.label()
            if label != item.text():
                item.setText(label)

    def _refresh_catalogue_objects(self, item: TreeItem) -> None:
        """
        Replace the mod, component and prompt of an item with the reloaded ones.

        A language reload rebuilds every Mod object and their translated texts:
        keeping the previous objects would display SUB texts in the former language.
        """
        mod = item.data(ROLE_MOD)
        if mod is None:
            return

        mod = self._mod_manager.get_mod_by_id(mod.id)
        item.setData(mod, ROLE_MOD)

        component = item.data(ROLE_COMPONENT)
        if mod is None or component is None:
            return

        component = mod.get_component(component.key)
        item.setData(component, ROLE_COMPONENT)

        prompt = item.data(ROLE_PROMPT_KEY)
        if component is not None and prompt is not None:
            item.setData(component.get_prompt(prompt.key), ROLE_PROMPT_KEY)
