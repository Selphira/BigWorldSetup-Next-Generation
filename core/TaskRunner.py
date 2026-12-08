"""Registry of the worker threads, consulted before the application closes."""

from PySide6.QtCore import QObject, QThread
from shiboken6 import isValid


class TaskRunner(QObject):
    """Owns the threads it starts and follows those the managers start themselves.

    Without an owner, dropping the last Python reference to a running thread
    would destroy it while it still runs, which crashes the process. The window
    asks it whether closing must wait or be confirmed.
    """

    def __init__(self) -> None:
        super().__init__()
        self._critical: set[QThread] = set()
        # Threads whose owner is another object: followed until they exit
        self._followed: set[QThread] = set()

    def start(self, thread: QThread, critical: bool = True) -> None:
        """Start a worker; a critical one makes closing the application ask for confirmation."""
        thread.setParent(self)
        if critical:
            self._critical.add(thread)
            thread.finished.connect(lambda: self._critical.discard(thread))
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def follow(self, thread: QThread) -> None:
        """Make the window wait for a thread another object owns, started next."""
        self._followed.add(thread)
        thread.finished.connect(lambda: self._followed.discard(thread))

    def has_critical_task(self) -> bool:
        """Whether quitting now would interrupt work the user should know about."""
        return any(_runs(thread) for thread in self._critical)

    def is_running(self) -> bool:
        """Whether a worker has not exited yet."""
        threads = [*self.findChildren(QThread), *self._followed]
        return any(_runs(thread) for thread in threads)


def _runs(thread: QThread) -> bool:
    # A followed thread may be deleted by its owner before its end is noted here
    return isValid(thread) and thread.isRunning()
