from PySide6.QtGui import QColor
from PySide6.QtWidgets import QAbstractItemView, QTableWidget, QTableWidgetItem

from ui.ItemRoles import ROLE_BACKGROUND
from ui.Stylesheet import COLOR_BACKGROUND_SECONDARY


class HoverTableWidget(QTableWidget):
    """Custom table widget with row hover highlighting."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._hover_row = -1
        self._setup_table()

    def _setup_table(self) -> None:
        """Configure table settings."""
        self.setAlternatingRowColors(True)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.verticalHeader().setVisible(False)
        self.setMouseTracking(True)
        self.setSortingEnabled(True)

    def mouseMoveEvent(self, event) -> None:
        """Highlight the row under the cursor."""
        self._set_hover_row(self.rowAt(int(event.position().y())))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        """Clear hover when mouse leaves table."""
        self._set_hover_row(-1)
        super().leaveEvent(event)

    def _set_hover_row(self, row: int) -> None:
        """Move the hover highlight to row (-1 for none), restoring the previous row."""
        if row == self._hover_row:
            return

        if self._hover_row >= 0:
            for item in self._row_items(self._hover_row):
                original_background = item.data(ROLE_BACKGROUND)
                if original_background:
                    item.setBackground(original_background)
                    item.setData(ROLE_BACKGROUND, None)

        self._hover_row = row
        if row >= 0:
            for item in self._row_items(row):
                if not item.data(ROLE_BACKGROUND):
                    item.setData(ROLE_BACKGROUND, item.background())
                item.setBackground(QColor(COLOR_BACKGROUND_SECONDARY))

    def _row_items(self, row: int) -> list[QTableWidgetItem]:
        """Existing items of row."""
        items = (self.item(row, column) for column in range(self.columnCount()))
        return [item for item in items if item]
