"""Images loaded from the resources, scaled for their widgets."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QLabel

from ui.Stylesheet import ICON_GAME_DEFAULT

# Size of the icon of a game button
GAME_BUTTON_ICON_SIZE = 64


def scaled_pixmap(image: Path | str | QPixmap, size: int) -> QPixmap:
    """Image (file or loaded) fitted in a square of `size` pixels; null when unreadable."""
    pixmap = image if isinstance(image, QPixmap) else QPixmap(str(image))
    if pixmap.isNull():
        return pixmap

    return pixmap.scaled(
        size,
        size,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )


def set_game_icon(label: QLabel, icon_path: Path) -> None:
    """Show a game icon, or the default symbol when the image cannot be read."""
    pixmap = scaled_pixmap(icon_path, GAME_BUTTON_ICON_SIZE)
    if not pixmap.isNull():
        label.setPixmap(pixmap)
        return

    label.setText(ICON_GAME_DEFAULT)
    font = label.font()
    font.setPointSize(GAME_BUTTON_ICON_SIZE)
    label.setFont(font)
