from __future__ import annotations

from collections.abc import Callable
import logging

from PySide6.QtCore import (
    QElapsedTimer,
    QItemSelection,
    QItemSelectionModel,
    QMimeData,
    QPoint,
    QSignalBlocker,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QCursor, QDrag, QPainter, QPen
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidgetItem
import qtawesome

from core.ComponentReference import ComponentReference
from core.models.PauseEntry import PauseEntry
from core.TranslationManager import tr
from ui.ItemRoles import ROLE_COMPONENT
from ui.Stylesheet import COLOR_ACCENT, COLOR_TEXT_DISABLED
from ui.widgets.HoverTableWidget import HoverTableWidget
from ui.widgets.RowNumberDelegate import RowNumberDelegate

# Install order tables: drag handle column and auto-scroll while dragging rows.
# The speed goes geometrically from the slowest to the fastest one: half of the way
# with the depth of the cursor in the margin (full depth past the edge of the table),
# the other half with the time spent scrolling in the same direction.
ORDER_HANDLE_COLUMN_WIDTH = 22
ORDER_HANDLE_ICON = "fa6s.grip-vertical"
ORDER_AUTO_SCROLL_INTERVAL_MS = 30
ORDER_AUTO_SCROLL_MARGIN = 60
ORDER_AUTO_SCROLL_MIN_ROWS_PER_SECOND = 3
ORDER_AUTO_SCROLL_MAX_PIXELS_PER_SECOND = 2400
ORDER_AUTO_SCROLL_DEPTH_SHARE = 0.5
ORDER_AUTO_SCROLL_RAMP_MS = 4000


logger = logging.getLogger(__name__)


MIME_TYPE_COMPONENT = "application/x-bws-component"

# Rows are dragged by the handle column; a numbered table shows the row positions next
COL_HANDLE = 0
COL_ROW_NUMBER = 1

# Builds the data cells of a reference, the first one holding it in ROLE_COMPONENT
RowCells = Callable[[ComponentReference], list[QTableWidgetItem]]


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


class DraggableTableWidget(HoverTableWidget):
    """Table widget with enhanced drag-and-drop support.

    Rows are dragged by their handle, the first column: pressing anywhere else and
    moving the mouse selects consecutive rows, as Ctrl and Shift clicks still do.
    A numbered table shows the position of each row in the next column; the data
    columns follow, the first one holding the reference of the row.

    Rows are dropped from any table, the cells of each reference being built by
    ``row_cells``; rows dragged out of another table are removed from it. Drops
    scroll the table automatically near its edges, faster over time.

    Signals:
        orderChanged(list): References moved by a drop, or added, edited or removed
    """

    orderChanged = Signal(list)

    def __init__(
        self,
        row_cells: RowCells,
        parent=None,
        column_count: int = 2,
        accepts_pauses: bool = True,
        numbered: bool = False,
    ):
        """Initialize draggable table widget.

        Args:
            row_cells: Builds the data cells of a reference
            parent: Parent widget
            column_count: Number of data columns, the handle column excluded
            accepts_pauses: Accept the drop of pauses
            numbered: Show the position of each row after the handle
        """

        self._row_cells = row_cells
        self._column_count = column_count
        self._numbered = numbered
        self._reference_column = COL_ROW_NUMBER + 1 if numbered else COL_HANDLE + 1
        self._accepts_pauses = accepts_pauses
        self._drop_indicator_row = -1
        self._dragged_rows: list[int] = []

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

    def set_references(self, references: list[ComponentReference]) -> None:
        """Replace every row by the rows of these references.

        Sorting and painting are suspended once for the whole table, not for each row.
        """
        sorting = self.isSortingEnabled()
        self.setSortingEnabled(False)
        self.setUpdatesEnabled(False)
        try:
            self.setRowCount(0)
            self.setRowCount(len(references))
            for row, reference in enumerate(references):
                self._set_row_cells(row, self._row_cells(reference))
        finally:
            self.setUpdatesEnabled(True)
            self.setSortingEnabled(sorting)

    def insert_reference(self, row: int, reference: ComponentReference) -> None:
        """Insert the row of a reference."""
        self.insert_component_row(row, self._row_cells(reference))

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
            self._set_row_cells(row, cells)
        finally:
            self.setSortingEnabled(sorting)

    def _set_row_cells(self, row: int, cells: list[QTableWidgetItem]) -> None:
        """Fill an empty row with a drag handle then the data cells."""
        self.setItem(row, COL_HANDLE, self._create_handle_item())
        if self._numbered:
            # Empty: the delegate paints the number, the item takes the row colors
            self.setItem(row, COL_ROW_NUMBER, QTableWidgetItem())
        for offset, cell in enumerate(cells):
            self.setItem(row, self._reference_column + offset, cell)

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

    def _create_mime_data(self) -> QMimeData:
        """References of the dragged rows, one per line."""
        components = [
            str(reference)
            for row in self._dragged_rows
            if (reference := self.reference_at(row)) is not None
        ]

        data = "\n".join(components)
        mime = QMimeData()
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
        """Insert the dropped references, then remove the rows they were dragged from."""
        self._stop_auto_scroll()

        references = self._decoded_references(event)
        if references is None:
            event.ignore()
            return

        source = event.source()
        drop_row = (
            self._drop_indicator_row if self._drop_indicator_row >= 0 else self.rowCount()
        )

        with QSignalBlocker(self):
            if source is self:
                # Rows above the drop position move up with their removal
                drop_row -= sum(1 for row in self._dragged_rows if row < drop_row)
                self._remove_dragged_rows()
            self._insert_references(drop_row, references)
            if isinstance(source, DraggableTableWidget) and source is not self:
                source._remove_dragged_rows()
                source.orderChanged.emit(references)
            self.select_rows(list(range(drop_row, drop_row + len(references))))

        self._on_rows_dropped(references)
        self._drop_indicator_row = -1
        self.orderChanged.emit(references)
        event.acceptProposedAction()

    def _decoded_references(self, event) -> list[ComponentReference] | None:
        """References carried by an accepted drag, or None."""
        mime_data = event.mimeData()
        if not self._should_accept_drag(event) or not mime_data.hasFormat(MIME_TYPE_COMPONENT):
            return None
        lines = mime_data.data(MIME_TYPE_COMPONENT).data().decode().split("\n")
        return [ComponentReference.from_string(line) for line in lines]

    def _insert_references(self, row: int, references: list[ComponentReference]) -> None:
        for offset, reference in enumerate(references):
            self.insert_reference(row + offset, reference)

    def _remove_dragged_rows(self) -> None:
        for row in sorted(self._dragged_rows, reverse=True):
            self.removeRow(row)
        self._dragged_rows = []

    def _on_rows_dropped(self, references: list[ComponentReference]) -> None:
        """Hook called once dropped references are in place, before orderChanged."""

    def paintEvent(self, event):
        """Custom paint to draw drop indicator."""
        super().paintEvent(event)

        if self._drop_indicator_row >= 0:
            self._draw_drop_indicator()

    def _should_accept_drag(self, event) -> bool:
        """Accept any drag, except pauses over a table that takes none."""
        if self._accepts_pauses:
            return True
        mime_data = event.mimeData()
        if not mime_data.hasFormat(MIME_TYPE_COMPONENT):
            return True
        data = mime_data.data(MIME_TYPE_COMPONENT).data().decode()
        return not any(PauseEntry.is_pause(line) for line in data.split("\n"))

    def _update_drop_indicator(self, pos: QPoint) -> None:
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
