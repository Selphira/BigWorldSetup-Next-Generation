"""Backup operation run off the interface thread."""

from collections.abc import Callable
import logging

from PySide6.QtCore import QThread, Signal

from core.BackupManager import BackupError
from core.ByteProgress import ProgressCallback

logger = logging.getLogger(__name__)


class BackupTaskWorker(QThread):
    """Runs one backup operation off the UI thread and always reports its outcome.

    A BackupError is reported with its message as is; any other exception is
    logged and reported with its own message, so that the caller always leaves
    its locked state.

    Signals:
        progress: Message, current and total step of the operation
        completed: Value returned by the operation
        failed: Message of the error that stopped the operation
    """

    progress = Signal(str, int, int)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, operation: Callable[[ProgressCallback], object]) -> None:
        super().__init__()
        self._operation = operation

    def run(self) -> None:
        try:
            result = self._operation(self.progress.emit)
        except BackupError as error:
            self.failed.emit(str(error))
            return
        except Exception as error:
            logger.error(f"Backup operation failed: {error}", exc_info=True)
            self.failed.emit(str(error))
            return

        self.completed.emit(result)
