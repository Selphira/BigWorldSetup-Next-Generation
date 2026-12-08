"""Owner of the worker threads started by the pages and the shared sessions."""

from PySide6.QtCore import QObject, QThread


class TaskRunner(QObject):
    """Keeps each worker thread until it has actually exited.

    Without an owner, dropping the last Python reference to a running thread
    would destroy it while it still runs, which crashes the process. The window
    asks it whether closing must wait or be confirmed.
    """

    def __init__(self) -> None:
        super().__init__()
        self._critical: set[QThread] = set()

    def start(self, thread: QThread, critical: bool = True) -> None:
        """Start a worker; a critical one makes closing the application ask for confirmation."""
        thread.setParent(self)
        if critical:
            self._critical.add(thread)
            thread.finished.connect(lambda: self._critical.discard(thread))
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def has_critical_task(self) -> bool:
        """Whether quitting now would interrupt work the user should know about."""
        return any(thread.isRunning() for thread in self._critical)

    def is_running(self) -> bool:
        """Whether a worker has not exited yet."""
        return any(thread.isRunning() for thread in self.findChildren(QThread))
