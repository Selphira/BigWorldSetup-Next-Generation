"""Scan of the game folders for extracted mods, run off the interface thread with its progress."""

from core.CustomModScanner import (
    CustomModScanner,
    ScanCancelled,
    ScanFailureReason,
    ScannedMod,
    ScanReport,
)
from core.TranslationManager import tr
from ui.widgets.ModalTaskDialog import ModalTaskDialog


class ModScanDialog(ModalTaskDialog):
    """Modal progress of a scan; cancelling interrupts it before anything is written."""

    def __init__(self, scanner: CustomModScanner) -> None:
        super().__init__(
            tr("page.selection.mod_scan.finding"),
            tr("page.selection.mod_scan.title"),
            scanner.scan,
            ScanCancelled,
        )
        self.setMinimumDuration(0)
        self.setAutoReset(False)
        self.setAutoClose(False)

    def scan(self) -> ScanReport | None:
        """Run the scan until its end; ``None`` when the user cancelled it.

        Raises:
            Exception: The error that stopped the scan
        """
        try:
            return self.run_task()
        except ScanCancelled:
            return None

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
