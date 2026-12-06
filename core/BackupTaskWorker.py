"""Backup operation run off the interface thread."""

from collections.abc import Callable
import logging

from PySide6.QtCore import QThread, Signal

from core.ByteProgress import ProgressCallback

logger = logging.getLogger(__name__)


class BackupTaskWorker(QThread):
    """Runs one backup operation off the UI thread and always reports its result.

    An exception becomes the failure result built by `on_error` from its
    message, so that the page always leaves its locked state.

    Signals:
        progress: Message, current and total step of the operation
        completed: Result tuple of the operation
    """

    progress = Signal(str, int, int)
    completed = Signal(object)  # tuple

    def __init__(
        self,
        operation: Callable[[ProgressCallback], tuple],
        on_error: Callable[[str], tuple],
    ) -> None:
        super().__init__()
        self._operation = operation
        self._on_error = on_error

    def run(self) -> None:
        try:
            result = self._operation(self.progress.emit)
        except Exception as error:
            logger.error(f"Backup operation failed: {error}", exc_info=True)
            result = self._on_error(str(error))
        self.completed.emit(result)
