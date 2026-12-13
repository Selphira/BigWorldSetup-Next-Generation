"""Analysis of an archive the user provides for missing mods, off the interface thread."""

import logging
from pathlib import Path

from PySide6.QtWidgets import QMessageBox, QWidget

from core.CustomArchiveImporter import (
    ArchiveImportCancelled,
    ArchiveImportError,
    CustomArchiveImporter,
    MissingMod,
)
from core.CustomModScanner import ScanReport
from core.TranslationManager import tr
from ui.widgets.ModalTaskDialog import ModalTaskDialog

logger = logging.getLogger(__name__)


def import_archive(
    parent: QWidget,
    importer: CustomArchiveImporter,
    archive_path: Path,
    requested: MissingMod | None = None,
    candidates: list[MissingMod] | None = None,
) -> ScanReport | None:
    """Import an archive under a modal progress and explain why it failed.

    Returns:
        The added and updated mods; None when cancelled or failed, the failure shown
    """
    try:
        report = ArchiveImportDialog(
            importer, archive_path, requested, candidates
        ).import_archive()
    except ArchiveImportError as error:
        logger.warning("Archive %s refused: %s", archive_path, error)
        show_import_error(parent, import_error_text(error, archive_path))
        return None
    except Exception as error:
        logger.error("Import of archive %s failed: %s", archive_path, error, exc_info=True)
        show_import_error(
            parent, tr("page.type.quick.archive.error.unexpected", error=str(error))
        )
        return None

    if report is None:
        logger.info("Import of archive %s cancelled", archive_path)
    return report


def import_error_text(error: ArchiveImportError, archive_path: Path) -> str:
    details = error.details
    if error.extraction_failure is not None:
        details = tr(
            "page.extraction.error_extraction_refused",
            reason=tr(f"page.extraction.failure.{error.extraction_failure.value}"),
            detail=error.details,
        )
    return tr(
        f"page.type.quick.archive.error.{error.failure.value}",
        archive=archive_path.name,
        details=details,
    )


def show_import_error(parent: QWidget, text: str) -> None:
    QMessageBox.critical(parent, tr("page.type.quick.archive.title"), text)


class ArchiveImportDialog(ModalTaskDialog):
    """Modal progress of an archive import; cancelling stops it before anything is written."""

    def __init__(
        self,
        importer: CustomArchiveImporter,
        archive_path: Path,
        requested: MissingMod | None = None,
        candidates: list[MissingMod] | None = None,
    ) -> None:
        super().__init__(
            tr("page.type.quick.archive.extracting", archive=archive_path.name),
            tr("page.type.quick.archive.title"),
            lambda progress, is_cancelled: importer.import_archive(
                archive_path, requested, candidates, progress, is_cancelled
            ),
            ArchiveImportCancelled,
        )
        self.setMinimumDuration(0)
        self.setAutoReset(False)
        self.setAutoClose(False)

    def import_archive(self) -> ScanReport | None:
        """Run the import until its end; ``None`` when the user cancelled it.

        Raises:
            Exception: The error that stopped the import
        """
        try:
            return self.run_task()
        except ArchiveImportCancelled:
            return None

    def _on_progressed(self, current: int, total: int, item: str) -> None:
        self.setMaximum(total)
        self.setValue(current)
        if not total:
            self.setLabelText(tr("page.type.quick.archive.extracting", archive=item))
        elif item:
            self.setLabelText(
                tr(
                    "page.type.quick.archive.analysing",
                    name=item,
                    current=current + 1,
                    total=total,
                )
            )
