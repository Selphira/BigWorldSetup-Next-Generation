"""Launch of the installed game at the end of an installation."""

import logging
from pathlib import Path

from PySide6.QtCore import QProcess
from PySide6.QtWidgets import QMessageBox, QWidget

from core.TranslationManager import tr

logger = logging.getLogger(__name__)


def launch_game(parent: QWidget, executable: Path) -> None:
    """Start the game from its folder, as its shortcut would; a failure is reported."""
    logger.info("Launching the game: %s", executable)
    started, _pid = QProcess.startDetached(str(executable), [], str(executable.parent))
    if not started:
        QMessageBox.critical(
            parent,
            tr("page.installation.launch_failed_title"),
            tr("page.installation.launch_failed", path=str(executable)),
        )
