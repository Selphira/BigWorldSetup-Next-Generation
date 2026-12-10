"""Analysis of an archive the user provides for missing mods, off the interface thread."""

from pathlib import Path

from core.CustomArchiveImporter import (
    ArchiveImportCancelled,
    CustomArchiveImporter,
    MissingMod,
)
from core.CustomModScanner import ScanReport
from core.TranslationManager import tr
from ui.widgets.ModalTaskDialog import ModalTaskDialog


class ArchiveImportDialog(ModalTaskDialog):
    """Modal progress of an archive import; cancelling stops it before anything is written."""

    def __init__(
        self,
        importer: CustomArchiveImporter,
        archive_path: Path,
        requested: MissingMod,
        candidates: list[MissingMod],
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
