from PySide6.QtCore import QModelIndex, QPersistentModelIndex, Qt
from PySide6.QtWidgets import QStyleOptionViewItem

from ui.widgets.HoverTableWidget import RowHoverDelegate


class RowNumberDelegate(RowHoverDelegate):
    """Column cell showing the position of its row, counted from one.

    The number is read from the row index when painting, so it stays right as rows
    are inserted, removed or moved, without renumbering every cell.
    """

    def initStyleOption(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> None:
        super().initStyleOption(option, index)
        option.text = str(index.row() + 1)
        option.displayAlignment = Qt.AlignmentFlag.AlignCenter
        # The cell holds no text: without this feature the style would not draw it
        option.features |= QStyleOptionViewItem.ViewItemFeature.HasDisplay
