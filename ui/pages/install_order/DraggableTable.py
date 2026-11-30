from __future__ import annotations

import logging
from typing import Protocol, cast, runtime_checkable

from PySide6.QtCore import (
    QElapsedTimer,
    QItemSelection,
    QItemSelectionModel,
    QMimeData,
    QPoint,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QAction, QColor, QCursor, QDrag, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHeaderView,
    QMenu,
    QTableWidget,
    QTableWidgetItem,
)
import qtawesome

from constants import (
    BUTTON_ICON_MOVE_AFTER,
    BUTTON_ICON_MOVE_BEFORE,
    BUTTON_ICON_MOVE_BOTTOM,
    BUTTON_ICON_MOVE_DOWN,
    BUTTON_ICON_MOVE_TOP,
    BUTTON_ICON_MOVE_UP,
    COLOR_ACCENT,
    COLOR_TEXT_DISABLED,
    ORDER_AUTO_SCROLL_DEPTH_SHARE,
    ORDER_AUTO_SCROLL_INTERVAL_MS,
    ORDER_AUTO_SCROLL_MARGIN,
    ORDER_AUTO_SCROLL_MAX_PIXELS_PER_SECOND,
    ORDER_AUTO_SCROLL_MIN_ROWS_PER_SECOND,
    ORDER_AUTO_SCROLL_RAMP_MS,
    ORDER_HANDLE_COLUMN_WIDTH,
    ORDER_HANDLE_ICON,
    ROLE_COMPONENT,
)
from core.ComponentReference import ComponentReference, IndexManager
from core.models.PauseEntry import PAUSE_PREFIX, PauseEntry
from core.OrderSelection import OrderSelection, SelectionMove
from core.Rules import Rule, RuleViolation
from core.TranslationManager import tr
from ui.ButtonIcons import button_icon
from ui.pages.install_order.PauseDescriptionDialog import PauseDescriptionDialog
from ui.widgets.HoverTableWidget import HoverTableWidget
from ui.widgets.RowNumberDelegate import RowNumberDelegate

logger = logging.getLogger(__name__)


MIME_TYPE_COMPONENT = "application/x-bws-component"

# Rows are dragged by the handle column; a numbered table shows the row positions next
COL_HANDLE = 0
COL_ROW_NUMBER = 1

# Icon and translation key of each move, in menu and button order
MOVE_ACTIONS: tuple[tuple[SelectionMove, str, str], ...] = (
    (SelectionMove.TOP, BUTTON_ICON_MOVE_TOP, "page.order.move.top"),
    (SelectionMove.UP, BUTTON_ICON_MOVE_UP, "page.order.move.up"),
    (SelectionMove.DOWN, BUTTON_ICON_MOVE_DOWN, "page.order.move.down"),
    (SelectionMove.BOTTOM, BUTTON_ICON_MOVE_BOTTOM, "page.order.move.bottom"),
    (SelectionMove.BEFORE, BUTTON_ICON_MOVE_BEFORE, "page.order.move.before"),
    (SelectionMove.AFTER, BUTTON_ICON_MOVE_AFTER, "page.order.move.after"),
)


def auto_scroll_speed(depth: float, elapsed_ms: int, row_height: int) -> float:
    """Pixels per second to scroll while dragging near an edge of a table.

    Args:
        depth: How deep the cursor is in the scroll margin, from 0 (its inner edge)
            to 1 (the edge of the table or beyond)
        elapsed_ms: Time spent scrolling in the same direction
        row_height: Height of a row, the slowest speed being counted in rows

    Returns:
        Speed from a few rows per second, at the inner edge and at once, to the
        fastest speed, past the edge of the table after the ramp
    """
    slowest = ORDER_AUTO_SCROLL_MIN_ROWS_PER_SECOND * max(row_height, 1)
    fastest = max(ORDER_AUTO_SCROLL_MAX_PIXELS_PER_SECOND, slowest)

    depth = min(max(depth, 0.0), 1.0)
    ramp = min(max(elapsed_ms, 0) / ORDER_AUTO_SCROLL_RAMP_MS, 1.0)
    progress = (
        ORDER_AUTO_SCROLL_DEPTH_SHARE * depth * depth
        + (1 - ORDER_AUTO_SCROLL_DEPTH_SHARE) * ramp
    )

    # Geometric: equal steps of progress multiply the speed by the same factor,
    # which keeps the low speeds long enough to drop a row precisely
    return slowest * (fastest / slowest) ** progress


@runtime_checkable
class OrderPageProtocol(Protocol):
    """Protocol defining required methods for the parent page.

    This avoids circular import with InstallOrderPage.
    """

    def insert_row_to_ordered_table(
        self, table: QTableWidget, row: int, reference: ComponentReference
    ) -> None:
        """Insert a component row to ordered table."""
        ...

    def insert_row_to_unordered_table(
        self, table: QTableWidget, row: int, reference: ComponentReference
    ) -> None:
        """Insert a component row to unordered table."""
        ...

    def insert_pause_to_ordered_table(
        self, table: QTableWidget, row: int, pause_string: str, focus: bool
    ) -> None:
        """Insert a pause row to ordered table."""
        ...


class DraggableTableWidget(HoverTableWidget):
    """Table widget with enhanced drag-and-drop support.

    Rows are dragged by their handle, the first column: pressing anywhere else and
    moving the mouse selects consecutive rows, as Ctrl and Shift clicks still do.
    A numbered table shows the position of each row in the next column; the data
    columns follow, the first one holding the reference of the row.

    Features:
    - Multi-row selection with the mouse or Ctrl/Shift
    - Visual drop indicator
    - Auto-scroll during drag, faster near the edges and over time
    - Bidirectional drag between tables
    - Row hover highlighting

    Signals:
        orderChanged(list): References moved by a drop
        violationIgnored(): The ignored violations of a reference changed
        moveRequested(SelectionMove): A move of the selected rows was chosen from the menu
    """

    # Signals
    orderChanged = Signal(list)
    violationIgnored = Signal()
    moveRequested = Signal(object)

    def __init__(
        self,
        parent=None,
        column_count: int = 2,
        accept_from_other: bool = False,
        table_role: str | None = None,
        numbered: bool = False,
    ):
        """Initialize draggable table widget.

        Args:
            parent: Parent widget
            column_count: Number of data columns, the handle column excluded
            accept_from_other: Accept drops from other tables
            table_role: "ordered" or "unordered"
            numbered: Show the position of each row after the handle
        """

        self._column_count = column_count
        self._numbered = numbered
        self._reference_column = COL_ROW_NUMBER + 1 if numbered else COL_HANDLE + 1
        self._accept_from_other = accept_from_other
        self._table_role = table_role
        self._drop_indicator_row = -1
        self._dragged_rows: list[int] = []
        self._ignored_violations: dict[ComponentReference, set[int]] = {}
        # Rules violated when each ignore was set: a rule violated since clears the ignore
        self._ignore_baselines: dict[ComponentReference, set[int]] = {}

        self._auto_scroll_direction = 0
        self._auto_scroll_depth = 0.0
        self._auto_scroll_clock = QElapsedTimer()
        # Fraction of pixel left by the previous ticks: slow speeds are below one per tick
        self._auto_scroll_remainder = 0.0
        # Shared by every row: hundreds of rows are rebuilt at each order load
        self._handle_icon = qtawesome.icon(ORDER_HANDLE_ICON, color=COLOR_TEXT_DISABLED)

        super().__init__(parent)

        self._setup_drag_drop()
        self._setup_auto_scroll()

    def _setup_table(self) -> None:
        """Configure table settings."""
        super()._setup_table()

        # Rows keep the order they are inserted in; a table may enable sorting itself
        self.setSortingEnabled(False)
        # The auto-scroll speed is counted in pixels, not in rows
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setColumnCount(self._reference_column + self._column_count)
        self.setShowGrid(False)

        header = self.horizontalHeader()
        header.setSectionResizeMode(COL_HANDLE, QHeaderView.ResizeMode.Fixed)
        header.resizeSection(COL_HANDLE, ORDER_HANDLE_COLUMN_WIDTH)
        if self._numbered:
            self.setItemDelegateForColumn(COL_ROW_NUMBER, RowNumberDelegate(self))
            header.setSectionResizeMode(COL_ROW_NUMBER, QHeaderView.ResizeMode.ResizeToContents)

    def _setup_drag_drop(self) -> None:
        """Configure drag and drop settings."""
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)

    def _setup_auto_scroll(self) -> None:
        """Configure auto-scroll timer."""
        self._auto_scroll_timer = QTimer(self)
        self._auto_scroll_timer.setInterval(ORDER_AUTO_SCROLL_INTERVAL_MS)
        self._auto_scroll_timer.timeout.connect(self._perform_auto_scroll)

    # ========================================
    # Rows
    # ========================================

    @property
    def reference_column(self) -> int:
        """First data column, whose cells hold the reference of their row."""
        return self._reference_column

    def set_column_labels(self, labels: list[str]) -> None:
        """Set the headers of the data columns, after the handle and the row numbers."""
        number_label = [tr("page.order.col_order")] if self._numbered else []
        self.setHorizontalHeaderLabels(["", *number_label, *labels])

    def insert_component_row(self, row: int, cells: list[QTableWidgetItem]) -> None:
        """Insert a row made of a drag handle then the data cells.

        Args:
            row: Position of the new row
            cells: Data cells, the first one holding the reference in ROLE_COMPONENT
        """
        # A sorted table would move the row before all its cells are set
        sorting = self.isSortingEnabled()
        self.setSortingEnabled(False)
        try:
            self.insertRow(row)
            self.setItem(row, COL_HANDLE, self._create_handle_item())
            if self._numbered:
                # Empty: the delegate paints the number, the item takes the row colors
                self.setItem(row, COL_ROW_NUMBER, QTableWidgetItem())
            for offset, cell in enumerate(cells):
                self.setItem(row, self._reference_column + offset, cell)
        finally:
            self.setSortingEnabled(sorting)

    def reference_at(self, row: int) -> ComponentReference | None:
        """Reference of a row, or None if the row has none."""
        item = self.item(row, self._reference_column)
        return item.data(ROLE_COMPONENT) if item else None

    def references(self) -> list[ComponentReference]:
        """References of all rows, in table order."""
        return [
            reference
            for row in range(self.rowCount())
            if (reference := self.reference_at(row)) is not None
        ]

    def selected_rows(self) -> list[int]:
        """Selected rows, sorted."""
        return sorted({index.row() for index in self.selectionModel().selectedIndexes()})

    def select_rows(self, rows: list[int]) -> None:
        """Select rows, grouping consecutive ones into ranges; the first one becomes current."""
        self.clearSelection()
        if not rows:
            return

        flags = (
            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
        )
        selection = QItemSelection()
        ordered = sorted(set(rows))
        start = previous = ordered[0]
        for row in [*ordered[1:], None]:
            if row is not None and row == previous + 1:
                previous = row
                continue
            selection.select(
                self.model().index(start, 0),
                self.model().index(previous, self.columnCount() - 1),
            )
            if row is not None:
                start = previous = row
        self.selectionModel().select(selection, flags)
        self.selectionModel().setCurrentIndex(
            self.model().index(ordered[0], self._reference_column),
            QItemSelectionModel.SelectionFlag.NoUpdate,
        )

    def _create_handle_item(self) -> QTableWidgetItem:
        item = QTableWidgetItem()
        item.setIcon(self._handle_icon)
        item.setToolTip(tr("page.order.drag_handle_tooltip"))
        return item

    # ========================================
    # Mouse: handle drag, selection elsewhere
    # ========================================

    def mousePressEvent(self, event):
        """Drag from the handle column; elsewhere, a press then a move selects rows."""
        index = self.indexAt(event.position().toPoint())
        self.setDragEnabled(index.isValid() and index.column() == COL_HANDLE)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        """Show a grab cursor over the handles."""
        if event.buttons() == Qt.MouseButton.NoButton:
            index = self.indexAt(event.position().toPoint())
            if index.isValid() and index.column() == COL_HANDLE:
                self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                self.viewport().unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._stop_auto_scroll()
        super().mouseReleaseEvent(event)

    # ========================================
    # Drag and drop
    # ========================================

    def startDrag(self, supported_actions):
        """Start drag operation."""
        self._dragged_rows = self.selected_rows()
        if not self._dragged_rows:
            return

        drag = QDrag(self)
        drag.setMimeData(self._create_mime_data())
        drag.exec(Qt.DropAction.MoveAction)

        # A drop outside any table leaves the auto-scroll of the table it left running
        for table in self.window().findChildren(DraggableTableWidget):
            table.end_drag_feedback()

    def end_drag_feedback(self) -> None:
        """Stop the auto-scroll and hide the drop indicator of a finished drag."""
        self._stop_auto_scroll()
        if self._drop_indicator_row >= 0:
            self._drop_indicator_row = -1
            self.viewport().update()

    def _create_mime_data(self):
        """Create MIME data for drag operation."""
        mime = QMimeData()

        components = [
            str(reference)
            for row in self._dragged_rows
            if (reference := self.reference_at(row)) is not None
        ]

        data = "\n".join(components)
        mime.setText(data)
        mime.setData(MIME_TYPE_COMPONENT, data.encode())

        return mime

    def dragEnterEvent(self, event):
        """Handle drag enter event."""
        if self._should_accept_drag(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        """Handle drag move event with visual feedback."""
        if not self._should_accept_drag(event):
            event.ignore()
            self.end_drag_feedback()
            return

        event.acceptProposedAction()
        pos = event.position().toPoint()
        self._update_drop_indicator(pos)
        self._update_auto_scroll(pos)
        self.viewport().update()

    def dragLeaveEvent(self, event):
        """Keep scrolling when the cursor leaves through the top or the bottom edge."""
        pos = self.viewport().mapFromGlobal(QCursor.pos())
        if self._auto_scroll_direction and 0 <= pos.x() < self.viewport().width():
            return
        self.end_drag_feedback()

    def dropEvent(self, event):
        """Handle drop event with multi-item support."""
        self._stop_auto_scroll()

        if not self._should_accept_drag(event):
            event.ignore()
            return

        source = cast(DraggableTableWidget, event.source())
        drop_row = self._drop_indicator_row
        moved_refs = []

        if drop_row < 0:
            drop_row = self.rowCount()

        # Parse MIME data
        mime_data = event.mimeData()
        if not mime_data.hasFormat(MIME_TYPE_COMPONENT):
            event.ignore()
            return

        # Decode component data: mod_id|comp_key format
        components_data = mime_data.data(MIME_TYPE_COMPONENT).data().decode().split("\n")

        # Get the page to rebuild rows properly
        page = self._get_parent_page()
        if not page:
            event.ignore()
            return

        # Block signals during operation
        self.blockSignals(True)

        try:
            # Insert rows at drop position
            insert_rows = []

            for i, ref in enumerate(components_data):
                reference = ComponentReference.from_string(ref)
                moved_refs.append(reference)

                insert_row = drop_row + i
                insert_rows.append(insert_row)

                if self._table_role == "ordered":
                    page.insert_row_to_ordered_table(self, insert_row, reference)
                else:
                    page.insert_row_to_unordered_table(self, insert_row, reference)

            # Remove from source if dropping from another table
            if source and source is not self:
                if hasattr(source, "_dragged_rows"):
                    # Remove in reverse order to maintain indices
                    for row in sorted(source._dragged_rows, reverse=True):
                        source.removeRow(row)
                    source._dragged_rows = []
                    source.orderChanged.emit(moved_refs)
            elif source is self:
                # Same table - remove original rows (adjust for inserted rows)
                adjusted_rows = []
                for row in self._dragged_rows:
                    if row < drop_row:
                        adjusted_rows.append(row)
                    else:
                        adjusted_rows.append(row + len(components_data))

                for row in sorted(adjusted_rows, reverse=True):
                    self.removeRow(row)

                # Rows above the drop position moved up with the removal
                removed_above = sum(1 for row in self._dragged_rows if row < drop_row)
                insert_rows = [row - removed_above for row in insert_rows]

            self.select_rows(insert_rows)

        finally:
            self.blockSignals(False)

        for ref in moved_refs:
            self.clear_ignore_for(ref)

        self._drop_indicator_row = -1
        self._dragged_rows = []
        self.orderChanged.emit(moved_refs)
        event.acceptProposedAction()

    def _get_parent_page(self) -> OrderPageProtocol | None:
        """Get parent page implementing OrderPageProtocol."""
        parent = self.parent()
        while parent:
            if isinstance(parent, OrderPageProtocol):
                return parent
            parent = parent.parent()
        return None

    def paintEvent(self, event):
        """Custom paint to draw drop indicator."""
        super().paintEvent(event)

        if self._drop_indicator_row >= 0:
            self._draw_drop_indicator()

    def _should_accept_drag(self, event) -> bool:
        """Check if drag should be accepted.

        Args:
            event: Drag event

        Returns:
            True if drag should be accepted, False otherwise
        """
        if self._table_role == "unordered":
            mime_data = event.mimeData()
            if mime_data.hasFormat(MIME_TYPE_COMPONENT):
                data = mime_data.data(MIME_TYPE_COMPONENT).data().decode()
                if any(PauseEntry.is_pause(line) for line in data.split("\n")):
                    return False
        return event.source() == self or self._accept_from_other

    def _update_drop_indicator(self, pos: QPoint) -> None:
        """Update drop indicator position.

        Args:
            pos: Mouse position
        """
        row = self.rowAt(pos.y())

        if row >= 0:
            rect = self.visualRect(self.model().index(row, 0))
            if pos.y() < rect.center().y():
                self._drop_indicator_row = row
            else:
                self._drop_indicator_row = row + 1
        else:
            self._drop_indicator_row = self.rowCount()

    def _draw_drop_indicator(self) -> None:
        """Draw the drop indicator line."""
        painter = QPainter(self.viewport())
        pen = QPen(QColor(COLOR_ACCENT), 2)
        painter.setPen(pen)

        # Calculate y position
        if self._drop_indicator_row < self.rowCount():
            rect = self.visualRect(self.model().index(self._drop_indicator_row, 0))
            y = rect.top()
        elif self.rowCount() > 0:
            last_rect = self.visualRect(self.model().index(self.rowCount() - 1, 0))
            y = last_rect.bottom()
        else:
            y = 0

        painter.drawLine(0, y, self.viewport().width(), y)
        painter.end()

    # ========================================
    # Auto-scroll
    # ========================================

    def _update_auto_scroll(self, pos: QPoint) -> None:
        """Start, adjust or stop the auto-scroll from the cursor position in the viewport."""
        direction, depth = self._auto_scroll_zone(pos.y())
        if not direction:
            self._stop_auto_scroll()
            return

        if direction != self._auto_scroll_direction:
            self._auto_scroll_clock.start()
            self._auto_scroll_remainder = 0.0
        self._auto_scroll_direction = direction
        self._auto_scroll_depth = depth
        if not self._auto_scroll_timer.isActive():
            self._auto_scroll_timer.start()

    def _auto_scroll_zone(self, y: int) -> tuple[int, float]:
        """Scroll direction (-1, 0, 1) and depth in the margin of a viewport position."""
        height = self.viewport().height()
        # Small tables keep a usable middle area between both margins
        margin = max(1, min(ORDER_AUTO_SCROLL_MARGIN, height // 4))

        if y < margin:
            return -1, min((margin - y) / margin, 1.0)
        if y > height - margin:
            return 1, min((y - (height - margin)) / margin, 1.0)
        return 0, 0.0

    def _perform_auto_scroll(self) -> None:
        """Scroll one step, following the cursor even once it left the table."""
        pos = self.viewport().mapFromGlobal(QCursor.pos())
        if not 0 <= pos.x() < self.viewport().width():
            self.end_drag_feedback()
            return

        self._update_auto_scroll(pos)
        if not self._auto_scroll_direction:
            return

        speed = auto_scroll_speed(
            self._auto_scroll_depth,
            self._auto_scroll_clock.elapsed(),
            self.verticalHeader().defaultSectionSize(),
        )
        distance = speed * ORDER_AUTO_SCROLL_INTERVAL_MS / 1000 + self._auto_scroll_remainder
        step = int(distance)
        self._auto_scroll_remainder = distance - step
        scrollbar = self.verticalScrollBar()
        scrollbar.setValue(scrollbar.value() + self._auto_scroll_direction * step)

        # The rows move under a still cursor: the drop position follows them
        inside = QPoint(pos.x(), min(max(pos.y(), 0), self.viewport().height() - 1))
        self._update_drop_indicator(inside)
        self.viewport().update()

    def _stop_auto_scroll(self) -> None:
        self._auto_scroll_timer.stop()
        self._auto_scroll_direction = 0
        self._auto_scroll_depth = 0.0

    # ========================================
    # Context menu
    # ========================================

    def contextMenuEvent(self, event):
        item = self.itemAt(event.pos())
        if not item:
            return

        row = item.row()
        reference = self.reference_at(row)
        if reference is None:
            return

        menu = QMenu(self)

        if reference.mod_id == PAUSE_PREFIX:
            edit_action = QAction(tr("page.order.edit_pause"), self)
            edit_action.triggered.connect(lambda: self._edit_pause_at_row(row))
            menu.addAction(edit_action)
            menu.addSeparator()
            delete_action = QAction(tr("page.order.remove_pause"), self)
            delete_action.triggered.connect(lambda: self._remove_pause_at_row(row))
            menu.addAction(delete_action)
        elif self._table_role == "ordered":
            insert_pause_action = QAction(tr("page.order.insert_pause_after"), self)
            insert_pause_action.triggered.connect(lambda: self._insert_pause_after_row(row))
            menu.addAction(insert_pause_action)
            self._add_violation_actions(menu, reference)

        if self._table_role == "ordered":
            menu.addSeparator()
            self._add_move_actions(menu)

        if not menu.isEmpty():
            menu.exec(event.globalPos())

    def _add_violation_actions(self, menu: QMenu, reference: ComponentReference) -> None:
        if not IndexManager.get_indexes().get_order_violations(reference):
            return

        menu.addSeparator()
        if self.is_ignored(reference):
            action = QAction(tr("page.order.restore_violations"), self)
            action.triggered.connect(lambda: self._restore_violations(reference))
        else:
            action = QAction(tr("page.order.ignore_violations"), self)
            action.triggered.connect(lambda: self.ignore_violations_for(reference))
        menu.addAction(action)

    def _add_move_actions(self, menu: QMenu) -> None:
        """Add the moves of the selection, disabled when they would change nothing."""
        selection = OrderSelection.of(list(range(self.rowCount())), self.selected_rows())
        for move, icon, key in MOVE_ACTIONS:
            action = QAction(button_icon(icon), tr(key), self)
            action.setEnabled(selection.can_apply(move))
            action.triggered.connect(lambda _checked=False, m=move: self.moveRequested.emit(m))
            menu.addAction(action)

    def _restore_violations(self, reference: ComponentReference) -> None:
        self.clear_ignore_for(reference)
        self.violationIgnored.emit()

    # ========================================
    # Pauses
    # ========================================

    def _insert_pause_after_row(self, row: int):
        page = self._get_parent_page()
        if not page:
            return

        dialog = PauseDescriptionDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        description = dialog.get_description()
        pause = PauseEntry(description=description)

        insert_row = row + 1
        self.blockSignals(True)
        try:
            page.insert_pause_to_ordered_table(self, insert_row, str(pause), True)
        finally:
            self.blockSignals(False)

        self.orderChanged.emit([ComponentReference.from_string(str(pause))])

    def _edit_pause_at_row(self, row: int):
        page = self._get_parent_page()
        if not page:
            return

        reference = self.reference_at(row)
        if reference is None:
            return

        _, current_description = PauseEntry.parse(reference.comp_key)

        dialog = PauseDescriptionDialog(self, current_description, "edit")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        new_description = dialog.get_description()
        pause = PauseEntry(description=new_description)

        self.blockSignals(True)
        try:
            self.removeRow(row)
            page.insert_pause_to_ordered_table(self, row, str(pause), False)
        finally:
            self.blockSignals(False)

        self.orderChanged.emit([reference, ComponentReference.from_string(str(pause))])

    def _remove_pause_at_row(self, row: int):
        reference = self.reference_at(row)
        if reference is None:
            return

        self.blockSignals(True)
        try:
            self.removeRow(row)
        finally:
            self.blockSignals(False)

        self.orderChanged.emit([reference])

    # ── Ignore API ──────────────────────────────────────────────────────────

    def ignore_violations_for(self, reference: ComponentReference) -> None:
        """Ignore all current violations for this reference."""
        rule_ids = self._violated_rule_ids(reference)
        if rule_ids:
            self._ignored_violations[reference] = set(rule_ids)
            self._ignore_baselines[reference] = rule_ids
            self.violationIgnored.emit()

    def set_rule_ignored(
        self, reference: ComponentReference, rule: Rule, ignored: bool
    ) -> None:
        """Ignore or restore the violations of one rule for this reference."""
        rule_ids = self._ignored_violations.setdefault(reference, set())
        if ignored:
            rule_ids.add(id(rule))
        else:
            rule_ids.discard(id(rule))

        if rule_ids:
            self._ignore_baselines[reference] = self._violated_rule_ids(reference)
        else:
            self.clear_ignore_for(reference)
        self.violationIgnored.emit()

    def clear_ignore_for(self, reference: ComponentReference) -> None:
        self._ignored_violations.pop(reference, None)
        self._ignore_baselines.pop(reference, None)

    def is_ignored(self, reference: ComponentReference) -> bool:
        return reference in self._ignored_violations

    @property
    def ignored_violations(self) -> dict[ComponentReference, set[int]]:
        """Rule ids ignored per reference, keyed by ``id(violation.rule)``."""
        return self._ignored_violations

    def has_new_violations(
        self, reference: ComponentReference, violations: list[RuleViolation]
    ) -> bool:
        """Return True if some violations of the reference are not ignored."""
        ignored_rule_ids = self._ignored_violations.get(reference, set())
        return bool({id(v.rule) for v in violations} - ignored_rule_ids)

    def refresh_ignores(self) -> None:
        """Clear the ignores of references violating a rule unknown when they were set."""
        to_clear = [
            ref
            for ref in self._ignored_violations
            if self._violated_rule_ids(ref) - self._ignore_baselines.get(ref, set())
        ]
        for ref in to_clear:
            self.clear_ignore_for(ref)
        if to_clear:
            self.violationIgnored.emit()

    @staticmethod
    def _violated_rule_ids(reference: ComponentReference) -> set[int]:
        violations = IndexManager.get_indexes().get_order_violations(reference)
        return {id(violation.rule) for violation in violations}
