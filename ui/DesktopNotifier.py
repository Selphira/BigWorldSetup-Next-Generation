"""Notifications shown outside the window while the user does something else."""

from collections.abc import Callable
import logging

from PySide6.QtWidgets import QApplication, QSystemTrayIcon, QWidget

# Time a desktop notification stays visible
NOTIFICATION_DURATION_MS = 10000

logger = logging.getLogger(__name__)


class DesktopNotifier:
    """Draws the attention of a user who left the window: taskbar and system notification."""

    def __init__(self, window: Callable[[], QWidget]) -> None:
        """
        Args:
            window: Window to bring to the user's attention
        """
        self._window = window
        self._tray: QSystemTrayIcon | None = None

    def notify(self, title: str, message: str) -> None:
        """Flash the window in the taskbar and, if it is not active, show a notification."""
        window = self._window()
        QApplication.alert(window)
        if window.isActiveWindow() or not QSystemTrayIcon.isSystemTrayAvailable():
            return

        if self._tray is None:
            self._tray = QSystemTrayIcon(QApplication.windowIcon(), window)
        self._tray.show()
        self._tray.showMessage(
            title, message, QSystemTrayIcon.MessageIcon.Information, NOTIFICATION_DURATION_MS
        )
        logger.debug("Desktop notification: %s", title)
