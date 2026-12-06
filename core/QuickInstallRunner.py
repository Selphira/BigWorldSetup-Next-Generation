"""Quick installation: backups, downloads, extraction and installation in one run.

The runner chains the phases with the sessions the pages use, without any
widget. A problem it cannot settle alone suspends it until the user decides:
archives that cannot be downloaded or prepared are retried, provided by hand
or left out with their mods; an installation stopped can be resumed.
"""

from __future__ import annotations

from enum import Enum
import logging
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from constants import (
    QUICK_INSTALL_LEFT_OUT_OPTION,
    QUICK_INSTALL_PAGE_ID,
    QUICK_INSTALL_SET_ASIDE_OPTION,
)
from core.ArchiveExtractor import ExtractionStatus
from core.ArchiveService import ArchiveService
from core.BackupManager import BackupManager
from core.BackupTaskWorker import BackupTaskWorker
from core.DownloadSession import DownloadSession, ProgressPhase
from core.ExtractionSession import ExtractionSession
from core.GameModels import GameDefinition
from core.InstallationSession import InstallationSession
from core.Platform import Platform
from core.QuickInstallReport import QuickInstallReport
from core.QuickInstallSummary import FolderState, GameFolderReadiness, QuickInstallSummarizer
from core.StateManager import StateManager
from core.ThreadStarter import ThreadStarter, start_detached
from core.TranslationManager import tr

logger = logging.getLogger(__name__)

# Page whose options decide how the installation batches and pauses
INSTALLATION_PAGE_ID = "installation"


class QuickPhase(Enum):
    """Phases of a quick installation, in the order they run."""

    BACKUP = "backup"
    DOWNLOAD = "download"
    EXTRACTION = "extraction"
    INSTALLATION = "installation"


class QuickInstallRunner(QObject):
    """Runs the phases of a quick installation one after another.

    Signals:
        phase_started: QuickPhase now running
        phase_completed: QuickPhase done
        progress: (done, total, what is being done) of the running phase; an empty
            text keeps the previous one
        issues_found: (QuickPhase, mod ids) whose archive is not usable; the runner
            waits for `retry`, `ignore` or `stop`
        undetermined_found: (sequence, position) of operations a resumed run cannot
            prove; the runner waits for their decisions, then `install`
        finished: Every component was played; the run waits to be closed
        stopped: The run stopped before its end, by the user or a failure
        failed: Message of the failure that stopped the run
    """

    phase_started = Signal(object)
    phase_completed = Signal(object)
    progress = Signal(int, int, str)
    issues_found = Signal(object, list)
    undetermined_found = Signal(list)
    finished = Signal()
    stopped = Signal()
    failed = Signal(str)

    def __init__(
        self, state_manager: StateManager, start_thread: ThreadStarter = start_detached
    ) -> None:
        super().__init__()
        self._state = state_manager
        self._start_thread = start_thread

        self.backups = BackupManager()
        self.downloads = DownloadSession(state_manager, start_thread)
        self.extraction = ExtractionSession(state_manager, start_thread)
        self.installation = InstallationSession(state_manager, start_thread=start_thread)

        self.phase: QuickPhase | None = None
        self.is_running = False
        self._backup_queue: list[GameFolderReadiness] = []
        self._progress_done = 0
        self._progress_total = 0

        self._connect_sessions()

    def _connect_sessions(self) -> None:
        self.downloads.busy_changed.connect(self._on_downloads_busy_changed)
        self.downloads.progress_started.connect(self._on_download_progress_started)
        self.downloads.progress_extended.connect(self._on_download_progress_extended)
        self.downloads.progress_advanced.connect(self._on_download_progress_advanced)
        self.extraction.extraction_started.connect(self._on_extraction_started)
        self.extraction.all_completed.connect(self._on_extraction_completed)
        self.installation.run_played.connect(self._on_installation_played)
        self.installation.run_stopped.connect(self._on_installation_stopped)

    # ========================================
    # Run
    # ========================================

    @property
    def is_resumable(self) -> bool:
        """Whether an installation run is open: the run resumes with the installation."""
        return self.installation.executor.is_active

    def start(self) -> None:
        """Run every phase, or resume the open installation run."""
        if self.is_running:
            return

        self.installation.executor.load()
        if self.is_resumable:
            logger.info("Quick installation resumed with its installation run")
            self._start_installation()
        else:
            logger.info("Quick installation started")
            self._start_backup()

    def retry(self) -> None:
        """Try again the archives of the phase waiting on issues."""
        if self.is_running:
            return
        self.is_running = True
        if self.phase is QuickPhase.DOWNLOAD:
            for mod_id in self._failing_downloads():
                if self.downloads.can_start_download(mod_id):
                    self.downloads.download(mod_id)
            self.downloads.download_all_missing()
            if not self.downloads.is_busy:
                self._check_downloads()
        elif self.phase is QuickPhase.EXTRACTION:
            self._extract_pending()

    def provide_archive(self, mod_id: str, archive_path: Path) -> None:
        """Use an archive the user chose for a mod whose download failed."""
        if self.phase is not QuickPhase.DOWNLOAD:
            return
        self.is_running = True
        self.downloads.associate_manual(mod_id, archive_path)

    def check_again(self) -> None:
        """Look again at the archives, after the user accepted or refused one."""
        if self.phase is QuickPhase.DOWNLOAD and not self.downloads.is_busy:
            self.is_running = True
            self._check_downloads()

    def ignore(self, mod_ids: list[str]) -> None:
        """Leave out these archives and every selected mod they deliver, then go on."""
        if self.is_running or self.phase not in (QuickPhase.DOWNLOAD, QuickPhase.EXTRACTION):
            return

        self._drop_archives(set(mod_ids))
        self.is_running = True
        if self.phase is QuickPhase.DOWNLOAD:
            self._complete(QuickPhase.DOWNLOAD)
            self._start_extraction()
        else:
            self._complete(QuickPhase.EXTRACTION)
            self._start_installation()

    def stop(self) -> None:
        """Stop the running phase; WeiDU is terminated at once."""
        logger.info("Quick installation stopped in phase %s", self.phase)
        self.downloads.cancel_all()
        self.extraction.cancel()
        if self.installation.is_installing:
            self.installation.stop()
            return
        self._halt()

    def shutdown(self) -> None:
        """The application closes: nothing new starts."""
        self.downloads.shutdown()
        self.extraction.cancel()
        self.installation.shutdown()

    def _enter(self, phase: QuickPhase) -> None:
        self.phase = phase
        self.is_running = True
        self._progress_done = self._progress_total = 0
        logger.info("Quick installation phase: %s", phase.value)
        self.phase_started.emit(phase)

    def _complete(self, phase: QuickPhase) -> None:
        self.phase_completed.emit(phase)

    def _wait_for_user(self, mod_ids: list[str]) -> None:
        self.is_running = False
        logger.warning("Quick installation waits on %s: %s", self.phase.value, mod_ids)
        self.issues_found.emit(self.phase, mod_ids)

    def _halt(self, message: str = "") -> None:
        self.is_running = False
        if message:
            logger.error("Quick installation failed: %s", message)
            self.failed.emit(message)
        self.stopped.emit()

    def _report_progress(self, item: str = "") -> None:
        self.progress.emit(self._progress_done, self._progress_total, item)

    # ========================================
    # Backups
    # ========================================

    def _start_backup(self) -> None:
        """Back up each unmodded game, or restore the backup of each modded one."""
        self._enter(QuickPhase.BACKUP)
        game = self._game()
        backup_root = self._state.get_backup_folder()
        if game is None or not backup_root:
            self._halt(tr("page.quick_install.error.configuration"))
            return

        self.backups.set_backup_root(backup_root)
        folders = self._summarizer(game).folders(self._game_dirs(game))
        blocked = [folder for folder in folders if folder.state is FolderState.BLOCKED]
        if blocked:
            self._halt(tr("page.quick_install.error.blocked", folder=str(blocked[0].folder)))
            return

        self._backup_queue = [
            folder
            for folder in folders
            if folder.state is FolderState.RESTORABLE or folder.clean_backup is None
        ]
        self._progress_total = len(self._backup_queue)
        self._next_backup()

    def _next_backup(self) -> None:
        if not self._backup_queue:
            self._complete(QuickPhase.BACKUP)
            self._start_download()
            return

        folder = self._backup_queue.pop(0)
        game = self._state.get_game_manager().get(folder.game_code)
        game_name = game.name if game else folder.game_code
        if folder.state is FolderState.RESTORABLE:
            backup_id = folder.clean_backup.backup_id
            logger.info("Restoring %s into %s", backup_id, folder.folder)
            item = tr("page.quick_install.restoring", game=game_name)

            def operation(progress):
                return self.backups.restore_backup(backup_id, folder.folder, progress)
        else:
            logger.info("Backing up %s", folder.folder)
            item = tr("page.quick_install.backing_up", game=game_name)

            def operation(progress):
                return self.backups.create_backup(
                    folder.game_code, game_name, folder.folder, progress
                )

        self._report_progress(item)
        worker = BackupTaskWorker(operation, lambda error: (False, None, error))
        worker.progress.connect(lambda message, _done, _total: self._report_progress(message))
        worker.completed.connect(lambda result: self._on_backup_done(*result))
        self._start_thread(worker)

    def _on_backup_done(self, success: bool, _result: object, error: str) -> None:
        if not success:
            self._halt(error)
            return
        self._progress_done += 1
        self._next_backup()

    # ========================================
    # Downloads
    # ========================================

    def _start_download(self) -> None:
        self._enter(QuickPhase.DOWNLOAD)
        self.downloads.load(Path(self._state.get_download_folder()))
        self.downloads.download_all_missing()
        if not self.downloads.is_busy:
            self._check_downloads()

    def _on_downloads_busy_changed(self) -> None:
        if self.phase is QuickPhase.DOWNLOAD and self.is_running and not self.downloads.is_busy:
            self._check_downloads()

    def _failing_downloads(self) -> list[str]:
        return [
            mod_id
            for mod_id in self.downloads.archives
            if not self.downloads.status(mod_id).is_usable
        ]

    def _check_downloads(self) -> None:
        failing = self._failing_downloads()
        if failing:
            self._wait_for_user(failing)
            return
        self._complete(QuickPhase.DOWNLOAD)
        self._start_extraction()

    def _on_download_progress_started(self, total: int, phase: ProgressPhase) -> None:
        if self.phase is QuickPhase.DOWNLOAD:
            self._progress_done, self._progress_total = 0, total
            self._report_progress(tr(f"page.quick_install.progress.{phase.name.lower()}"))

    def _on_download_progress_extended(self, count: int) -> None:
        if self.phase is QuickPhase.DOWNLOAD:
            self._progress_total += count
            self._report_progress()

    def _on_download_progress_advanced(self) -> None:
        if self.phase is QuickPhase.DOWNLOAD:
            self._progress_done += 1
            self._report_progress()

    # ========================================
    # Extraction
    # ========================================

    def _start_extraction(self) -> None:
        self._enter(QuickPhase.EXTRACTION)
        self.extraction.load(Path(self._state.get_download_folder()))
        self._extract_pending()

    def _extract_pending(self) -> None:
        pending = self.extraction.pending()
        if pending:
            self.extraction.extract(pending)
        else:
            self._check_extraction()

    def _on_extraction_started(self, extraction_id: str, number: int, total: int) -> None:
        if self.phase is QuickPhase.EXTRACTION:
            self._progress_done, self._progress_total = number - 1, total
            info = self.extraction.extractions.get(extraction_id)
            archive = info.archive_path.name if info else extraction_id
            self._report_progress(tr("page.quick_install.progress.extraction", archive=archive))

    def _on_extraction_completed(self, _success: int, _errors: int) -> None:
        if self.phase is QuickPhase.EXTRACTION and self.is_running:
            self._progress_done = self._progress_total
            self._report_progress()
            self._check_extraction()

    def _check_extraction(self) -> None:
        failing = sorted(
            {
                info.mod_id
                for extraction_id, info in self.extraction.extractions.items()
                if self.extraction.status(extraction_id) is not ExtractionStatus.EXTRACTED
            }
        )
        if failing:
            self._wait_for_user(failing)
            return
        self._complete(QuickPhase.EXTRACTION)
        self._start_installation()

    # ========================================
    # Installation
    # ========================================

    def _start_installation(self) -> None:
        self._enter(QuickPhase.INSTALLATION)
        session = self.installation
        session.batch_install = self._installation_option("batch_install")
        session.set_pause_settings(
            self._installation_option("pause_on_error"),
            self._installation_option("pause_on_warning"),
        )

        session.executor.load()
        if session.executor.load_error:
            self._halt(
                tr(
                    "page.installation.journal_unreadable",
                    path=str(session.executor.journal_path),
                    error=session.executor.load_error,
                )
            )
            return

        report = session.open()
        if report is None:
            self._halt()
            return

        undetermined = report.reconciliation.undetermined
        if undetermined:
            self.is_running = False
            self.undetermined_found.emit(undetermined)
            return
        session.run()

    def install(self) -> None:
        """Run the installation once the undetermined operations are decided."""
        self.is_running = True
        self.installation.run()

    def give_up_installation(self) -> None:
        """Leave the run open without installing, the undetermined operations undecided."""
        self.installation.executor.release()
        self._halt()

    def _installation_option(self, option: str) -> bool:
        return bool(self._state.get_page_option(INSTALLATION_PAGE_ID, option, True))

    def _on_installation_played(self, _report: object) -> None:
        self.is_running = False
        self._complete(QuickPhase.INSTALLATION)
        logger.info("Quick installation played")
        self.finished.emit()

    def _on_installation_stopped(self, _last_batch: int) -> None:
        self._halt()

    # ========================================
    # Selection left out
    # ========================================

    def _drop_archives(self, owner_ids: set[str]) -> None:
        """Remove from the selection and the orders every mod delivered by these archives."""
        catalogue = self._state.get_mod_manager()

        def kept(reference: str) -> bool:
            mod = catalogue.get_mod_by_id(reference.partition(":")[0])
            owner = mod.archive_owner(catalogue) if mod else None
            return owner is None or owner.id not in owner_ids

        selection = self._state.get_selected_components()
        dropped = sorted({ref.partition(":")[0] for ref in selection if not kept(ref)})
        self._state.set_selected_components([ref for ref in selection if kept(ref)])
        self._state.set_install_order(
            {
                index: [reference for reference in order if kept(reference)]
                for index, order in self._state.get_install_order().items()
            }
        )
        self._state.set_page_option(
            QUICK_INSTALL_PAGE_ID, QUICK_INSTALL_LEFT_OUT_OPTION, self.left_out_mods + dropped
        )
        logger.warning("Mods left out of the quick installation: %s", dropped)

    # ========================================
    # Report
    # ========================================

    @property
    def left_out_mods(self) -> list[str]:
        """Mods left out during the run, kept with the state so that a resumed run has them."""
        return list(
            self._state.get_page_option(
                QUICK_INSTALL_PAGE_ID, QUICK_INSTALL_LEFT_OUT_OPTION, []
            )
        )

    def report(self) -> QuickInstallReport:
        """What became of every component of the logs."""
        set_aside = self._state.get_page_option(
            QUICK_INSTALL_PAGE_ID, QUICK_INSTALL_SET_ASIDE_OPTION, []
        )
        return QuickInstallReport.build(
            self.installation.journal, self.left_out_mods, list(set_aside)
        )

    # ========================================
    # Game
    # ========================================

    def _game(self) -> GameDefinition | None:
        return self._state.get_game_manager().get(self._state.get_selected_game())

    def _game_dirs(self, game: GameDefinition) -> dict[int, Path]:
        return {
            index: path
            for index, sequence in enumerate(game.sequences)
            if (path := self._state.get_game_path(sequence.game))
        }

    def _summarizer(self, game: GameDefinition) -> QuickInstallSummarizer:
        return QuickInstallSummarizer(
            game,
            self._state.get_mod_manager(),
            ArchiveService(self._state.get_archive_registry()),
            self.backups,
            Platform.get_current(),
        )

    def game_executable(self) -> Path | None:
        """Executable launching the installed game, when it can be found."""
        game = self._game()
        if game is None:
            return None
        folder = self._state.get_game_path(game.sequences[-1].game)
        if folder is None:
            return None
        return self._state.get_game_manager().find_executable(game, folder)
