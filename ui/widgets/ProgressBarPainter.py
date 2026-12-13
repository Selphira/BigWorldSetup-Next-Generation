"""Rounded progress bar painted inside a table cell, shared by the item delegates."""

from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QColor, QPainter

from constants import PROGRESS_PERCENT_MAXIMUM
from ui.Stylesheet import (
    COLOR_ACCENT,
    COLOR_BACKGROUND_PRIMARY,
    COLOR_PROGRESS_BORDER,
    COLOR_TEXT,
    SPACING_TINY,
)

# Corner radius of a progress bar painted in a table cell
TRANSFER_BAR_RADIUS = 5


def paint_progress_bar(painter: QPainter, rect: QRect, percent: int, text: str) -> None:
    """Paint a bar filled to a percentage, with a text centered on it.

    The text is elided to the width of the bar; the painter state is restored.
    """
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    frame = QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5)
    painter.setPen(QColor(COLOR_PROGRESS_BORDER))
    painter.setBrush(QColor(COLOR_BACKGROUND_PRIMARY))
    painter.drawRoundedRect(frame, TRANSFER_BAR_RADIUS, TRANSFER_BAR_RADIUS)

    if percent > 0:
        chunk = QRectF(rect).adjusted(1, 1, -1, -1)
        filled_share = min(percent, PROGRESS_PERCENT_MAXIMUM) / PROGRESS_PERCENT_MAXIMUM
        chunk.setWidth(chunk.width() * filled_share)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(COLOR_ACCENT))
        painter.drawRoundedRect(chunk, TRANSFER_BAR_RADIUS - 1, TRANSFER_BAR_RADIUS - 1)

    elided_text = painter.fontMetrics().elidedText(
        text, Qt.TextElideMode.ElideRight, rect.width() - 2 * SPACING_TINY
    )
    painter.setPen(QColor(COLOR_TEXT))
    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, elided_text)

    painter.restore()
