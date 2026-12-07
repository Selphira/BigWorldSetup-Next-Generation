from PySide6.QtCore import QModelIndex, QRect
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
)

from ui.Stylesheet import COLOR_BACKGROUND_SECONDARY


class RowHoverDelegate(QStyledItemDelegate):
    """Paint the cells of the row under the cursor of a HoverTableWidget on the hover color.

    A column delegate of such a table derives from this one to keep the hover.
    """

    def initStyleOption(self, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        super().initStyleOption(option, index)
        view = option.widget
        if isinstance(view, HoverTableWidget) and index.row() == view.hover_row:
            option.backgroundBrush = QBrush(QColor(COLOR_BACKGROUND_SECONDARY))


class HoverTableWidget(QTableWidget):
    """Custom table widget with row hover highlighting.

    The hover is painted, never written in the cells: a data change would make
    the columns sized to their contents measure every row again.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._hover_row = -1
        self._setup_table()

    @property
    def hover_row(self) -> int:
        """Row under the cursor, -1 for none."""
        return self._hover_row

    def _setup_table(self) -> None:
        """Configure table settings."""
        self.setAlternatingRowColors(True)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.verticalHeader().setVisible(False)
        self.setMouseTracking(True)
        self.setSortingEnabled(True)
        self.setItemDelegate(RowHoverDelegate(self))

    def mouseMoveEvent(self, event) -> None:
        """Highlight the row under the cursor."""
        self._set_hover_row(self.rowAt(int(event.position().y())))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        """Clear hover when mouse leaves table."""
        self._set_hover_row(-1)
        super().leaveEvent(event)

    def _set_hover_row(self, row: int) -> None:
        """Move the hover highlight to row (-1 for none), repainting the previous row."""
        if row == self._hover_row:
            return

        previous = self._hover_row
        self._hover_row = row
        for changed in (previous, row):
            if changed >= 0:
                self._repaint_row(changed)

    def _repaint_row(self, row: int) -> None:
        cell = self.visualRect(self.model().index(row, 0))
        self.viewport().update(QRect(0, cell.y(), self.viewport().width(), cell.height()))
