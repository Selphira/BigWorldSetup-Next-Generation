"""Archives the selection needs: their proof, their verification and their download.

The session lists the archive of every selected mod, reads its proof from the
registry, hashes the archives whose proof is unknown in a worker and downloads
the missing ones. Statuses come from the registry: a proof is reused only while
the file keeps the size and modification time it had when it was hashed.
Pages and the quick installation share it, without any widget.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from enum import Enum, auto
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal

from constants import WEIDU_MOD_ID
from core.ArchiveRegistry import ArchiveRecord, ArchiveSource
from core.ArchiveService import ArchiveResolution, ArchiveService
from core.ArchiveStatus import ArchiveInfo, ArchiveStatus
from core.DownloadManager import DownloadManager
from core.Mod import Mod
from core.Platform import current_platform
from core.SequentialJobWorker import SequentialJobWorker
from core.StateManager import StateManager

if TYPE_CHECKING:
    from core.AppServices import AppServices

logger = logging.getLogger(__name__)

# Statuses of an archive being downloaded or hashed
ACTIVE_STATUSES = (ArchiveStatus.DOWNLOADING, ArchiveStatus.VERIFYING)

# Statuses of an absent or failed archive, which can be downloaded again
STARTABLE_STATUSES = (ArchiveStatus.MISSING, ArchiveStatus.ERROR)

# Statuses of an archive differing from the one the catalogue describes
MISMATCH_STATUSES = (ArchiveStatus.INVALID_HASH, ArchiveStatus.INVALID_SIZE)

# Archives grouped by what the user has to do about them; no status is in two groups
ARCHIVE_CATEGORIES: dict[str, tuple[ArchiveStatus, ...]] = {
    "missing": (ArchiveStatus.MISSING,),
    "invalid": MISMATCH_STATUSES,
    "valid": (
        ArchiveStatus.VALID,
        ArchiveStatus.NO_REFERENCE,
        ArchiveStatus.MISMATCH_ACCEPTED,
    ),
    "unknown": (ArchiveStatus.UNKNOWN,),
    "manual_expected": (ArchiveStatus.MANUAL_EXPECTED,),
    "error": (ArchiveStatus.ERROR,),
    "active": ACTIVE_STATUSES,
}


def sort_by_install_order(mod_ids: set[str], install_order: dict[int, list[str]]) -> list[str]:
    """Sort mods in the order they are prepared for the installation.

    WeiDU comes first, then each mod at its first planned component across
    the sequences. Mods absent from the installation order come last, by id.
    """
    ordered_mod_ids = [WEIDU_MOD_ID] + [
        reference.partition(":")[0]
        for seq_idx in sorted(install_order)
        for reference in install_order[seq_idx]
        if reference
    ]

    # Mod ids are matched without case, as the catalogue looks them up.
    ranks: dict[str, int] = {}
    for mod_id in ordered_mod_ids:
        ranks.setdefault(mod_id.lower(), len(ranks))

    unordered_rank = len(ranks)
    return sorted(
        mod_ids, key=lambda mod_id: (ranks.get(mod_id.lower(), unordered_rank), mod_id)
    )


@dataclass(frozen=True)
class VerificationJob:
    """Archive to hash for a mod; `associate` makes it the user's manual choice."""

    mod: Mod
    path: Path
    source: ArchiveSource
    associate: bool = False


class VerificationWorker(SequentialJobWorker[VerificationJob, ArchiveResolution]):
    """Hashes archives one after another; a hash in progress always completes."""

    def __init__(
        self, jobs: dict[str, VerificationJob], service: ArchiveService, platform: str
    ):
        super().__init__(jobs)
        self._service = service
        self._platform = platform

    def _run_jobs(self) -> None:
        with self._service.deferred_saves():
            super()._run_jobs()

    def _run_job(self, job: VerificationJob) -> ArchiveResolution:
        if job.associate:
            return self._service.associate_manual(job.mod, job.path, self._platform)
        return self._service.verify(job.mod, job.path, job.source, self._platform)


class ProgressPhase(Enum):
    """Operation counted by the global progress."""

    VERIFYING = auto()
    DOWNLOADING = auto()


class DownloadSession(QObject):
    """Verifies and downloads the archives of the selected mods.

    Signals:
        status_changed: Mod id whose archive status, or its message, changed
        transfer_changed: Mod id whose download was queued, started or ended
        busy_changed: A verification or download run started or ended
        progress_started: (operations counted, ProgressPhase) of a new run
        progress_extended: Operations added to the running downloads
        progress_advanced: One more operation done
        manual_review_needed: (Mod, ArchiveResolution) of an archive chosen by the
            user that differs from the catalogue; answered by `accept_mismatch` or
            `resolve_again`
    """

    status_changed = Signal(str)
    transfer_changed = Signal(str)
    busy_changed = Signal()
    progress_started = Signal(int, object)
    progress_extended = Signal(int)
    progress_advanced = Signal()
    manual_review_needed = Signal(object, object)

    def __init__(self, state_manager: StateManager, services: AppServices) -> None:
        """
        Args:
            state_manager: Application state: selection and order
            services: Catalogue, archives and the owner of the workers
        """
        super().__init__()
        self._state = state_manager
        self._catalogue = services.mods
        self._start_thread = services.tasks.start
        self._platform = current_platform()
        self.download_path: Path | None = None

        self.archive_service = services.archives
        self.downloads = DownloadManager(follow_thread=services.tasks.follow)
        self.downloads.setParent(self)
        self.downloads.download_started.connect(self._on_download_started)
        self.downloads.download_finished.connect(self._after_download)
        self.downloads.download_canceled.connect(self._after_download)
        self.downloads.download_error.connect(self._on_download_error)
        self.downloads.all_completed.connect(self._on_all_downloads_completed)

        self.archives: dict[str, ArchiveInfo] = {}
        self.statuses: dict[str, ArchiveStatus] = {}
        self.messages: dict[str, str] = {}
        self.resolutions: dict[str, ArchiveResolution] = {}

        self.is_verifying = False
        self.is_downloading = False
        self.verification_worker: VerificationWorker | None = None
        self._pending_verifications: dict[str, VerificationJob] = {}
        self._download_after_verification = False
        self._closing = False

    # ========================================
    # State
    # ========================================

    @property
    def is_busy(self) -> bool:
        return self.is_verifying or self.is_downloading

    def status(self, mod_id: str) -> ArchiveStatus:
        return self.statuses.get(mod_id, ArchiveStatus.UNKNOWN)

    def category(self, mod_id: str) -> str | None:
        """Key of the ARCHIVE_CATEGORIES group the archive is in, if any."""
        status = self.status(mod_id)
        return next(
            (key for key, statuses in ARCHIVE_CATEGORIES.items() if status in statuses), None
        )

    def category_counts(self) -> Counter[str]:
        """Number of archives in each group of ARCHIVE_CATEGORIES."""
        return Counter(self.category(mod_id) for mod_id in self.archives)

    def manual_path(self, mod_id: str) -> Path | None:
        """Archive the user chose for a mod, if any."""
        resolution = self.resolutions.get(mod_id)
        if (
            resolution
            and resolution.record
            and resolution.record.source is ArchiveSource.MANUAL
        ):
            return resolution.record.archive_path
        return None

    def can_start_download(self, mod_id: str) -> bool:
        """Whether an absent or failed archive can be downloaded."""
        return (
            bool(self.archives[mod_id].url)
            and not self.manual_path(mod_id)
            and self.statuses.get(mod_id) in STARTABLE_STATUSES
        )

    def is_accepted(self, ignore_warnings: bool, ignore_errors: bool) -> bool:
        """Whether every archive allows the extraction, problems ignored as asked."""
        if self.is_busy:
            return False
        return all(
            self.status(mod_id).is_accepted(ignore_warnings, ignore_errors)
            for mod_id in self.archives
        )

    def downloadable_missing(self) -> list[ArchiveInfo]:
        """Missing archives that have a download address."""
        return [
            archive_info
            for mod_id, archive_info in self.archives.items()
            if archive_info.url
            and self.statuses.get(mod_id, ArchiveStatus.MISSING) == ArchiveStatus.MISSING
        ]

    # ========================================
    # Archives of the selection
    # ========================================

    def load(self, download_path: Path) -> None:
        """List the archive of every selected mod, including manual ones.

        A mod provided by another one needs that mod's archive, which is then
        listed even when none of the provider's components is selected. Statuses
        are read from the registry, without hashing.
        """
        self.download_path = download_path
        self.downloads.set_download_path(download_path)
        self.archives.clear()

        selected = self._state.get_selected_components()
        if not selected:
            logger.warning("No components selected")
            return

        selected_mod_ids = {reference.partition(":")[0] for reference in selected if reference}
        archive_owners = self._archive_owners(
            sort_by_install_order(selected_mod_ids, self._state.get_install_order())
        )
        self._forget_removed_archives({mod.id for mod in archive_owners})

        for mod in archive_owners:
            self.archives[mod.id] = ArchiveInfo.from_mod(mod, self._platform)
            if self.statuses.get(mod.id) not in ACTIVE_STATUSES:
                self._resolve(mod)

        unknown_count = sum(
            1 for status in self.statuses.values() if status is ArchiveStatus.UNKNOWN
        )
        logger.info(
            "Archives loaded: %d total, %d need verification", len(self.archives), unknown_count
        )

    def _archive_owners(self, mod_ids: list[str]) -> list[Mod]:
        """Mods whose archives the selection needs; a provider takes the place of the
        first mod that needs its archive."""
        owners: dict[str, Mod] = {}
        for mod_id in mod_ids:
            mod = self._catalogue.get_mod_by_id(mod_id)
            owner = mod.archive_owner(self._catalogue) if mod else None
            if owner is not None:
                owners[owner.id] = owner
        return list(owners.values())

    def _forget_removed_archives(self, current_mod_ids: set[str]) -> None:
        """Drop the statuses of mods that are no longer selected."""
        for mod_id in set(self.statuses) - current_mod_ids:
            self.statuses.pop(mod_id, None)
            self.messages.pop(mod_id, None)
            self.resolutions.pop(mod_id, None)

    def _resolve(self, mod: Mod) -> ArchiveResolution:
        """Read the registry proof of a mod archive without hashing it, nor notifying."""
        resolution = self.archive_service.resolve(mod, self.download_path, self._platform)
        self.resolutions[mod.id] = resolution
        self.statuses[mod.id] = resolution.status
        self.messages.pop(mod.id, None)
        return resolution

    def _set_status(self, mod_id: str, status: ArchiveStatus, message: str = "") -> None:
        self.statuses[mod_id] = status
        self.messages[mod_id] = message
        self.status_changed.emit(mod_id)

    # ========================================
    # Verification
    # ========================================

    def verify(self, mod_ids: list[str], then_download: bool = False) -> None:
        """Hash the archives of these mods in the background.

        Requests made while a worker runs are queued and handled once it ends.
        """
        jobs = {}
        for mod_id in mod_ids:
            mod = self._catalogue.get_mod_by_id(mod_id)
            job = self._verification_job(mod, self._resolve(mod)) if mod else None
            if job is not None:
                jobs[mod_id] = job
        self._queue_verifications(jobs, then_download)

    def associate_manual(self, mod_id: str, archive_path: Path) -> None:
        """Make an archive the user's choice for a mod, once hashed."""
        mod = self._catalogue.get_mod_by_id(mod_id)
        if mod is None:
            return
        job = VerificationJob(mod, archive_path, ArchiveSource.MANUAL, associate=True)
        self._queue_verifications({mod_id: job}, then_download=False)

    def accept_mismatch(self, mod: Mod, record: ArchiveRecord) -> None:
        """Accept an archive whose size or hash differs from the catalogue."""
        accepted = self.archive_service.accept_mismatch(mod, record, self._platform)
        self.resolutions[mod.id] = accepted
        self._set_status(mod.id, accepted.status)

    def resolve_again(self, mod: Mod) -> None:
        """Show again the proof the registry holds, after a refused manual archive."""
        self._set_status(mod.id, self._resolve(mod).status)

    def remove_manual(self, mod: Mod) -> None:
        """Forget the archive the user chose for a mod."""
        self.archive_service.remove_manual(mod.id)
        self.resolve_again(mod)

    def _verification_job(
        self, mod: Mod, resolution: ArchiveResolution
    ) -> VerificationJob | None:
        """Job hashing the resolved archive; without one on disk, its status tells why."""
        if resolution.path is None:
            self._set_status(mod.id, resolution.status)
            return None
        source = (
            resolution.record.source
            if resolution.record is not None
            else ArchiveSource.DOWNLOAD
        )
        return VerificationJob(mod, resolution.path, source)

    def _queue_verifications(
        self, jobs: dict[str, VerificationJob], then_download: bool
    ) -> None:
        self._download_after_verification |= then_download
        self._pending_verifications.update(jobs)
        if self.verification_worker is None:
            self._start_pending_verifications()

    def _start_pending_verifications(self) -> None:
        if not self._pending_verifications:
            return

        jobs, self._pending_verifications = self._pending_verifications, {}
        self.is_verifying = True
        self.busy_changed.emit()

        # While downloading, the progress counts downloads and their hashes follow.
        if not self.is_downloading:
            self.progress_started.emit(len(jobs), ProgressPhase.VERIFYING)

        self.verification_worker = VerificationWorker(
            jobs, self.archive_service, self._platform
        )
        self.verification_worker.job_started.connect(self._on_verification_started)
        self.verification_worker.job_completed.connect(self._on_verification_completed)
        self.verification_worker.job_failed.connect(self._on_verification_error)
        self.verification_worker.all_completed.connect(self._on_verifications_completed)
        self._start_thread(self.verification_worker)

    def _on_verification_started(self, mod_id: str, _job: VerificationJob) -> None:
        self._set_status(mod_id, ArchiveStatus.VERIFYING)
        logger.debug(f"Started verification for {mod_id}")

    def _on_verification_completed(self, mod_id: str, resolution: ArchiveResolution) -> None:
        """Record the proof of an archive, asking for review when a manual one differs."""
        if not self.is_downloading:
            self.progress_advanced.emit()

        worker = self.verification_worker
        job = worker.jobs.get(mod_id) if worker else None
        if job is not None and job.associate and not resolution.status.is_usable:
            self.manual_review_needed.emit(job.mod, resolution)
            return

        self.resolutions[mod_id] = resolution
        self._set_status(mod_id, resolution.status)
        logger.debug("Completed verification for %s: %s", mod_id, resolution.status)

    def _on_verification_error(self, mod_id: str, error_message: str) -> None:
        self._set_status(mod_id, ArchiveStatus.ERROR, error_message)
        logger.error(f"Verification error for {mod_id}: {error_message}")

    def _on_verifications_completed(self) -> None:
        """Start queued verifications, then the downloads they were preparing."""
        self.is_verifying = False
        self.verification_worker = None

        if self._closing:
            return

        if self._pending_verifications:
            self._start_pending_verifications()
            return

        if self._download_after_verification:
            self._download_after_verification = False
            logger.info("Verification completed, starting downloads")
            self._start_downloads()
            return
        self.busy_changed.emit()

    # ========================================
    # Downloads
    # ========================================

    def download_all_missing(self) -> None:
        """Download every missing archive, once the unknown ones are verified."""
        if self.is_busy:
            return

        to_verify = [
            mod_id for mod_id in self.archives if self.status(mod_id) == ArchiveStatus.UNKNOWN
        ]
        if to_verify:
            self.verify(to_verify, then_download=True)
            return

        self._start_downloads_from_list(self.downloadable_missing())

    def download(self, mod_id: str) -> None:
        """Download a single archive, alongside the downloads already running."""
        if mod_id not in self.archives or not self.archives[mod_id].url:
            return

        self._start_downloads_from_list([self.archives[mod_id]])

    def cancel_download(self, mod_id: str) -> None:
        """Cancel a queued or active download; the status is read again once it has stopped."""
        self.downloads.cancel_download(mod_id)

    def cancel_all(self) -> None:
        """Cancel every queued and running download, and the one awaiting verification."""
        self._download_after_verification = False
        self.downloads.cancel_all()
        # Queued downloads are dropped silently: they can be started again.
        for mod_id in self.archives:
            self.transfer_changed.emit(mod_id)

    def _start_downloads(self) -> None:
        to_download = self.downloadable_missing()
        if not to_download:
            self.busy_changed.emit()
            return

        self._start_downloads_from_list(to_download)

    def _start_downloads_from_list(self, archives: list[ArchiveInfo]) -> None:
        """Queue downloads; those started during a run extend its progress."""
        archives = [
            archive_info
            for archive_info in archives
            if not self.downloads.is_pending(archive_info.mod_id)
        ]
        if not archives:
            return

        if self.is_downloading:
            self.progress_extended.emit(len(archives))
        else:
            self.is_downloading = True
            self.progress_started.emit(len(archives), ProgressPhase.DOWNLOADING)
        self.busy_changed.emit()

        for archive_info in archives:
            self.downloads.add_to_queue(archive_info)
            self.transfer_changed.emit(archive_info.mod_id)

        logger.info(f"Downloads queued: {len(archives)}")

    def _on_download_started(self, mod_id: str) -> None:
        self._set_status(mod_id, ArchiveStatus.DOWNLOADING)

    def _after_download(self, mod_id: str) -> None:
        """Verify what is now on disk, whether the download finished or was cancelled."""
        logger.info(f"Download ended: {mod_id}")
        if mod_id in self.archives:
            self.transfer_changed.emit(mod_id)
            self.verify([mod_id])

        self.progress_advanced.emit()

    def _on_download_error(self, mod_id: str, error_message: str) -> None:
        """Record the failure; a previous archive kept on disk is verified again."""
        logger.error(f"Download error for {mod_id}: {error_message}")
        mod = self._catalogue.get_mod_by_id(mod_id)
        resolution = self._resolve(mod) if mod else None
        self._set_status(mod_id, ArchiveStatus.ERROR, error_message)

        if resolution is not None and resolution.path:
            self._queue_verifications(
                {mod_id: self._verification_job(mod, resolution)}, then_download=False
            )

        self.progress_advanced.emit()

    def _on_all_downloads_completed(self) -> None:
        """Every download ended; the result waits for their hashes."""
        self.is_downloading = False
        self.busy_changed.emit()

    # ========================================
    # Shutdown
    # ========================================

    def shutdown(self) -> None:
        """Cancel the verifications not started and every queued or active download."""
        self._closing = True
        self._pending_verifications.clear()
        if self.verification_worker:
            self.verification_worker.cancel()
        self.downloads.cancel_all()

    def cancel_shutdown(self) -> None:
        self._closing = False
