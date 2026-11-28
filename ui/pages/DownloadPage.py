from dataclasses import dataclass
import html
import logging
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QCursor, QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
)

from constants import (
    COLOR_ERROR,
    COLOR_STATUS_COMPLETE,
    COLOR_STATUS_NONE,
    COLOR_WARNING,
    MARGIN_STANDARD,
    ROLE_TRANSFER,
    SPACING_LARGE,
    SPACING_MEDIUM,
    SPACING_SMALL,
    STATUS_COLUMN_WIDTH,
    TRANSFER_COLUMN_WIDTH,
)
from core.ArchiveRegistry import ArchiveRecord, ArchiveSource
from core.ArchiveService import ArchiveResolution, ArchiveService
from core.DownloadManager import (
    ArchiveInfo,
    ArchiveStatus,
    DownloadManager,
    DownloadProgress,
    HashAlgorithm,
)
from core.File import format_size
from core.Mod import Mod
from core.Platform import Platform
from core.StateManager import StateManager
from core.TranslationManager import tr
from ui.pages.BasePage import BasePage
from ui.widgets.ArchiveDialogs import confirm_archive_mismatch, select_archive_file
from ui.widgets.ArchiveTransferDelegate import (
    ArchiveTransferDelegate,
    TransferDisplay,
    TransferState,
)
from ui.widgets.HoverTableWidget import HoverTableWidget
from ui.widgets.RankTableItem import RankTableItem
from ui.widgets.SizeTableItem import SizeTableItem

logger = logging.getLogger(__name__)

# ============================================================================
# Constants
# ============================================================================

# Table columns
COL_ORDER = 0
COL_MOD_NAME = 1
COL_FILENAME = 2
COL_SIZE = 3
COL_STATUS = 4
COL_TRANSFER = 5
COLUMN_COUNT = 6


# ============================================================================
# Verification Worker Thread
# ============================================================================


@dataclass(frozen=True)
class VerificationJob:
    """Archive to hash for a mod; `associate` makes it the user's manual choice."""

    mod: Mod
    path: Path
    source: ArchiveSource
    associate: bool = False


class VerificationWorker(QThread):
    """Worker thread hashing archives without blocking UI.

    Cancelling takes effect between two archives: a hash in progress is
    completed so that no partial proof is ever recorded.
    """

    verification_started = Signal(str)  # mod_id
    verification_completed = Signal(str, object)  # mod_id, ArchiveResolution
    all_completed = Signal(dict)  # {mod_id: ArchiveResolution}
    error_occurred = Signal(str, str)  # mod_id, error_message

    def __init__(
        self, jobs: dict[str, VerificationJob], service: ArchiveService, platform: str
    ):
        super().__init__()
        self.jobs = jobs
        self.service = service
        self.platform = platform
        self._is_cancelled = False
        self.results: dict[str, ArchiveResolution] = {}

    def run(self):
        """Run verification process."""
        try:
            for mod_id, job in self.jobs.items():
                if self._is_cancelled:
                    break

                try:
                    self.verification_started.emit(mod_id)
                    resolution = self._run_job(job)
                    self.results[mod_id] = resolution
                    self.verification_completed.emit(mod_id, resolution)
                except Exception as e:
                    logger.error(f"Error verifying {mod_id}: {e}")
                    self.error_occurred.emit(mod_id, str(e))

            self.all_completed.emit(self.results)
        except Exception as e:
            logger.error(f"Critical error in verification thread: {e}")
            self.all_completed.emit(self.results)

    def _run_job(self, job: VerificationJob) -> ArchiveResolution:
        if job.associate:
            return self.service.associate_manual(job.mod, job.path, self.platform)
        return self.service.verify(job.mod, job.path, job.source, self.platform)

    def cancel(self):
        """Cancel verification process."""
        self._is_cancelled = True


# ============================================================================
# Download Page
# ============================================================================


class DownloadPage(BasePage):
    """Page for managing mod archive downloads.

    Statuses come from the archive registry: a proof is reused only while the
    file keeps the size and modification time it had when it was hashed, and
    every hash runs in a `VerificationWorker`.
    """

    STATUS_COLORS = {
        ArchiveStatus.VALID: QColor(COLOR_STATUS_COMPLETE),
        ArchiveStatus.NO_REFERENCE: QColor(COLOR_STATUS_COMPLETE),
        ArchiveStatus.MISMATCH_ACCEPTED: QColor(COLOR_WARNING),
        ArchiveStatus.INVALID_HASH: QColor(COLOR_WARNING),
        ArchiveStatus.INVALID_SIZE: QColor(COLOR_WARNING),
        ArchiveStatus.MISSING: QColor(COLOR_STATUS_NONE),
        ArchiveStatus.MANUAL_EXPECTED: QColor(COLOR_ERROR),
        ArchiveStatus.UNKNOWN: QColor(COLOR_STATUS_NONE),
        ArchiveStatus.DOWNLOADING: QColor(COLOR_WARNING),
        ArchiveStatus.VERIFYING: QColor(COLOR_WARNING),
        ArchiveStatus.ERROR: QColor(COLOR_ERROR),
    }
    MISMATCH_STATUSES = (ArchiveStatus.INVALID_HASH, ArchiveStatus.INVALID_SIZE)
    SUMMARY_ERROR_STATUSES = (
        ArchiveStatus.ERROR,
        ArchiveStatus.MISSING,
        ArchiveStatus.MANUAL_EXPECTED,
    )
    ACTIVE_STATUSES = (ArchiveStatus.DOWNLOADING, ArchiveStatus.VERIFYING)
    # Statuses of an absent or failed archive, offered a start button
    STARTABLE_STATUSES = (ArchiveStatus.MISSING, ArchiveStatus.ERROR)
    # Statuses shown by each entry of the filter; None shows every row
    FILTER_STATUSES: dict[str, tuple[ArchiveStatus, ...] | None] = {
        "all": None,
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
    # Counters of the summary line, each opening the filter of the same key
    SUMMARY_COLORS: dict[str, str] = {
        "valid": COLOR_STATUS_COMPLETE,
        "invalid": COLOR_WARNING,
        "missing": COLOR_STATUS_NONE,
        "manual_expected": COLOR_ERROR,
        "error": COLOR_ERROR,
        "unknown": COLOR_STATUS_NONE,
    }

    def __init__(self, state_manager: StateManager):
        super().__init__(state_manager)

        self._mod_manager = self.state_manager.get_mod_manager()
        self._download_path: Path | None = None
        self._platform = Platform.get_current()

        # Core components
        self._archive_service = ArchiveService(self.state_manager.get_archive_registry())
        self._download_manager = DownloadManager()
        self._download_manager.setParent(self)

        # Archive tracking
        self._archives: dict[str, ArchiveInfo] = {}
        self._archive_status: dict[str, ArchiveStatus] = {}
        self._archive_resolutions: dict[str, ArchiveResolution] = {}

        # Operation tracking
        self._is_verifying = False
        self._is_downloading = False
        self._verification_worker: VerificationWorker | None = None
        self._pending_verifications: dict[str, VerificationJob] = {}
        self._download_after_verification = False

        # UI components
        self._archive_table: HoverTableWidget | None = None
        self._transfer_delegate: ArchiveTransferDelegate | None = None
        self._filter_combo: QComboBox | None = None
        self._btn_download_all: QPushButton | None = None
        self._btn_cancel_all: QPushButton | None = None
        self._btn_open_folder: QPushButton | None = None
        self._chk_ignore_warnings: QCheckBox | None = None
        self._chk_ignore_errors: QCheckBox | None = None

        self._connect_signals()
        self._create_widgets()
        self._create_additional_buttons()

        # Update timer for download progress
        self._update_timer = QTimer()
        self._update_timer.setInterval(100)
        self._update_timer.timeout.connect(self._update_active_downloads)

        logger.info("DownloadPage initialized")

    def _create_widgets(self) -> None:
        """Create page UI layout."""
        layout = QVBoxLayout(self)
        layout.setSpacing(SPACING_LARGE)
        layout.setContentsMargins(
            MARGIN_STANDARD, MARGIN_STANDARD, MARGIN_STANDARD, MARGIN_STANDARD
        )

        layout.addWidget(self._create_archive_table_panel(), stretch=1)

        # The summary takes the place of the global progress once the page is idle.
        self._global_progress = QProgressBar()
        layout.addWidget(self._global_progress)

        self._summary_label = QLabel()
        self._summary_label.setTextFormat(Qt.TextFormat.RichText)
        self._summary_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse
        )
        self._summary_label.setMinimumHeight(self._global_progress.sizeHint().height())
        self._summary_label.linkActivated.connect(self._show_filter)
        layout.addWidget(self._summary_label)

        self._update_footer()

    def _create_archive_table_panel(self) -> QFrame:
        """Create archive table panel with its options and filter."""
        panel = QFrame()
        panel.setFrameShape(QFrame.Shape.StyledPanel)

        layout = QVBoxLayout(panel)
        layout.setSpacing(SPACING_SMALL)
        layout.setContentsMargins(0, 0, 0, 0)

        layout.addLayout(self._create_table_header())

        self._archive_table = self._create_archive_table()
        layout.addWidget(self._archive_table)

        return panel

    def _create_table_header(self) -> QHBoxLayout:
        """Create the title, the ignore options and the status filter."""
        header_layout = QHBoxLayout()
        header_layout.setSpacing(SPACING_SMALL)
        header_layout.setContentsMargins(0, 0, 0, 0)

        self._archives_title = self._create_section_title()
        header_layout.addWidget(self._archives_title)
        header_layout.addStretch()

        filter_label = QLabel(tr("page.download.filter_label"))
        header_layout.addWidget(filter_label)

        self._filter_combo = QComboBox()
        self._filter_combo.currentIndexChanged.connect(self._refresh_archive_table)
        header_layout.addWidget(self._filter_combo)

        header_layout.addSpacing(SPACING_MEDIUM)

        self._chk_ignore_warnings = QCheckBox()
        self._chk_ignore_warnings.stateChanged.connect(self._on_ignore_settings_changed)
        header_layout.addWidget(self._chk_ignore_warnings)

        self._chk_ignore_errors = QCheckBox()
        self._chk_ignore_errors.stateChanged.connect(self._on_ignore_settings_changed)
        header_layout.addWidget(self._chk_ignore_errors)

        return header_layout

    def _create_archive_table(self) -> HoverTableWidget:
        """Create the archive table, whose last column follows each download."""
        table = HoverTableWidget()
        table.setColumnCount(COLUMN_COUNT)
        table.setHorizontalHeaderLabels(self._column_labels())

        # Column resize modes
        header = table.horizontalHeader()
        header.setSectionResizeMode(COL_ORDER, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(COL_MOD_NAME, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(COL_FILENAME, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(COL_SIZE, QHeaderView.ResizeMode.ResizeToContents)
        # Long statuses are elided: their tooltip explains them, and the space
        # goes to the mod and file names.
        header.setSectionResizeMode(COL_STATUS, QHeaderView.ResizeMode.Interactive)
        table.setColumnWidth(COL_STATUS, STATUS_COLUMN_WIDTH)
        header.setSectionResizeMode(COL_TRANSFER, QHeaderView.ResizeMode.Fixed)
        table.setColumnWidth(COL_TRANSFER, TRANSFER_COLUMN_WIDTH)

        # Make columns sortable
        header.setSortIndicatorShown(True)
        header.setSectionsClickable(True)

        # Status column not sortable
        table.horizontalHeaderItem(COL_STATUS).setData(
            Qt.ItemDataRole.UserRole,
            False,  # Not sortable
        )

        self._transfer_delegate = ArchiveTransferDelegate(table)
        self._transfer_delegate.start_requested.connect(self._on_start_requested)
        self._transfer_delegate.cancel_requested.connect(self._on_cancel_requested)
        table.setItemDelegateForColumn(COL_TRANSFER, self._transfer_delegate)

        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.customContextMenuRequested.connect(self._show_context_menu)

        return table

    @staticmethod
    def _column_labels() -> list[str]:
        return [
            tr("page.download.col_order"),
            tr("page.download.col_mod_name"),
            tr("page.download.col_filename"),
            tr("page.download.col_size"),
            tr("page.download.col_status"),
            tr("page.download.col_transfer"),
        ]

    def _create_additional_buttons(self):
        """Create action buttons bar."""
        self._btn_download_all = self._create_action_button(self._download_all_missing)
        self._btn_cancel_all = self._create_action_button(
            self._cancel_all_downloads, enabled=False
        )
        self._btn_open_folder = self._create_action_button(self._open_download_folder)

    def _connect_signals(self) -> None:
        """Connect download manager signals."""
        self._download_manager.download_started.connect(self._on_download_started)
        self._download_manager.download_progress.connect(self._on_download_progress)
        self._download_manager.download_finished.connect(self._on_download_finished)
        self._download_manager.download_canceled.connect(self._on_download_canceled)
        self._download_manager.download_error.connect(self._on_download_error)
        self._download_manager.all_completed.connect(self._on_all_downloads_completed)

    # ========================================
    # Archive Loading
    # ========================================

    def _load_archives(self) -> None:
        """List the archive of every selected mod, including manual ones.

        A mod provided by another one needs that mod's archive, which is then
        listed even when none of the provider's components is selected.
        """
        self._archives.clear()

        selected = self.state_manager.get_selected_components()
        if not selected:
            logger.warning("No components selected")
            return

        selected_mod_ids = {reference.partition(":")[0] for reference in selected if reference}
        archive_owners = self._archive_owners(
            self.state_manager.sort_by_install_order(selected_mod_ids)
        )
        self._forget_removed_archives({mod.id for mod in archive_owners})

        for mod in archive_owners:
            self._archives[mod.id] = self._get_archive_info_from_mod(mod)
            if self._archive_status.get(mod.id) not in self.ACTIVE_STATUSES:
                self._resolve_archive(mod)

        self._refresh_archive_table()
        self._archive_table.sortItems(COL_ORDER, Qt.SortOrder.AscendingOrder)
        self._update_navigation_buttons()

        unknown_count = sum(
            1 for status in self._archive_status.values() if status is ArchiveStatus.UNKNOWN
        )
        logger.info(
            "Archives loaded: %d total, %d need verification",
            len(self._archives),
            unknown_count,
        )

    def _archive_owners(self, mod_ids: list[str]) -> list[Mod]:
        """Return the mods whose archives the selection needs, providers included.

        A provider takes the place of the first mod that needs its archive.
        """
        owners: dict[str, Mod] = {}
        for mod_id in mod_ids:
            mod = self._mod_manager.get_mod_by_id(mod_id)
            if not mod:
                continue
            if mod.provided_by:
                provider = self._mod_manager.get_mod_by_id(mod.provided_by)
                if provider is None:
                    logger.error("Provider %s of %s not in catalogue", mod.provided_by, mod.id)
                    continue
                mod = provider
            owners[mod.id] = mod
        return list(owners.values())

    @staticmethod
    def _get_archive_info_from_mod(mod: Mod) -> ArchiveInfo:
        """Describe the archive expected for a mod, downloadable or not.

        A mod without automatic download is still listed: its archive is then
        expected from the user.
        """
        mod_file = mod.get_file_for_platform(Platform.get_current()) if mod.has_file() else None
        if mod_file is None:
            return ArchiveInfo(mod_id=mod.id, filename=None, url=None, expected_hash="")

        return ArchiveInfo(
            mod_id=mod.id,
            filename=mod_file.filename,
            url=mod_file.download if mod_file.has_download_url() else None,
            expected_hash=mod_file.sha256 or "",
            hash_algorithm=HashAlgorithm.SHA256,
            file_size=mod_file.size,
        )

    def _resolve_archive(self, mod: Mod) -> ArchiveResolution:
        """Read the registry proof of a mod archive without hashing it."""
        resolution = self._archive_service.resolve(mod, self._download_path, self._platform)
        self._archive_resolutions[mod.id] = resolution
        self._archive_status[mod.id] = resolution.status
        return resolution

    def _manual_path(self, mod_id: str) -> Path | None:
        resolution = self._archive_resolutions.get(mod_id)
        if (
            resolution
            and resolution.record
            and resolution.record.source is ArchiveSource.MANUAL
        ):
            return resolution.record.archive_path
        return None

    def _displayed_filename(self, mod_id: str) -> str:
        manual_path = self._manual_path(mod_id)
        if manual_path:
            return manual_path.name
        return self._archives[mod_id].filename or "—"

    def _displayed_size(self, mod_id: str) -> int:
        """Size of the associated archive, or the size the catalogue expects."""
        resolution = self._archive_resolutions.get(mod_id)
        if self._manual_path(mod_id) and resolution.record.size:
            return resolution.record.size
        return self._archives[mod_id].file_size

    def _refresh_archive_table(self) -> None:
        """Refresh the archive table display."""
        if not self._archive_table:
            return

        # Disable sorting during update
        self._archive_table.setSortingEnabled(False)
        self._archive_table.setRowCount(0)

        filter_key = self._filter_combo.currentData() if self._filter_combo else None
        shown_statuses = self.FILTER_STATUSES.get(filter_key)

        row = 0
        for rank, mod_id in enumerate(self._archives, 1):
            status = self._archive_status.get(mod_id, ArchiveStatus.UNKNOWN)

            if shown_statuses is not None and status not in shown_statuses:
                continue

            self._archive_table.insertRow(row)

            mod = self._mod_manager.get_mod_by_id(mod_id)
            mod_name = mod.name if mod else mod_id

            # Column 0: Download rank (default sort)
            self._archive_table.setItem(row, COL_ORDER, RankTableItem(rank))

            # Column 1: Mod name (sortable)
            name_item = QTableWidgetItem(mod_name)
            name_item.setData(Qt.ItemDataRole.UserRole, mod_id)
            self._archive_table.setItem(row, COL_MOD_NAME, name_item)

            # Columns 2 and 3: Filename and size, both following a manual archive
            self._archive_table.setItem(row, COL_FILENAME, QTableWidgetItem())
            self._archive_table.setItem(row, COL_SIZE, SizeTableItem())

            # Column 4: Status (not sortable, displayed with color)
            self._archive_table.setItem(row, COL_STATUS, QTableWidgetItem())

            # Column 5: Start button or download progress, painted by its delegate
            self._archive_table.setItem(row, COL_TRANSFER, QTableWidgetItem())

            row += 1

        self._archive_table.setSortingEnabled(True)

        for mod_id in self._archives:
            self._update_archive_status(
                mod_id, self._archive_status.get(mod_id, ArchiveStatus.UNKNOWN)
            )
        self._refresh_summary()

    def _update_archive_status(
        self, mod_id: str, status: ArchiveStatus, message: str = ""
    ) -> None:
        """Update status of a specific archive in the table.

        Args:
            mod_id: ID of the mod to update
            status: New status
            message: Error detail shown in the tooltip
        """
        self._archive_status[mod_id] = status
        self._refresh_summary()

        row = self._find_row(mod_id)
        if row is None or mod_id not in self._archives:
            return

        self._show_archive_file(row, mod_id)
        self._refresh_transfer_cell(mod_id)

        status_item = self._archive_table.item(row, COL_STATUS)
        if not status_item:
            return

        status_item.setText(tr(f"page.download.status.{status.value}"))
        status_item.setForeground(self.STATUS_COLORS.get(status, QColor(COLOR_STATUS_NONE)))
        status_item.setToolTip(self._status_tooltip(status, message))

    def _show_archive_file(self, row: int, mod_id: str) -> None:
        """Show the name and size of the archive, which a manual one replaces."""
        filename_item = self._archive_table.item(row, COL_FILENAME)
        if filename_item:
            filename_item.setText(self._displayed_filename(mod_id))

        size_item = self._archive_table.item(row, COL_SIZE)
        if isinstance(size_item, SizeTableItem):
            size_item.set_size(self._displayed_size(mod_id))

    @staticmethod
    def _status_tooltip(status: ArchiveStatus, message: str) -> str:
        if status == ArchiveStatus.ERROR:
            return tr("page.download.error_download_failed", message=message)
        if status in DownloadPage.MISMATCH_STATUSES:
            return tr("page.download.warning_invalid_meta")
        if status == ArchiveStatus.MANUAL_EXPECTED:
            return tr("page.download.manual_expected_tooltip")
        if status == ArchiveStatus.NO_REFERENCE:
            return tr("page.download.no_reference_tooltip")
        if status == ArchiveStatus.MISMATCH_ACCEPTED:
            return tr("page.download.mismatch_accepted_tooltip")
        return ""

    # ========================================
    # Transfer Column
    # ========================================

    def _refresh_transfer_cell(self, mod_id: str) -> None:
        """Show the start button, the queue or the progress of an archive."""
        row = self._find_row(mod_id)
        item = self._archive_table.item(row, COL_TRANSFER) if row is not None else None
        if item is None:
            return

        display = self._transfer_display(mod_id)
        item.setData(ROLE_TRANSFER, display)
        item.setToolTip(self._transfer_tooltip(display))

    def _transfer_display(self, mod_id: str) -> TransferDisplay:
        progress = self._download_manager.get_progress(mod_id)
        if progress is not None:
            return TransferDisplay(
                TransferState.DOWNLOADING,
                int(progress.progress_percent),
                self._progress_text(progress),
            )
        if self._download_manager.is_queued(mod_id):
            return TransferDisplay(
                TransferState.QUEUED, text=tr("page.download.transfer_queued")
            )
        if self._can_start_download(mod_id):
            return TransferDisplay(TransferState.STARTABLE)
        return TransferDisplay()

    def _can_start_download(self, mod_id: str) -> bool:
        """Whether an absent or failed archive can be downloaded from its row."""
        return (
            bool(self._archives[mod_id].url)
            and not self._manual_path(mod_id)
            and self._archive_status.get(mod_id) in self.STARTABLE_STATUSES
        )

    @staticmethod
    def _transfer_tooltip(display: TransferDisplay) -> str:
        if display.state is TransferState.STARTABLE:
            return tr("page.download.context.download")
        if display.can_cancel:
            return tr("page.download.btn_cancel")
        return ""

    def _progress_text(self, progress: DownloadProgress) -> str:
        return tr(
            "page.download.transfer_progress",
            percent=int(progress.progress_percent),
            speed=self._format_speed(progress.speed_bps),
            time=self._format_time(progress.time_remaining_seconds),
        )

    @staticmethod
    def _format_speed(speed_bps: float) -> str:
        """Format download speed for display."""
        if speed_bps <= 0:
            return "-- MB/s"
        return f"{format_size(int(speed_bps))}/s"

    @staticmethod
    def _format_time(seconds: float) -> str:
        """Format time duration for display."""
        if seconds <= 0:
            return "--"

        minutes, secs = divmod(int(seconds), 60)
        hours, minutes = divmod(minutes, 60)

        if hours > 0:
            return f"{hours}h {minutes}m"
        if minutes > 0:
            return f"{minutes}m {secs}s"
        return f"{secs}s"

    def _on_start_requested(self, row: int) -> None:
        mod_id = self._selected_mod_id(self._archive_table.item(row, COL_MOD_NAME))
        if mod_id and self._can_start_download(mod_id):
            self._start_single_download(mod_id)

    def _on_cancel_requested(self, row: int) -> None:
        mod_id = self._selected_mod_id(self._archive_table.item(row, COL_MOD_NAME))
        if mod_id:
            self._cancel_download(mod_id)

    def _scroll_to_archive(self, mod_id: str) -> None:
        """Keep the row being downloaded visible so the user can follow the run."""
        row = self._find_row(mod_id)
        if row is not None:
            self._archive_table.scrollToItem(self._archive_table.item(row, COL_MOD_NAME))

    def _find_row(self, mod_id: str) -> int | None:
        if not self._archive_table:
            return None
        for row in range(self._archive_table.rowCount()):
            item = self._archive_table.item(row, COL_MOD_NAME)
            if item and item.data(Qt.ItemDataRole.UserRole) == mod_id:
                return row
        return None

    def _selected_mod_id(self, item: QTableWidgetItem | None) -> str | None:
        if item is None:
            return None
        mod_id_item = self._archive_table.item(item.row(), COL_MOD_NAME)
        mod_id = mod_id_item.data(Qt.ItemDataRole.UserRole) if mod_id_item else None
        return mod_id if mod_id in self._archives else None

    # ========================================
    # Verification Management
    # ========================================

    def _verify_archives(self, mod_ids: list[str], then_download: bool = False) -> None:
        """Hash the archives of these mods in the background.

        Requests made while a worker runs are queued and handled once it ends.
        """
        jobs = {}
        for mod_id in mod_ids:
            job = self._verification_job(mod_id)
            if job is not None:
                jobs[mod_id] = job
        self._queue_verifications(jobs, then_download)

    def _verification_job(self, mod_id: str) -> VerificationJob | None:
        mod = self._mod_manager.get_mod_by_id(mod_id)
        if mod is None:
            return None
        resolution = self._resolve_archive(mod)
        if resolution.path is None:
            self._update_archive_status(mod_id, resolution.status)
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
        if self._verification_worker is None:
            self._start_pending_verifications()

    def _start_pending_verifications(self) -> None:
        if not self._pending_verifications:
            return

        jobs, self._pending_verifications = self._pending_verifications, {}
        self._is_verifying = True
        self._update_navigation_buttons()
        self._update_footer()

        # While downloading, the bar counts downloads and their hashes follow.
        if not self._is_downloading:
            self._global_progress.setMaximum(len(jobs))
            self._global_progress.setValue(0)
            self._global_progress.setFormat(tr("page.download.verifying_progress"))

        self._verification_worker = VerificationWorker(
            jobs, self._archive_service, self._platform
        )
        self._verification_worker.verification_started.connect(self._on_verification_started)
        self._verification_worker.verification_completed.connect(
            self._on_verification_completed
        )
        self._verification_worker.all_completed.connect(self._on_verifications_completed)
        self._verification_worker.error_occurred.connect(self._on_verification_error)

        self.start_task(self._verification_worker)

    def _on_verification_started(self, mod_id: str) -> None:
        """Handle verification start for a mod."""
        self._update_archive_status(mod_id, ArchiveStatus.VERIFYING)
        logger.debug(f"Started verification for {mod_id}")

    def _on_verification_completed(self, mod_id: str, resolution: ArchiveResolution) -> None:
        """Show the proof of an archive, asking for review when it differs."""
        if not self._is_downloading:
            self._global_progress.setValue(self._global_progress.value() + 1)

        job = self._verification_worker.jobs.get(mod_id) if self._verification_worker else None
        if job is not None and job.associate and not resolution.status.is_usable:
            self._review_manual_archive(job.mod, resolution)
            return

        self._archive_resolutions[mod_id] = resolution
        self._update_archive_status(mod_id, resolution.status)
        logger.debug("Completed verification for %s: %s", mod_id, resolution.status)

    def _on_verification_error(self, mod_id: str, error_message: str) -> None:
        """Handle verification error."""
        self._update_archive_status(mod_id, ArchiveStatus.ERROR, error_message)
        logger.error(f"Verification error for {mod_id}: {error_message}")

    def _on_verifications_completed(self, results: dict) -> None:
        """Start queued verifications, then the downloads they were preparing."""
        self._is_verifying = False
        self._verification_worker = None

        if self._closing:
            return

        if self._pending_verifications:
            self._start_pending_verifications()
            return

        self._update_navigation_buttons()
        if self._download_after_verification:
            self._download_after_verification = False
            logger.info("Verification completed, starting downloads")
            self._start_downloads()
            return
        self._update_footer()

    # ========================================
    # Manual Archives
    # ========================================

    def _associate_manual_archive(self, mod_id: str) -> None:
        """Let the user pick the archive of a mod; it is hashed before use."""
        mod = self._mod_manager.get_mod_by_id(mod_id)
        if mod is None:
            return

        archive_path = select_archive_file(self, self._download_path)
        if archive_path is None:
            return

        job = VerificationJob(mod, archive_path, ArchiveSource.MANUAL, associate=True)
        self._queue_verifications({mod_id: job}, then_download=False)

    def _review_manual_archive(self, mod: Mod, resolution: ArchiveResolution) -> None:
        """Ask whether a differing user archive may replace the catalogue one."""
        if self._confirm_mismatch(mod, resolution.record):
            accepted = self._archive_service.accept_mismatch(
                mod, resolution.record, self._platform
            )
            self._archive_resolutions[mod.id] = accepted
            self._update_archive_status(mod.id, accepted.status)
            return
        self._update_archive_status(mod.id, self._resolve_archive(mod).status)

    def _accept_current_mismatch(self, mod_id: str) -> None:
        """Accept a verified archive whose size or hash differs from the catalogue."""
        mod = self._mod_manager.get_mod_by_id(mod_id)
        resolution = self._archive_resolutions.get(mod_id)
        if mod is None or resolution is None or resolution.record is None:
            return
        if not self._confirm_mismatch(mod, resolution.record):
            return

        accepted = self._archive_service.accept_mismatch(mod, resolution.record, self._platform)
        self._archive_resolutions[mod_id] = accepted
        self._update_archive_status(mod_id, accepted.status)
        self._update_navigation_buttons()

    def _confirm_mismatch(self, mod: Mod, record: ArchiveRecord) -> bool:
        return confirm_archive_mismatch(self, mod, record, self._archives[mod.id].file_size)

    def _remove_manual_archive(self, mod_id: str) -> None:
        mod = self._mod_manager.get_mod_by_id(mod_id)
        if mod is None:
            return
        self._archive_service.remove_manual(mod_id)
        self._update_archive_status(mod_id, self._resolve_archive(mod).status)
        self._update_navigation_buttons()

    # ========================================
    # Download Management
    # ========================================

    def _download_all_missing(self) -> None:
        """Start downloading all missing archives (with pre-verification)."""
        if self._is_verifying or self._is_downloading:
            return

        to_verify = [
            mod_id
            for mod_id in self._archives
            if self._archive_status.get(mod_id, ArchiveStatus.UNKNOWN) == ArchiveStatus.UNKNOWN
        ]
        if to_verify:
            self._verify_archives(to_verify, then_download=True)
            return

        # With nothing to download, the summary already tells why.
        self._start_downloads_from_list(self._downloadable_missing_archives())

    def _downloadable_missing_archives(self) -> list[ArchiveInfo]:
        return [
            archive_info
            for mod_id, archive_info in self._archives.items()
            if archive_info.url
            and self._archive_status.get(mod_id, ArchiveStatus.MISSING) == ArchiveStatus.MISSING
        ]

    def _start_downloads(self) -> None:
        """Start downloading all archives that need downloading."""
        to_download = self._downloadable_missing_archives()
        if not to_download:
            self._update_navigation_buttons()
            self._update_footer()
            return

        self._start_downloads_from_list(to_download)

    def _start_downloads_from_list(self, archives: list[ArchiveInfo]) -> None:
        """Queue downloads; those started during a run extend its global progress."""
        archives = [
            archive_info
            for archive_info in archives
            if not self._download_manager.is_pending(archive_info.mod_id)
        ]
        if not archives:
            return

        if self._is_downloading:
            self._global_progress.setMaximum(self._global_progress.maximum() + len(archives))
        else:
            self._is_downloading = True
            self._global_progress.setMaximum(len(archives))
            self._global_progress.setValue(0)
            self._global_progress.setFormat(tr("page.download.downloading_progress"))
        self._update_navigation_buttons()
        self._update_footer()

        for archive_info in archives:
            self._download_manager.add_to_queue(archive_info)
            self._refresh_transfer_cell(archive_info.mod_id)

        logger.info(f"Downloads queued: {len(archives)}")

        if not self._update_timer.isActive():
            self._update_timer.start()

    def _start_single_download(self, mod_id: str) -> None:
        """Download a single archive, alongside the downloads already running."""
        if mod_id not in self._archives or not self._archives[mod_id].url:
            return

        self._start_downloads_from_list([self._archives[mod_id]])

    def _cancel_all_downloads(self) -> None:
        """Cancel every queued and running download, and the one awaiting verification."""
        self._download_after_verification = False
        self._download_manager.cancel_all()
        # Queued downloads are dropped silently: their rows offer to start again.
        for mod_id in self._archives:
            self._refresh_transfer_cell(mod_id)

    # ========================================
    # Context Menu
    # ========================================

    def _show_context_menu(self, position):
        """Show context menu for archive table."""
        mod_id = self._selected_mod_id(self._archive_table.itemAt(position))
        if mod_id:
            self._build_context_menu(mod_id).exec(QCursor.pos())

    def _build_context_menu(self, mod_id: str) -> QMenu:
        """Build the actions offered for an archive; inapplicable ones are left out."""
        archive_info = self._archives[mod_id]
        status = self._archive_status.get(mod_id, ArchiveStatus.UNKNOWN)
        busy = status in self.ACTIVE_STATUSES
        manual_path = self._manual_path(mod_id)

        menu = QMenu(self)

        if archive_info.url and not manual_path:
            action_download = QAction(tr("page.download.context.download"), self)
            action_download.triggered.connect(lambda: self._start_single_download(mod_id))
            menu.addAction(action_download)

        if status not in (ArchiveStatus.MISSING, ArchiveStatus.MANUAL_EXPECTED) and not busy:
            action_verify = QAction(tr("page.download.context.verify"), self)
            action_verify.triggered.connect(lambda: self._verify_archives([mod_id]))
            menu.addAction(action_verify)

        if status in self.MISMATCH_STATUSES:
            action_accept = QAction(tr("page.download.context.accept_mismatch"), self)
            action_accept.triggered.connect(lambda: self._accept_current_mismatch(mod_id))
            menu.addAction(action_accept)

        menu.addSeparator()

        # A valid downloaded archive needs no replacement; a manual one may be replaced.
        if not busy and (status is not ArchiveStatus.VALID or manual_path):
            action_associate = QAction(tr("page.download.context.associate"), self)
            action_associate.triggered.connect(lambda: self._associate_manual_archive(mod_id))
            menu.addAction(action_associate)

        if manual_path and not busy:
            action_remove = QAction(tr("page.download.context.remove_association"), self)
            action_remove.triggered.connect(lambda: self._remove_manual_archive(mod_id))
            menu.addAction(action_remove)

        menu.addSeparator()

        mod = self._mod_manager.get_mod_by_id(mod_id)
        if mod and mod.homepage:
            action_homepage = QAction(tr("page.download.context.open_homepage"), self)
            action_homepage.triggered.connect(
                lambda: QDesktopServices.openUrl(QUrl(mod.homepage))
            )
            menu.addAction(action_homepage)

        if archive_info.url:
            action_url = QAction(tr("page.download.context.open_download_url"), self)
            action_url.triggered.connect(
                lambda: QDesktopServices.openUrl(QUrl(archive_info.url))
            )
            menu.addAction(action_url)

        return menu

    def _on_download_started(self, mod_id: str) -> None:
        """Handle download start."""
        self._update_archive_status(mod_id, ArchiveStatus.DOWNLOADING)
        self._scroll_to_archive(mod_id)

    def _on_download_progress(self, mod_id: str, progress: DownloadProgress) -> None:
        """Ignore per-chunk progress: the refresh timer updates the transfer cells."""

    def _on_download_canceled(self, mod_id: str) -> None:
        """Handle download cancelation."""
        logger.info(f"Download canceled: {mod_id}")
        self._update_after_download(mod_id)

    def _on_download_finished(self, mod_id: str) -> None:
        """Handle download completion."""
        logger.info(f"Download completed: {mod_id}")
        self._update_after_download(mod_id)

    def _on_all_downloads_completed(self) -> None:
        """Handle completion of all downloads; the summary waits for their hashes."""
        self._update_timer.stop()
        self._is_downloading = False
        self._update_navigation_buttons()
        self._update_footer()

    def _update_after_download(self, mod_id: str):
        """Clear the progress of the row and verify what is now on disk."""
        if mod_id in self._archives:
            self._refresh_transfer_cell(mod_id)
            self._verify_archives([mod_id])

        current = self._global_progress.value()
        self._global_progress.setValue(current + 1)

    def _on_download_error(self, mod_id: str, error_message: str) -> None:
        """Handle download error; a previous archive kept on disk is verified again."""
        logger.error(f"Download error for {mod_id}: {error_message}")
        self._update_archive_status(mod_id, ArchiveStatus.ERROR, error_message)

        mod = self._mod_manager.get_mod_by_id(mod_id)
        if (
            mod is not None
            and self._archive_service.resolve(mod, self._download_path, self._platform).path
        ):
            self._verify_archives([mod_id])

        current = self._global_progress.value()
        self._global_progress.setValue(current + 1)

    def _update_active_downloads(self) -> None:
        """Update the progress shown in the rows of the running downloads."""
        for progress in self._download_manager.get_active_downloads():
            mod_id = progress.archive_info.mod_id
            if mod_id in self._archives:
                self._refresh_transfer_cell(mod_id)

    def _cancel_download(self, mod_id: str) -> None:
        """Cancel a queued or active download; the status is re-read once it has stopped."""
        self._download_manager.cancel_download(mod_id)

    def _forget_removed_archives(self, current_mod_ids: set[str]) -> None:
        """Drop the statuses of mods that are no longer selected."""
        for mod_id in set(self._archive_status) - current_mod_ids:
            self._archive_status.pop(mod_id, None)
            self._archive_resolutions.pop(mod_id, None)

    # ========================================
    # Summary
    # ========================================

    def _update_footer(self) -> None:
        """Show the global progress during an operation, the summary otherwise."""
        busy = self._is_verifying or self._is_downloading
        self._global_progress.setVisible(busy)
        self._summary_label.setVisible(not busy)
        self._refresh_summary()

    def _refresh_summary(self) -> None:
        """Count the archives of each summary category, as links to their filter."""
        if self._is_verifying or self._is_downloading:
            return  # Hidden meanwhile; refreshed when the operation ends

        statuses = [
            self._archive_status.get(mod_id, ArchiveStatus.UNKNOWN) for mod_id in self._archives
        ]
        links = []
        for key, color in self.SUMMARY_COLORS.items():
            counted = self.FILTER_STATUSES[key]
            count = sum(1 for status in statuses if status in counted)
            if count:
                text = html.escape(tr(f"page.download.summary.{key}", count=count))
                links.append(
                    f'<a href="{key}" style="color: {color}; text-decoration: none;">{text}</a>'
                )
        self._summary_label.setText(" · ".join(links))

    def _show_filter(self, filter_key: str) -> None:
        """Filter the table on the archives counted by a summary link."""
        index = self._filter_combo.findData(filter_key)
        if index >= 0:
            self._filter_combo.setCurrentIndex(index)

    # ========================================
    # UI Actions
    # ========================================

    def _on_ignore_settings_changed(self) -> None:
        """Handle changes to ignore warnings/errors checkboxes."""
        self._update_navigation_buttons()

    def _open_download_folder(self) -> None:
        """Open download folder in file manager."""
        import subprocess

        try:
            platform = Platform.get_current()
            if platform == "windows":
                subprocess.run(["explorer", str(self._download_path)])
            elif platform == "macos":
                subprocess.run(["open", str(self._download_path)])
            else:
                subprocess.run(["xdg-open", str(self._download_path)])
        except Exception as e:
            logger.error(f"Error opening folder: {e}")
            QMessageBox.warning(
                self,
                tr("page.download.open_folder_error_title"),
                tr("page.download.open_folder_error_message", error=str(e)),
            )

    def _update_navigation_buttons(self) -> None:
        """Update navigation button states."""
        can_navigate = not (self._is_verifying or self._is_downloading)
        self._btn_download_all.setEnabled(can_navigate)
        self._btn_cancel_all.setEnabled(self._is_downloading)
        self.notify_navigation_changed()

    # ========================================
    # BasePage Implementation
    # ========================================

    def get_page_id(self) -> str:
        return "download"

    def get_page_title(self) -> str:
        return tr("page.download.title")

    def get_additional_buttons(self) -> list[QPushButton]:
        """Get additional buttons."""
        return [self._btn_download_all, self._btn_cancel_all, self._btn_open_folder]

    def can_go_to_next_page(self) -> bool:
        """Check if can proceed to next page."""
        if self._is_verifying or self._is_downloading:
            return False

        ignore_warnings = self._chk_ignore_warnings.isChecked()
        ignore_errors = self._chk_ignore_errors.isChecked()

        for mod_id in self._archives:
            status = self._archive_status.get(mod_id, ArchiveStatus.UNKNOWN)

            if status == ArchiveStatus.UNKNOWN:
                return False

            if ignore_warnings:
                # Allow usable and warning statuses only
                is_accepted = status.is_usable or status in self.MISMATCH_STATUSES
            elif ignore_errors:
                # Ignore errors (implicitly ignores warnings too)
                is_accepted = True
            else:
                is_accepted = status.is_usable

            if not is_accepted:
                return False

        return True

    def can_go_to_previous_page(self) -> bool:
        """Check if user can return to the previous page."""
        return not (self._is_verifying or self._is_downloading)

    def on_page_shown(self) -> None:
        """Called when page becomes visible."""
        super().on_page_shown()

        # Check if download path changed
        download_folder = self.state_manager.get_download_folder()

        if not download_folder:
            return

        # Statuses are re-read from the registry, which checks the files on disk.
        self._download_path = Path(download_folder)
        self._download_manager.set_download_path(self._download_path)
        self._load_archives()

    def has_critical_task(self) -> bool:
        """Verification and downloads are interrupted by a shutdown."""
        return super().has_critical_task() or self._is_verifying or self._is_downloading

    def request_shutdown(self) -> None:
        """Cancel the verification and every queued or active download."""
        super().request_shutdown()
        self._pending_verifications.clear()
        if self._verification_worker:
            self._verification_worker.cancel()
        self._download_manager.cancel_all()

    def on_page_hidden(self) -> None:
        """Called when page becomes hidden."""
        super().on_page_hidden()

        if self._update_timer.isActive():
            self._update_timer.stop()

    def retranslate_ui(self) -> None:
        """Update UI text for language change."""
        # Update buttons
        self._btn_download_all.setText(tr("page.download.btn_download_all"))
        self._btn_cancel_all.setText(tr("page.download.btn_cancel_all"))
        self._btn_open_folder.setText(tr("page.download.btn_open_folder"))

        self._archives_title.setText(tr("page.download.archives_title"))

        self._chk_ignore_warnings.setText(tr("page.download.ignore_warnings"))
        self._chk_ignore_warnings.setToolTip(tr("page.download.ignore_warnings_tooltip"))
        self._chk_ignore_errors.setText(tr("page.download.ignore_errors"))
        self._chk_ignore_errors.setToolTip(tr("page.download.ignore_errors_tooltip"))

        self._retranslate_filter_combo()
        self._archive_table.setHorizontalHeaderLabels(self._column_labels())
        self._refresh_archive_table()

    def _retranslate_filter_combo(self) -> None:
        """Fill the filter with translated entries, keeping the current one."""
        current = self._filter_combo.currentData()
        entries = {
            "all": tr("page.download.filter.all"),
            "missing": tr("page.download.filter.missing"),
            "invalid": tr("page.download.filter.invalid"),
            "valid": tr("page.download.filter.valid"),
            "unknown": tr("page.download.filter.unknown"),
            "manual_expected": tr("page.download.filter.manual_expected"),
            "error": tr("page.download.filter.error"),
            "active": tr("page.download.filter.active"),
        }

        self._filter_combo.blockSignals(True)
        self._filter_combo.clear()
        for key, label in entries.items():
            self._filter_combo.addItem(label, key)

        index = self._filter_combo.findData(current)
        self._filter_combo.setCurrentIndex(max(index, 0))
        self._filter_combo.blockSignals(False)
