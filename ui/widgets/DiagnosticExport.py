"""Export of the diagnostic archive of the current installation run."""

import logging
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget

from constants import DIAGNOSTIC_FILE_SUFFIX
from core.InstallationDiagnostic import InstallationDiagnostic
from core.InstallationExecutor import InstallationExecutor
from core.TranslationManager import tr

# File dialog filter of the exported installation diagnostic
DIAGNOSTIC_FILE_FILTER = "Zip Archives (*.zip);;All Files (*.*)"

logger = logging.getLogger(__name__)


def export_diagnostic(parent: QWidget, executor: InstallationExecutor) -> None:
    """Ask where to save the diagnostic archive of the current run, then write it.

    Closed runs are not exported: their archive is already in the history.
    """
    if not executor.has_current_run:
        return

    default_path = Path.home() / InstallationDiagnostic.default_file_name()
    file_path, _ = QFileDialog.getSaveFileName(
        parent,
        tr("page.installation.diagnostic.dialog_title"),
        str(default_path),
        DIAGNOSTIC_FILE_FILTER,
    )
    if not file_path:
        return
    target = Path(file_path)
    if target.suffix.lower() != DIAGNOSTIC_FILE_SUFFIX:
        target = target.with_name(target.name + DIAGNOSTIC_FILE_SUFFIX)

    try:
        InstallationDiagnostic(executor.journal_path).export(target)
    except OSError as error:
        logger.error("Diagnostic export failed: %s", error)
        QMessageBox.critical(
            parent,
            tr("page.installation.diagnostic.dialog_title"),
            tr("page.installation.diagnostic.failed", path=str(target), error=str(error)),
        )
        return
    QMessageBox.information(
        parent,
        tr("page.installation.diagnostic.dialog_title"),
        tr("page.installation.diagnostic.exported", path=str(target)),
    )
