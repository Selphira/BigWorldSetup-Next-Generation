"""Worker threads: failures always reported, and the registry the window waits on."""

import logging
from pathlib import Path
import threading
from unittest.mock import Mock

from PySide6.QtCore import QCoreApplication, QThread
import pytest
from pytestqt.qtbot import QtBot

from core.QuickInstallRunner import QuickInstallRunner
from core.StateManager import StateManager
from core.TaskRunner import TaskRunner
from core.WorkerThread import TaskWorker, WorkerThread
from tests.conftest import services_for


class Broken(WorkerThread):
    def work(self) -> None:
        raise KeyError("lost")


def test_unexpected_error_is_reported_with_its_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    worker = Broken()
    failures: list[str] = []
    worker.failed.connect(failures.append)

    worker.run()

    assert failures == ["'lost'"]
    assert isinstance(worker.error, KeyError)
    assert caplog.records[-1].exc_info is not None


def test_expected_error_is_reported_without_traceback(caplog: pytest.LogCaptureFixture) -> None:
    def refused(_progress: object) -> None:
        raise PermissionError("read only")

    worker = TaskWorker(refused, expected_errors=(PermissionError,))
    failures: list[str] = []
    completions: list[object] = []
    worker.failed.connect(failures.append)
    worker.completed.connect(completions.append)
    caplog.set_level(logging.INFO)

    worker.run()

    assert failures == ["read only"] and completions == []
    assert caplog.records[-1].exc_info is None


def test_task_reports_its_progress_then_its_result() -> None:
    def operation(progress) -> int:
        progress("half", 1, 2)
        return 42

    worker = TaskWorker(operation)
    events: list[object] = []
    worker.progress.connect(lambda *args: events.append(args))
    worker.completed.connect(events.append)

    worker.run()

    assert events == [("half", 1, 2), 42]
    assert worker.error is None


class Waiting(QThread):
    def __init__(self) -> None:
        super().__init__()
        self.release = threading.Event()

    def run(self) -> None:
        self.release.wait(5)


def test_window_waits_for_a_thread_another_object_owns(qtbot: QtBot) -> None:
    tasks = TaskRunner()
    tasks.setParent(QCoreApplication.instance())
    owner = QThread()  # Any object owning the thread
    thread = Waiting()
    thread.setParent(owner)

    tasks.follow(thread)
    thread.start()

    assert tasks.is_running()
    assert not tasks.has_critical_task()
    assert thread.parent() is owner

    thread.release.set()
    qtbot.waitUntil(lambda: not tasks.is_running(), timeout=5000)
    thread.wait()


def test_followed_thread_deleted_by_its_owner_is_not_running() -> None:
    tasks = TaskRunner()
    thread = Waiting()
    tasks.follow(thread)

    import shiboken6

    shiboken6.delete(thread)

    assert not tasks.is_running()


def test_aborted_shutdown_lets_every_phase_of_the_quick_installation_start_again(
    state_manager: StateManager, tmp_path: Path
) -> None:
    services = services_for(state_manager, tmp_path)
    runner = QuickInstallRunner(state_manager, services)
    extraction = services.extraction

    runner.shutdown()
    extraction.extract([Mock()])
    assert extraction.worker is None

    runner.cancel_shutdown()
    assert not services.downloads._closing
    assert not extraction._closing
    assert not services.installation._closing
