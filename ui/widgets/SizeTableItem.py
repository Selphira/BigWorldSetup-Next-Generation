from PySide6.QtCore import Qt
from PySide6.QtWidgets import QTableWidgetItem

from core.File import format_size


class SizeTableItem(QTableWidgetItem):
    """Table cell holding a file size, sorted by its number of bytes.

    An unknown size is shown as a dash and sorts before every known size.
    """

    def __init__(self, size: int | None = None):
        super().__init__()
        self._size = 0
        self.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.set_size(size)

    def set_size(self, size: int | None) -> None:
        """Show a new size.

        Args:
            size: Size in bytes; None or 0 when unknown
        """
        self._size = size or 0
        self.setText(format_size(self._size) if self._size else "—")

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, SizeTableItem):
            return self._size < other._size
        return super().__lt__(other)
