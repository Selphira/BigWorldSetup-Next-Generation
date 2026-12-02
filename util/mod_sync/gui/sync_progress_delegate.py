"""Cells of the synchronization table: coloured texts on checked rows, progress bars."""

from PySide6.QtCore import QModelIndex, QPersistentModelIndex, Qt
from PySide6.QtGui import QBrush, QPainter, QPalette
from PySide6.QtWidgets import QApplication, QStyle, QStyledItemDelegate, QStyleOptionViewItem

from ui.ItemRoles import ROLE_SYNC_PROGRESS
from ui.Stylesheet import MARGIN_TINY, SPACING_TINY
from ui.widgets.ProgressBarPainter import paint_progress_bar


class KeptColorDelegate(QStyledItemDelegate):
    """Paint a cell keeping its text colour on a selected row.

    Checked rows take the selection look, which would otherwise paint every
    text in the highlighted colour and hide the colour of a status.
    """

    def initStyleOption(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> None:
        super().initStyleOption(option, index)
        foreground = index.data(Qt.ItemDataRole.ForegroundRole)
        if isinstance(foreground, QBrush):
            option.palette.setColor(QPalette.ColorRole.HighlightedText, foreground.color())


class SyncProgressDelegate(KeptColorDelegate):
    """Paint the step of a mod in progress as a bar, filled to its share processed.

    A cell holding a percentage under `ROLE_SYNC_PROGRESS` shows the bar with
    its text on it; any other cell, pending or processed, is painted as usual,
    which keeps the coloured message of a result.
    """

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        mod_percent = index.data(ROLE_SYNC_PROGRESS)
        if not isinstance(mod_percent, int):
            super().paint(painter, option, index)
            return

        # Background only (hover, selection, alternate rows): the text goes on the bar
        background = QStyleOptionViewItem(option)
        self.initStyleOption(background, index)
        step_text = background.text
        background.text = ""
        style = background.widget.style() if background.widget else QApplication.style()
        style.drawControl(
            QStyle.ControlElement.CE_ItemViewItem, background, painter, background.widget
        )

        bar_rect = option.rect.adjusted(MARGIN_TINY, SPACING_TINY, -MARGIN_TINY, -SPACING_TINY)
        paint_progress_bar(painter, bar_rect, mod_percent, step_text)
