from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QAbstractItemView, QTableWidgetItem

from ui.widgets.HoverTableWidget import HoverTableWidget


class KeyedTableWidget(HoverTableWidget):
    """Hover table whose rows are found by the identifier stored in one column.

    The key item of each row is indexed, so its row is known without scanning the
    table, even after a sort. Rows must be removed with `clear_rows` only.
    """

    def __init__(self, key_column: int, parent=None):
        super().__init__(parent)
        self._key_column = key_column
        self._key_items: dict[str, QTableWidgetItem] = {}

    def clear_rows(self) -> None:
        """Remove every row and forget their keys."""
        self.setRowCount(0)
        self._key_items.clear()

    def set_key_item(self, row: int, key: str, item: QTableWidgetItem) -> None:
        """Place the item identifying the row in the key column."""
        item.setData(Qt.ItemDataRole.UserRole, key)
        self.setItem(row, self._key_column, item)
        self._key_items[key] = item

    def arrange_rows(self, keys: list[str]) -> None:
        """Move the rows into the order of their keys, which must name every row once.

        The items move with their rows; what the view keeps by row index
        (hidden rows, selection) is left to the caller to apply again.
        """
        rows = [self.row_of(key) for key in keys]
        taken = [
            [self.takeItem(row, column) for column in range(self.columnCount())] for row in rows
        ]
        for new_row, items in enumerate(taken):
            for column, item in enumerate(items):
                self.setItem(new_row, column, item)

    def row_of(self, key: str) -> int | None:
        """Current row of a key, or None when it is not shown."""
        item = self._key_items.get(key)
        return item.row() if item is not None else None

    def item_of(self, key: str, column: int) -> QTableWidgetItem | None:
        """Item of a column in the row of a key."""
        row = self.row_of(key)
        return self.item(row, column) if row is not None else None

    def key_at(self, row: int) -> str | None:
        """Key of a row, or None when the row has none."""
        item = self.item(row, self._key_column)
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def key_at_pos(self, position: QPoint) -> str | None:
        """Key of the row under a viewport position."""
        item = self.itemAt(position)
        return self.key_at(item.row()) if item is not None else None

    def scroll_to(
        self,
        key: str,
        hint: QAbstractItemView.ScrollHint = QAbstractItemView.ScrollHint.EnsureVisible,
    ) -> None:
        """Make the row of a key visible, placed as the hint tells."""
        item = self._key_items.get(key)
        if item is not None:
            self.scrollToItem(item, hint)
