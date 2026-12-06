"""How a session hands its worker threads to their owner."""

from collections.abc import Callable

from PySide6.QtCore import QCoreApplication, QThread

# Starts a worker; its owner keeps it until the thread has actually exited
ThreadStarter = Callable[[QThread], None]


def start_detached(thread: QThread) -> None:
    """Start a worker no page owns; the application keeps it until it has exited.

    Without an owner, dropping the last Python reference to a running thread
    would destroy it while it still runs, which crashes the process.
    """
    thread.setParent(QCoreApplication.instance())
    thread.finished.connect(thread.deleteLater)
    thread.start()
