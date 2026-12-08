"""Modal wait for an interruptible task run off the interface thread, with a cancel button."""

from collections.abc import Callable

from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtWidgets import QProgressDialog

from core.TranslationManager import tr
from core.WorkerThread import ProgressReport, TaskWorker

ProgressCallback = Callable[[int, int, str], None]
InterruptibleTask = Callable[[ProgressCallback, Callable[[], bool]], object]


class ModalTaskDialog(QProgressDialog):
    """Modal progress of an interruptible task; cancelling interrupts the worker.

    The task polls the interruption request and raises `cancelled_error` on it.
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
        self._cancelled_error = cancelled_error
        self._loop = QEventLoop(self)

        # The operation refers to the worker, never to the dialog: it must not keep it alive
        def operation(progress: ProgressReport) -> object:
            return task(
                lambda current, total, item: progress(item, current, total),
                worker.isInterruptionRequested,
            )

        worker = TaskWorker(operation, expected_errors=(cancelled_error,))
        self._worker = worker
        self._worker.progress.connect(self._relay_progress)
        self._worker.completed.connect(self._on_completed)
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
        error = self._worker.error
        self.reset()
        self.close()
        self._worker.deleteLater()

        if cancelled:
            raise self._cancelled_error()
        if error is not None:
            raise error
        return self._result

    def reject(self) -> None:
        """Escape cancels the task like the cancel button."""
        self.canceled.emit()

    def _relay_progress(self, item: str, current: int, total: int) -> None:
        self._on_progressed(current, total, item)

    def _on_progressed(self, current: int, total: int, item: str) -> None:
        """Hook showing the task progress; the task reports none by default."""

    def _on_completed(self, result: object) -> None:
        self._result = result
