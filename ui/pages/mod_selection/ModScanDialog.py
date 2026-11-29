"""Scan of the game folders for extracted mods, run off the interface thread with its progress."""

from PySide6.QtCore import QEventLoop, Qt, QThread, Signal
from PySide6.QtWidgets import QProgressDialog

from core.CustomModScanner import (
    CustomModScanner,
    ScanCancelled,
    ScanFailureReason,
    ScannedMod,
    ScanReport,
)
from core.TranslationManager import tr


class ModScanWorker(QThread):
    """Runs `CustomModScanner.scan`, which polls the interruption request between two mods.

    Signals:
        progressed: Mods analysed, their total and the mod being analysed
        scanned: ScanReport of a completed scan
        failed: Exception that stopped the scan
    """

    progressed = Signal(int, int, str)
    scanned = Signal(object)  # ScanReport
    failed = Signal(object)  # Exception

    def __init__(self, scanner: CustomModScanner) -> None:
        super().__init__()
        self._scanner = scanner

    def run(self) -> None:
        try:
            report = self._scanner.scan(self.progressed.emit, self.isInterruptionRequested)
        except ScanCancelled:
            return
        except Exception as error:
            self.failed.emit(error)
            return
        self.scanned.emit(report)


class ModScanDialog(QProgressDialog):
    """Modal progress of a scan; cancelling interrupts the worker before anything is written.

    The dialog has no parent window, like the resolution search one: deleting
    the window active when the scan started must not delete it during the wait.
    """

    def __init__(self, scanner: CustomModScanner) -> None:
        super().__init__(tr("page.selection.mod_scan.finding"), tr("button.cancel"), 0, 0)
        self.setWindowTitle(tr("page.selection.mod_scan.title"))
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setMinimumDuration(0)
        self.setAutoReset(False)
        self.setAutoClose(False)

        self._report: ScanReport | None = None
        self._error: Exception | None = None
        self._loop = QEventLoop(self)

        self._worker = ModScanWorker(scanner)
        self._worker.progressed.connect(self._on_progressed)
        self._worker.scanned.connect(self._on_scanned)
        self._worker.failed.connect(self._on_failed)
        self._worker.finished.connect(self._loop.quit)
        self.canceled.connect(self._worker.requestInterruption)

    def scan(self) -> ScanReport | None:
        """Run the scan until its end; ``None`` when the user cancelled it.

        Raises:
            Exception: The error that stopped the scan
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
            return None
        if self._error is not None:
            raise self._error
        return self._report

    def reject(self) -> None:
        """Escape cancels the scan like the cancel button."""
        self.canceled.emit()

    def _on_progressed(self, current: int, total: int, tp2_name: str) -> None:
        self.setMaximum(total)
        self.setValue(current)
        if tp2_name:
            self.setLabelText(
                tr(
                    "page.selection.mod_scan.analysing",
                    name=tp2_name,
                    current=current + 1,
                    total=total,
                )
            )

    def _on_scanned(self, report: ScanReport) -> None:
        self._report = report

    def _on_failed(self, error: Exception) -> None:
        self._error = error


def scan_summary(report: ScanReport) -> str:
    """Return the summary of a scan: added mods, updated ones, failures, then catalogued ones."""
    lines: list[str] = []

    if report.added:
        lines.append(tr("page.selection.mod_scan.added", count=len(report.added)))
        lines.extend(_mod_line(mod) for mod in report.added)
    else:
        lines.append(tr("page.selection.mod_scan.none_added"))

    if report.updated:
        lines.extend(["", tr("page.selection.mod_scan.updated", count=len(report.updated))])
        lines.extend(_mod_line(mod) for mod in report.updated)

    if report.failures:
        lines.extend(["", tr("page.selection.mod_scan.failures", count=len(report.failures))])
        lines.extend(
            tr(
                "page.selection.mod_scan.failure_line",
                tp2=failure.tp2_name,
                reason=_failure_text(failure.reason),
            )
            for failure in report.failures
        )

    lines.extend(["", tr("page.selection.mod_scan.known", count=report.known_count)])
    return "\n".join(lines)


def _mod_line(mod: ScannedMod) -> str:
    return tr(
        "page.selection.mod_scan.mod_line",
        name=mod.name,
        mod_id=mod.mod_id,
        components=mod.component_count,
    )


def _failure_text(reason: ScanFailureReason) -> str:
    return tr(f"page.selection.mod_scan.reason.{reason.value}")
