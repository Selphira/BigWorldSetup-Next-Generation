from PySide6.QtCore import Qt
from PySide6.QtWidgets import QTableWidgetItem


class RankTableItem(QTableWidgetItem):
    """Table cell holding a processing rank, sorted numerically."""

    def __init__(self, rank: int):
        super().__init__(str(rank))
        self._rank = rank
        self.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, RankTableItem):
            return self._rank < other._rank
        return super().__lt__(other)
