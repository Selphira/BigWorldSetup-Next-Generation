"""Preparation of the archives an installation order needs, without any widget.

The session plans one extraction per archive and sequence, tracks the status of
each one and prepares them in a worker: proof of the archive, extraction, then
merge into the game folder. Pages and the quick installation share it.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal

from constants import EXTRACT_DIR, WEIDU_MOD_ID
from core.ArchiveService import ArchiveService
from core.ExtractionManifest import ExtractionManifest
from core.ExtractionModels import ExtractionInfo, ExtractionStatus
from core.ExtractionPipeline import ExtractionPipeline, PreparationError
from core.GameModels import GameDefinition, GameSequence
from core.Mod import Mod
from core.Platform import current_platform
from core.SequentialJobWorker import SequentialJobWorker
from core.StateManager import StateManager

if TYPE_CHECKING:
    from core.AppServices import AppServices

logger = logging.getLogger(__name__)


class ExtractionWorker(SequentialJobWorker[ExtractionInfo, None]):
    """Prepares archives one after another: proof, extraction, then merge into the game."""

    expected_errors = (PreparationError,)

    def __init__(
        self, extractions: list[ExtractionInfo], archive_service: ArchiveService, platform: str
    ):
        super().__init__({extraction.extraction_id: extraction for extraction in extractions})
        self._pipeline = ExtractionPipeline(archive_service, platform)

    def _run_job(self, extraction: ExtractionInfo) -> None:
        self._pipeline.prepare(extraction)


class ExtractionSession(QObject):
    """Plans the extractions of the installation order and prepares them.

    Archives are prepared in the order their mods are installed, so that a mod
    sharing files with an earlier one (override folder) overwrites them as its
    installation would. A provided mod is prepared by extracting its provider's
    archive, even when the provider itself is not selected in the sequence.

    Signals:
        extraction_started: (extraction id, its number in the run, extractions in the run)
        extraction_finished: (extraction id, EXTRACTED or ERROR status)
        all_completed: (prepared count, failed count) of the run that just ended
    """

    extraction_started = Signal(str, int, int)
    extraction_finished = Signal(str, object)
    all_completed = Signal(int, int)

    def __init__(self, state_manager: StateManager, services: AppServices) -> None:
        """
        Args:
            state_manager: Application state: order and folders
            services: Catalogue, archives and the owner of the workers
        """
        super().__init__()
        self._state = state_manager
        self._games = services.games
        self._catalogue = services.mods
        self._archives = services.archives
        self._start_thread = services.tasks.start
        self._platform = current_platform()

        self.extractions: dict[str, ExtractionInfo] = {}
        self.statuses: dict[str, ExtractionStatus] = {}
        self.worker: ExtractionWorker | None = None
        self._closing = False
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

        return all(status is ExtractionStatus.EXTRACTED for status in self.statuses.values())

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
        game_def = self._games.get(selected_game)
        if not game_def:
            logger.error(f"Game definition not found: {selected_game}")
            return

        game_folders = self._state.get_game_folders()
        game_dirs = {
            seq_idx: game_path
            for seq_idx, sequence in enumerate(game_def.sequences)
            if (game_path := self._games.folder_of(sequence.game, game_folders))
        }
        if not game_dirs:
            logger.warning("No game folders configured")
            return

        for seq_idx in sorted(install_order):
            if seq_idx not in game_dirs:
                logger.warning(f"No game folder for sequence {seq_idx}")
                continue
            references = [f"{WEIDU_MOD_ID}:0", *install_order[seq_idx]]
            self._plan_sequence(game_def, seq_idx, game_dirs[seq_idx], references, download_dir)
        logger.info(f"Extractions planned: {len(self.extractions)}")

        for extraction_id, info in self.extractions.items():
            record = self._archives.record(info.mod_id)
            self.statuses[extraction_id] = ExtractionPipeline.initial_status(info, record)

    def discard(self, info: ExtractionInfo) -> None:
        """Remove what a preparation merged, so that the archive is extracted again."""
        ExtractionPipeline.discard_preparation(info)
        self.statuses[info.extraction_id] = ExtractionStatus.TO_EXTRACT

    def _plan_sequence(
        self,
        game: GameDefinition,
        seq_idx: int,
        game_dir: Path,
        references: list[str],
        download_dir: Path,
    ) -> None:
        """Add one extraction per archive of a sequence, in installation order."""
        catalogue = self._catalogue
        sequence = game.sequences[seq_idx]
        planned = self._planned_components(references)
        mod_ids = dict.fromkeys(
            reference.split(":")[0] for reference in references if reference
        )

        for mod_id in mod_ids:
            mod = catalogue.get_mod_by_id(mod_id)
            if not mod:
                logger.warning(f"Mod not found: {mod_id}")
                continue
            if not sequence.is_mod_allowed(mod_id):
                logger.debug(f"Mod {mod_id} not allowed in sequence {seq_idx}")
                continue

            owner = mod.archive_owner(catalogue)
            if owner is None:
                continue

            extraction_id = f"{owner.id}_seq{seq_idx}"
            extraction = self.extractions.get(extraction_id)
            if extraction is None:
                name = self._display_name(owner, game, sequence, seq_idx)
                extraction = self._create_extraction(
                    owner, extraction_id, name, game_dir, download_dir
                )
                if extraction is None:
                    continue
                self.extractions[extraction_id] = extraction

            if mod.tp2 and planned.get(mod_id):
                extraction.planned_components.setdefault(mod.tp2, set()).update(planned[mod_id])

    def _create_extraction(
        self,
        mod: Mod,
        extraction_id: str,
        display_name: str,
        game_dir: Path,
        download_dir: Path,
    ) -> ExtractionInfo | None:
        """Extraction of a mod archive into a game folder; None without any archive."""
        archive_path = self._archives.expected_path(mod, download_dir, self._platform)
        if archive_path is None:
            return None

        # A mod without TP2 is not installed by WeiDU: it keeps a folder of its own
        destination_path = game_dir if mod.tp2 else game_dir / EXTRACT_DIR / mod.id

        return ExtractionInfo(
            extraction_id=extraction_id,
            mod_id=mod.id,
            mod_name=display_name,
            tp2_name=mod.tp2,
            archive_path=archive_path,
            destination_path=destination_path,
            mod=mod,
            manifest_path=ExtractionManifest.path_for(game_dir, mod.id),
        )

    @staticmethod
    def _display_name(
        mod: Mod, game: GameDefinition, sequence: GameSequence, seq_idx: int
    ) -> str:
        if not game.has_multiple_sequences:
            return mod.local_name
        return f"{mod.local_name} ({sequence.game or f'Sequence {seq_idx + 1}'})"

    @staticmethod
    def _planned_components(references: list[str]) -> dict[str, set[str]]:
        """Group the planned WeiDU component numbers by mod."""
        planned: dict[str, set[str]] = {}
        for reference in references:
            mod_id, _, component = reference.partition(":")
            number = component.split(".", 1)[0]
            if number.isdigit():
                planned.setdefault(mod_id, set()).add(number)
        return planned

    # ========================================
    # Preparation
    # ========================================

    def extract(self, extractions: list[ExtractionInfo]) -> None:
        """Prepare these extractions one after another, in a worker."""
        if self._closing or self.is_extracting or not extractions:
            return

        self._run = [info.extraction_id for info in extractions]
        self.worker = ExtractionWorker(extractions, self._archives, self._platform)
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

    def shutdown(self) -> None:
        """The application closes: the extraction stops and none starts."""
        self._closing = True
        self.cancel()

    def cancel_shutdown(self) -> None:
        self._closing = False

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
