"""Uncaught errors: always logged, shown only from the interface thread."""

from collections.abc import Iterator
import faulthandler
from pathlib import Path
import sys
import threading

from PySide6.QtCore import QObject, QThread, qInstallMessageHandler
import pytest
from pytestqt.qtbot import QtBot

import main


@pytest.fixture
def reporter(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[main.CrashReporter]:
    """A reporter installed for one test; the previous hooks come back afterwards."""
    monkeypatch.setattr(main, "LOG_DIR", tmp_path)
    shown: list[QThread] = []
    monkeypatch.setattr(
        main.QMessageBox,
        "critical",
        staticmethod(lambda *_args: shown.append(QThread.currentThread())),
    )
    previous_hooks = (sys.excepthook, threading.excepthook)

    owner = QObject()
    crash_reporter = main.CrashReporter(owner)
    crash_reporter.install()
    crash_reporter.shown = shown
    try:
        yield crash_reporter
    finally:
        sys.excepthook, threading.excepthook = previous_hooks
        qInstallMessageHandler(None)
        faulthandler.disable()
        crash_reporter._fault_log.close()


def _raise_in_worker_thread() -> None:
    def fail() -> None:
        raise RuntimeError("worker failure")

    worker = threading.Thread(target=fail)
    worker.start()
    worker.join()


def test_worker_thread_error_is_shown_from_the_interface_thread(
    reporter: main.CrashReporter, qtbot: QtBot, caplog: pytest.LogCaptureFixture
) -> None:
    _raise_in_worker_thread()

    qtbot.waitUntil(lambda: bool(reporter.shown))
    assert reporter.shown == [QThread.currentThread()]
    assert "Uncaught exception" in caplog.text


def test_interface_thread_error_is_shown_at_once(reporter: main.CrashReporter) -> None:
    try:
        raise ValueError("interface failure")
    except ValueError as error:
        sys.excepthook(type(error), error, error.__traceback__)

    assert reporter.shown == [QThread.currentThread()]
