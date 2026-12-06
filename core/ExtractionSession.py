"""Preparation of the archives an installation order needs, without any widget.

The session plans one extraction per archive and sequence, tracks the status of
each one and prepares them in a worker: proof of the archive, extraction, then
merge into the game folder. Pages and the quick installation share it.
"""

import logging
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from core.ArchiveExtractor import ExtractionInfo, ExtractionStatus
from core.ArchiveService import ArchiveService
from core.DirectoryMerger import DirectoryMerger
from core.ExtractionPipeline import ExtractionPipeline, PreparationError
from core.ExtractionPlanner import ExtractionPlanner
from core.Platform import Platform
from core.SequentialJobWorker import SequentialJobWorker
from core.StateManager import StateManager
from core.ThreadStarter import ThreadStarter, start_detached

logger = logging.getLogger(__name__)


class ExtractionWorker(SequentialJobWorker[ExtractionInfo, None]):
    """Prepares archives one after another: proof, extraction, then merge into the game."""

    expected_errors = (PreparationError,)

    def __init__(
        self,
        extractions: list[ExtractionInfo],
        archive_service: ArchiveService | None = None,
        platform: str | None = None,
    ):
        super().__init__({extraction.extraction_id: extraction for extraction in extractions})
        self._merger = DirectoryMerger()
        self._pipeline = ExtractionPipeline(self._merger, archive_service, platform)

    def _run_job(self, extraction: ExtractionInfo) -> None:
        self._pipeline.prepare(extraction)


class ExtractionSession(QObject):
    """Plans the extractions of the installation order and prepares them.

    Signals:
        extraction_started: (extraction id, its number in the run, extractions in the run)
        extraction_finished: (extraction id, EXTRACTED or ERROR status)
        all_completed: (prepared count, failed count) of the run that just ended
    """

    extraction_started = Signal(str, int, int)
    extraction_finished = Signal(str, object)
    all_completed = Signal(int, int)

    def __init__(
        self, state_manager: StateManager, start_thread: ThreadStarter = start_detached
    ) -> None:
        """
        Args:
            state_manager: Application state: order, folders, custom archives
            start_thread: Starts a worker; its owner keeps it until it has exited
        """
        super().__init__()
        self._state = state_manager
        self._start_thread = start_thread
        self._archive_service = ArchiveService(state_manager.get_archive_registry())
        self._planner: ExtractionPlanner | None = None

        self.extractions: dict[str, ExtractionInfo] = {}
        self.statuses: dict[str, ExtractionStatus] = {}
        self.worker: ExtractionWorker | None = None
        self._run: list[str] = []

    @property
    def is_extracting(self) -> bool:
        return self.worker is not None

    def status(self, extraction_id: str) -> ExtractionStatus:
        return self.statuses.get(extraction_id, ExtractionStatus.TO_EXTRACT)

    @property
    def is_complete(self) -> bool:
        """Whether every planned archive is prepared, the installation may then start."""
        if self.is_extracting or not self.extractions:
            return False

        # FIXME: Authorize MISSING_ARCHIVE temporary
        return all(
            status in (ExtractionStatus.EXTRACTED, ExtractionStatus.MISSING_ARCHIVE)
            for status in self.statuses.values()
        )

    def pending(self) -> list[ExtractionInfo]:
        """Extractions not prepared yet, or whose preparation failed."""
        return [
            info
            for extraction_id, info in self.extractions.items()
            if self.status(extraction_id).needs_extraction
        ]

    # ========================================
    # Plan
    # ========================================

    def load(self, download_dir: Path) -> None:
        """Plan the extractions of the installation order and check which are prepared."""
        self.extractions.clear()
        self.statuses.clear()

        install_order = self._state.get_install_order()
        if not install_order:
            logger.warning("No installation order available")
            return

        selected_game = self._state.get_selected_game()
        game_def = self._state.get_game_manager().get(selected_game)
        if not game_def:
            logger.error(f"Game definition not found: {selected_game}")
            return

        game_dirs = {
            seq_idx: game_path
            for seq_idx, sequence in enumerate(game_def.sequences)
            if (game_path := self._state.get_game_path(sequence.game))
        }
        if not game_dirs:
            logger.warning("No game folders configured")
            return

        self._planner = ExtractionPlanner(
            self._state.get_mod_manager(),
            self._state.get_custom_archive,
            download_dir,
            Platform.get_current(),
        )
        self.extractions = self._planner.plan(game_def, game_dirs, install_order)
        for extraction_id, info in self.extractions.items():
            self.statuses[extraction_id] = self._initial_status(info)

    def refresh_mod(self, mod_id: str) -> None:
        """Plan again the extractions of one archive after the user changed it.

        The other extractions keep their status: their manifests are not read again.
        """
        mod = self._state.get_mod_manager().get_mod_by_id(mod_id)
        archive_path = self._planner.archive_path(mod) if mod and self._planner else None

        for extraction_id, info in list(self.extractions.items()):
            if info.mod_id != mod_id:
                continue
            # The planner lists no extraction without an archive
            if archive_path is None:
                del self.extractions[extraction_id]
                self.statuses.pop(extraction_id, None)
                continue
            info.archive_path = archive_path
            info.error_message = None
            self.statuses[extraction_id] = self._initial_status(info)

    def discard(self, info: ExtractionInfo) -> None:
        """Remove what a preparation merged, so that the archive is extracted again."""
        ExtractionPipeline.discard_preparation(info)
        self.statuses[info.extraction_id] = ExtractionStatus.TO_EXTRACT

    def _initial_status(self, info: ExtractionInfo) -> ExtractionStatus:
        record = self._state.get_archive_registry().get(info.mod_id)
        return ExtractionPipeline.initial_status(info, record)

    # ========================================
    # Preparation
    # ========================================

    def extract(self, extractions: list[ExtractionInfo]) -> None:
        """Prepare these extractions one after another, in a worker."""
        if self.is_extracting or not extractions:
            return

        self._run = [info.extraction_id for info in extractions]
        self.worker = ExtractionWorker(
            extractions, self._archive_service, Platform.get_current()
        )
        self.worker.job_started.connect(self._on_started)
        self.worker.job_completed.connect(self._on_completed)
        self.worker.job_failed.connect(self._on_failed)
        self.worker.all_completed.connect(self._on_all_completed)
        self._start_thread(self.worker)
        logger.info("Started extraction of %d archives", len(extractions))

    def cancel(self) -> None:
        """Stop between two archives: the one in progress is completed."""
        if self.worker:
            self.worker.cancel()

    def _on_started(self, extraction_id: str, _info: ExtractionInfo) -> None:
        self.statuses[extraction_id] = ExtractionStatus.EXTRACTING
        number = self._run.index(extraction_id) + 1
        self.extraction_started.emit(extraction_id, number, len(self._run))

    def _on_completed(self, extraction_id: str, _result: None) -> None:
        self.statuses[extraction_id] = ExtractionStatus.EXTRACTED
        logger.debug(f"Completed extraction: {extraction_id}")
        self.extraction_finished.emit(extraction_id, ExtractionStatus.EXTRACTED)

    def _on_failed(self, extraction_id: str, error_message: str) -> None:
        self.statuses[extraction_id] = ExtractionStatus.ERROR
        if extraction_id in self.extractions:
            self.extractions[extraction_id].error_message = error_message
        logger.error(f"Extraction error for {extraction_id}: {error_message}")
        self.extraction_finished.emit(extraction_id, ExtractionStatus.ERROR)

    def _on_all_completed(self) -> None:
        self.worker = None
        run, self._run = self._run, []
        success = sum(self.status(key) is ExtractionStatus.EXTRACTED for key in run)
        errors = sum(self.status(key) is ExtractionStatus.ERROR for key in run)
        logger.info(f"Extraction completed: {success} success, {errors} errors")
        self.all_completed.emit(success, errors)
