"""Worker threads whose failures always reach the interface."""

from __future__ import annotations

from collections.abc import Callable
import logging

from PySide6.QtCore import QThread, Signal

logger = logging.getLogger(__name__)

# Message, then the current and total steps of an operation
ProgressReport = Callable[[str, int, int], None]


class WorkerThread(QThread):
    """Thread running `work`; no exception leaves `run` without the `failed` signal.

    An exception escaping `run` would only be printed by Qt: the interface
    would wait for an outcome that never comes.

    Signals:
        failed: Message of the error that stopped the work

    Attributes:
        error: Exception that stopped the work, None while it did not fail
    """

    failed = Signal(str)

    # Failures logged without their traceback: the user is told, nothing is broken
    expected_errors: tuple[type[Exception], ...] = ()

    def __init__(self) -> None:
        super().__init__()
        self.error: Exception | None = None

    def run(self) -> None:
        try:
            self.work()
        except Exception as error:
            self.error = error
            if isinstance(error, self.expected_errors):
                logger.info("%s stopped: %s", type(self).__name__, error)
            else:
                logger.exception("%s stopped by an unexpected error", type(self).__name__)
            self.failed.emit(self._failure_message(error))

    def work(self) -> None:
        raise NotImplementedError

    def _failure_message(self, error: Exception) -> str:
        """Message sent with `failed`; the subclass may settle its state first."""
        return str(error)


class TaskWorker(WorkerThread):
    """Runs one operation off the interface thread and reports its result or its failure.

    The operation receives the callback reporting its progress. One that can
    be cancelled polls `isInterruptionRequested` of the worker.

    Signals:
        progress: Message, current and total step of the operation
        completed: Value returned by the operation
    """

    progress = Signal(str, int, int)
    completed = Signal(object)

    def __init__(
        self,
        operation: Callable[[ProgressReport], object],
        expected_errors: tuple[type[Exception], ...] = (),
    ) -> None:
        super().__init__()
        self._operation = operation
        self.expected_errors = expected_errors

    def work(self) -> None:
        self.completed.emit(self._operation(self.progress.emit))
