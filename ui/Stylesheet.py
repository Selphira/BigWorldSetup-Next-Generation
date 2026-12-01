"""Look of the application, shared with its standalone tools."""

import logging

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from constants import APP_ICON_FILE, APP_QT_STYLE, DEFAULT_THEME, THEMES_DIR

logger = logging.getLogger(__name__)


def load_stylesheet(theme: str = DEFAULT_THEME) -> str:
    """Load the theme stylesheet, or an empty one when it cannot be read."""
    try:
        return (THEMES_DIR / theme / "style.qss").read_text(encoding="utf-8")
    except Exception as e:
        logger.error(f"Failed to load stylesheet: {e}")
        return ""


def apply_theme(app: QApplication) -> None:
    """Apply the Qt style, the theme stylesheet and the window icon of the application."""
    app.setStyle(APP_QT_STYLE)
    app.setStyleSheet(load_stylesheet())
    app.setWindowIcon(QIcon(str(APP_ICON_FILE)))
