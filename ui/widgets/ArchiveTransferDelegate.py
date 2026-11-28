"""Transfer column of the download page: start button or progress bar of a row."""

from dataclasses import dataclass
from enum import Enum, auto

from PySide6.QtCore import QAbstractItemModel, QEvent, QModelIndex, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter
from PySide6.QtWidgets import QStyledItemDelegate, QStyleOptionViewItem
import qtawesome

from constants import (
    BUTTON_ICON_CANCEL,
    BUTTON_ICON_START,
    COLOR_ACCENT,
    COLOR_BACKGROUND_PRIMARY,
    COLOR_PROGRESS_BORDER,
    COLOR_STATUS_COMPLETE,
    COLOR_TEXT,
    ICON_SIZE_SMALL,
    MARGIN_TINY,
    ROLE_TRANSFER,
    SPACING_SMALL,
    SPACING_TINY,
    TRANSFER_BAR_RADIUS,
)


class TransferState(Enum):
    """What the transfer cell of an archive row offers."""

    IDLE = auto()  # Nothing to download or follow
    STARTABLE = auto()  # Archive absent: a start button is shown
    QUEUED = auto()  # Waiting for a free download slot
    DOWNLOADING = auto()  # Download running


@dataclass(frozen=True)
class TransferDisplay:
    """Content of a transfer cell, stored in its item under `ROLE_TRANSFER`."""

    state: TransferState = TransferState.IDLE
    percent: int = 0
    text: str = ""

    @property
    def can_cancel(self) -> bool:
        return self.state in (TransferState.QUEUED, TransferState.DOWNLOADING)


class ArchiveTransferDelegate(QStyledItemDelegate):
    """Paint the transfer cell and turn clicks on its button into requests.

    The cell is painted rather than holding widgets, so that it follows the
    rebuilds and sorts of the table.

    Signals:
        start_requested: Row whose download the user starts (row)
        cancel_requested: Row whose queued or running download the user cancels (row)
    """

    start_requested = Signal(int)
    cancel_requested = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._start_icon = qtawesome.icon(BUTTON_ICON_START, color=COLOR_STATUS_COMPLETE)
        self._cancel_icon = qtawesome.icon(BUTTON_ICON_CANCEL, color=COLOR_TEXT)

    # ========================================
    # Painting
    # ========================================

    def paint(
        self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex
    ) -> None:
        # Background first: hover, selection and alternate row colors.
        super().paint(painter, option, index)

        display = self._display(index)
        if display.state is TransferState.IDLE:
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if display.state is TransferState.STARTABLE:
            self._start_icon.paint(painter, self._start_button_rect(option.rect))
        else:
            self._paint_progress_bar(painter, option, display)
            self._cancel_icon.paint(painter, self._cancel_button_rect(option.rect))
        painter.restore()

    def _paint_progress_bar(
        self, painter: QPainter, option: QStyleOptionViewItem, display: TransferDisplay
    ) -> None:
        bar_rect = self._bar_rect(option.rect)
        frame = QRectF(bar_rect).adjusted(0.5, 0.5, -0.5, -0.5)

        painter.setPen(QColor(COLOR_PROGRESS_BORDER))
        painter.setBrush(QColor(COLOR_BACKGROUND_PRIMARY))
        painter.drawRoundedRect(frame, TRANSFER_BAR_RADIUS, TRANSFER_BAR_RADIUS)

        if display.percent > 0:
            chunk = QRectF(bar_rect).adjusted(1, 1, -1, -1)
            chunk.setWidth(chunk.width() * min(display.percent, 100) / 100)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(COLOR_ACCENT))
            painter.drawRoundedRect(chunk, TRANSFER_BAR_RADIUS - 1, TRANSFER_BAR_RADIUS - 1)

        text = option.fontMetrics.elidedText(
            display.text, Qt.TextElideMode.ElideRight, bar_rect.width() - 2 * SPACING_TINY
        )
        painter.setPen(QColor(COLOR_TEXT))
        painter.drawText(bar_rect, Qt.AlignmentFlag.AlignCenter, text)

    # ========================================
    # Clicks
    # ========================================

    def editorEvent(
        self,
        event: QEvent,
        model: QAbstractItemModel,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> bool:
        if not self._is_left_release(event):
            return super().editorEvent(event, model, option, index)

        display = self._display(index)
        position = event.position().toPoint()

        if display.state is TransferState.STARTABLE and self._start_button_rect(
            option.rect
        ).contains(position):
            self.start_requested.emit(index.row())
            return True
        if display.can_cancel and self._cancel_button_rect(option.rect).contains(position):
            self.cancel_requested.emit(index.row())
            return True
        return super().editorEvent(event, model, option, index)

    @staticmethod
    def _is_left_release(event: QEvent) -> bool:
        return (
            event.type() == QEvent.Type.MouseButtonRelease
            and isinstance(event, QMouseEvent)
            and event.button() == Qt.MouseButton.LeftButton
        )

    # ========================================
    # Geometry
    # ========================================

    @staticmethod
    def _display(index: QModelIndex) -> TransferDisplay:
        display = index.data(ROLE_TRANSFER)
        return display if isinstance(display, TransferDisplay) else TransferDisplay()

    @staticmethod
    def _start_button_rect(cell: QRect) -> QRect:
        rect = QRect(0, 0, ICON_SIZE_SMALL, ICON_SIZE_SMALL)
        rect.moveCenter(cell.center())
        return rect

    @staticmethod
    def _cancel_button_rect(cell: QRect) -> QRect:
        rect = QRect(0, 0, ICON_SIZE_SMALL, ICON_SIZE_SMALL)
        rect.moveCenter(cell.center())
        rect.moveRight(cell.right() - MARGIN_TINY)
        return rect

    @staticmethod
    def _bar_rect(cell: QRect) -> QRect:
        return cell.adjusted(
            MARGIN_TINY,
            SPACING_TINY,
            -(MARGIN_TINY + ICON_SIZE_SMALL + SPACING_SMALL),
            -SPACING_TINY,
        )
