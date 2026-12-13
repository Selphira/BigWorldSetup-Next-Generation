"""Modal wait of a game folder scan: report, progress shown, cancellation and failure."""

from collections.abc import Callable
import threading

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
import pytest
from pytestqt.qtbot import QtBot

from core.CustomModScanner import ScanCancelled, ScanReport
from core.TranslationManager import tr
from ui.pages.mod_selection.ModScanDialog import ModScanDialog

SCAN_TIMEOUT_S = 5

Progress = Callable[[int, int, str], None]


class FakeScanner:
    """Scanner whose `scan` is the given function, run on the worker thread."""

    def __init__(self, scan: Callable[[Progress, Callable[[], bool]], ScanReport]) -> None:
        self.scan = scan


def test_completed_scan_returns_its_report_and_shows_the_analysed_mod(qtbot: QtBot) -> None:
    report = ScanReport()
    labels: list[str] = []

    def scan(progress: Progress, is_cancelled: Callable[[], bool]) -> ScanReport:
        progress(0, 2, "first")
        progress(1, 2, "second")
        progress(2, 2, "")
        return report

    dialog = ModScanDialog(FakeScanner(scan))
    dialog.setLabelText = labels.append

    assert dialog.scan() is report
    assert labels == [
        tr("page.selection.mod_scan.analysing", name="first", current=1, total=2),
        tr("page.selection.mod_scan.analysing", name="second", current=2, total=2),
    ]
    assert dialog.maximum() == 2 and not dialog.isVisible()


def test_cancelled_scan_returns_nothing(qtbot: QtBot) -> None:
    started = threading.Event()

    def cancel_once_started() -> None:
        assert started.wait(SCAN_TIMEOUT_S)
        dialog = next(
            widget
            for widget in QApplication.topLevelWidgets()
            if isinstance(widget, ModScanDialog)
        )
        dialog.reject()

    def scan_until_cancelled(progress: Progress, is_cancelled: Callable[[], bool]) -> None:
        started.set()
        stopped = threading.Event()
        while not stopped.wait(0.01):
            if is_cancelled():
                raise ScanCancelled()

    QTimer.singleShot(0, cancel_once_started)
    dialog = ModScanDialog(FakeScanner(scan_until_cancelled))

    assert dialog.scan() is None


def test_scan_failure_is_raised_on_the_interface_thread(qtbot: QtBot) -> None:
    def failing(progress: Progress, is_cancelled: Callable[[], bool]) -> None:
        raise RuntimeError("scan failed")

    with pytest.raises(RuntimeError, match="scan failed"):
        ModScanDialog(FakeScanner(failing)).scan()
