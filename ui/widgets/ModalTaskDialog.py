"""Modal wait for an interruptible task run off the interface thread, with a cancel button."""

from collections.abc import Callable

from PySide6.QtCore import QEventLoop, Qt, QThread, Signal
from PySide6.QtWidgets import QProgressDialog

from core.TranslationManager import tr

ProgressCallback = Callable[[int, int, str], None]
InterruptibleTask = Callable[[ProgressCallback, Callable[[], bool]], object]


class InterruptibleWorker(QThread):
    """Runs a task that polls the interruption request and raises `cancelled_error` on it.

    Signals:
        progressed: Items done, their total and the item in progress
        completed: Result of a task that ran to its end
        failed: Exception that stopped the task
    """

    progressed = Signal(int, int, str)
    completed = Signal(object)
    failed = Signal(object)  # Exception

    def __init__(self, task: InterruptibleTask, cancelled_error: type[Exception]) -> None:
        super().__init__()
        self._task = task
        self._cancelled_error = cancelled_error

    def run(self) -> None:
        try:
            result = self._task(self.progressed.emit, self.isInterruptionRequested)
        except self._cancelled_error:
            return
        except Exception as error:
            self.failed.emit(error)
            return
        self.completed.emit(result)


class ModalTaskDialog(QProgressDialog):
    """Modal progress of an interruptible task; cancelling interrupts the worker.

    The dialog has no parent window: deleting the window active when the task
    started must not delete the dialog during the wait.
    """

    def __init__(
        self,
        label: str,
        title: str,
        task: InterruptibleTask,
        cancelled_error: type[Exception],
    ) -> None:
        super().__init__(label, tr("button.cancel"), 0, 0)
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)

        self._result: object = None
        self._error: Exception | None = None
        self._cancelled_error = cancelled_error
        self._loop = QEventLoop(self)

        self._worker = InterruptibleWorker(task, cancelled_error)
        self._worker.progressed.connect(self._on_progressed)
        self._worker.completed.connect(self._on_completed)
        self._worker.failed.connect(self._on_failed)
        self._worker.finished.connect(self._loop.quit)
        self.canceled.connect(self._worker.requestInterruption)

    def run_task(self) -> object:
        """Run the task until its end and return its result.

        Raises:
            Exception: `cancelled_error` when the user cancelled, or the error that stopped the task
        """
        self.setValue(0)
        self._worker.start()
        self._loop.exec()
        self._worker.wait()

        cancelled = self.wasCanceled()
        self.reset()
        self.close()
        self._worker.deleteLater()

        if cancelled:
            raise self._cancelled_error()
        if self._error is not None:
            raise self._error
        return self._result

    def reject(self) -> None:
        """Escape cancels the task like the cancel button."""
        self.canceled.emit()

    def _on_progressed(self, current: int, total: int, item: str) -> None:
        """Hook showing the task progress; the task reports none by default."""

    def _on_completed(self, result: object) -> None:
        self._result = result

    def _on_failed(self, error: Exception) -> None:
        self._error = error
