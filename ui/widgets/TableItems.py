"""Table cells shared by the task pages: sortable values and coloured statuses."""

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTableWidgetItem

from core.File import format_size

# Size column text when the size of an archive is unknown
UNKNOWN_SIZE_TEXT = "—"


SortValue = int | float | datetime

RANK_ALIGNMENT = Qt.AlignmentFlag.AlignCenter
SIZE_ALIGNMENT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


class SortableTableItem(QTableWidgetItem):
    """Table cell displaying formatted text but sorted on the value it shows.

    A rank, a date or a size formatted for the interface language does not sort
    correctly as text ("10" before "9", "900 MB" after "1.2 GB").
    """

    def __init__(
        self, text: str, sort_value: SortValue, alignment: Qt.AlignmentFlag | None = None
    ):
        super().__init__(text)
        self._sort_value: SortValue = sort_value
        if alignment is not None:
            self.setTextAlignment(alignment)

    @classmethod
    def rank(cls, rank: int) -> "SortableTableItem":
        """Centered processing rank, sorted numerically."""
        return cls(str(rank), rank, RANK_ALIGNMENT)

    @classmethod
    def size(cls, size: int | None = None) -> "SortableTableItem":
        """Right-aligned file size; an unknown one sorts before every known size."""
        item = cls("", 0, SIZE_ALIGNMENT)
        item.set_size(size)
        return item

    def set_size(self, size: int | None) -> None:
        """Show a size in bytes, a dash when it is None or 0 (unknown)."""
        self._sort_value = size or 0
        self.setText(format_size(size) if size else UNKNOWN_SIZE_TEXT)

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, SortableTableItem):
            return self._sort_value < other._sort_value
        return super().__lt__(other)


def apply_status(item: QTableWidgetItem, text: str, color: str, tooltip: str = "") -> None:
    """Show a status in a cell: translated text, its colour and an explanation."""
    item.setText(text)
    item.setForeground(QColor(color))
    item.setToolTip(tooltip)
