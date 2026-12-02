"""The progress bar shared by the table delegates is filled to its percentage."""

from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QImage, QPainter
from pytestqt.qtbot import QtBot

from ui.Stylesheet import COLOR_ACCENT, COLOR_BACKGROUND_PRIMARY
from ui.widgets.ProgressBarPainter import paint_progress_bar

BAR_RECT = QRect(0, 0, 200, 20)


def painted_bar(percent: int) -> QImage:
    image = QImage(BAR_RECT.size(), QImage.Format.Format_RGB32)
    image.fill(QColor("black"))
    painter = QPainter(image)
    paint_progress_bar(painter, BAR_RECT, percent, "")
    painter.end()
    return image


def test_bar_is_filled_up_to_its_percentage(qtbot: QtBot) -> None:
    image = painted_bar(25)
    middle = BAR_RECT.height() // 2

    assert image.pixelColor(BAR_RECT.width() // 10, middle) == QColor(COLOR_ACCENT)
    assert image.pixelColor(BAR_RECT.width() * 3 // 4, middle) == QColor(
        COLOR_BACKGROUND_PRIMARY
    )


def test_bar_beyond_its_maximum_stays_inside_its_frame(qtbot: QtBot) -> None:
    image = painted_bar(150)

    # The right border keeps its own colour: the fill stops inside it
    assert image.pixelColor(BAR_RECT.width() - 1, BAR_RECT.height() // 2) != QColor(
        COLOR_ACCENT
    )
