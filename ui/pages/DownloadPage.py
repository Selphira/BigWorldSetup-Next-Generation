import html
import logging
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QCursor, QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QHeaderView,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
)

from core.AppServices import AppServices
from core.ArchiveRegistry import ArchiveRecord
from core.ArchiveService import ArchiveResolution
from core.ArchiveStatus import ArchiveStatus
from core.DownloadManager import DownloadProgress
from core.DownloadSession import ACTIVE_STATUSES, ProgressPhase
from core.File import format_size
from core.Mod import Mod
from core.StateManager import StateManager
from core.TranslationManager import tr
from ui.ItemRoles import ROLE_TRANSFER
from ui.pages.BasePage import BasePage
from ui.Stylesheet import (
    COLOR_ERROR,
    COLOR_STATUS_COMPLETE,
    COLOR_STATUS_NONE,
    COLOR_WARNING,
    MARGIN_STANDARD,
    SPACING_LARGE,
)
from ui.widgets.ArchiveDialogs import confirm_archive_mismatch, select_archive_file
from ui.widgets.ArchiveTransferDelegate import (
    ArchiveTransferDelegate,
    TransferDisplay,
    TransferState,
)
from ui.widgets.FilterComboBox import FilterComboBox
from ui.widgets.KeyedTableWidget import KeyedTableWidget
from ui.widgets.TableItems import SortableTableItem, apply_status
from ui.widgets.TaskTablePanel import ColumnSpec, TaskTablePanel

# Transfer column of the download page: progress bar and its start/cancel buttons
TRANSFER_COLUMN_WIDTH = 320

# Status column of the download page; longer statuses are elided
STATUS_COLUMN_WIDTH = 170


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

# Long statuses are elided: their tooltip explains them, and the space goes to
# the mod and file names.
COLUMNS = (
    ColumnSpec("page.download.col_order"),
    ColumnSpec("page.download.col_mod_name", QHeaderView.ResizeMode.Stretch),
    ColumnSpec("page.download.col_filename", QHeaderView.ResizeMode.Stretch),
    ColumnSpec("page.download.col_size"),
    ColumnSpec(
        "page.download.col_status", QHeaderView.ResizeMode.Interactive, STATUS_COLUMN_WIDTH
    ),
    ColumnSpec(
        "page.download.col_transfer", QHeaderView.ResizeMode.Fixed, TRANSFER_COLUMN_WIDTH
    ),
)


# ============================================================================
# Download Page
# ============================================================================


class DownloadPage(BasePage):
    """Page presenting the archives of the selection; DownloadSession verifies and
    downloads them."""

    STATUS_COLORS: dict[ArchiveStatus, str] = {
        ArchiveStatus.VALID: COLOR_STATUS_COMPLETE,
        ArchiveStatus.NO_REFERENCE: COLOR_STATUS_COMPLETE,
        ArchiveStatus.MISMATCH_ACCEPTED: COLOR_WARNING,
        ArchiveStatus.INVALID_HASH: COLOR_WARNING,
        ArchiveStatus.INVALID_SIZE: COLOR_WARNING,
        ArchiveStatus.MISSING: COLOR_STATUS_NONE,
        ArchiveStatus.MANUAL_EXPECTED: COLOR_ERROR,
        ArchiveStatus.UNKNOWN: COLOR_STATUS_NONE,
        ArchiveStatus.DOWNLOADING: COLOR_WARNING,
        ArchiveStatus.VERIFYING: COLOR_WARNING,
        ArchiveStatus.ERROR: COLOR_ERROR,
    }
    MISMATCH_STATUSES = (ArchiveStatus.INVALID_HASH, ArchiveStatus.INVALID_SIZE)
    SUMMARY_ERROR_STATUSES = (
        ArchiveStatus.ERROR,
        ArchiveStatus.MISSING,
        ArchiveStatus.MANUAL_EXPECTED,
    )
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
    # Label of the global progress for each operation it counts
    PROGRESS_LABELS: dict[ProgressPhase, str] = {
        ProgressPhase.VERIFYING: "page.download.verifying_progress",
        ProgressPhase.DOWNLOADING: "page.download.downloading_progress",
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

    def __init__(self, state_manager: StateManager, services: AppServices):
        super().__init__(state_manager, services)

        self._mod_manager = self.services.mods
        self._download_path: Path | None = None
        self._session = services.downloads

        # UI components
        self._archive_table: KeyedTableWidget | None = None
        self._table_panel: TaskTablePanel | None = None
        self._transfer_delegate: ArchiveTransferDelegate | None = None
        self._filter_combo: FilterComboBox | None = None
        self._btn_download_all: QPushButton | None = None
        self._btn_cancel_all: QPushButton | None = None
        self._btn_open_folder: QPushButton | None = None
        self._chk_ignore_warnings: QCheckBox | None = None
        self._chk_ignore_errors: QCheckBox | None = None

        self._create_widgets()
        self._create_additional_buttons()
        self._connect_signals()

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

        self._archive_table = self._create_archive_table()
        self._table_panel = TaskTablePanel(
            self._archive_table,
            "page.download.archives_title",
            COLUMNS,
            filter_label_key="page.download.filter_label",
            framed=True,
        )
        self._filter_combo = self._table_panel.filter
        self._filter_combo.currentIndexChanged.connect(self._refresh_archive_table)

        self._chk_ignore_warnings = QCheckBox()
        self._chk_ignore_warnings.stateChanged.connect(self._on_ignore_settings_changed)
        self._chk_ignore_errors = QCheckBox()
        self._chk_ignore_errors.stateChanged.connect(self._on_ignore_settings_changed)
        self._table_panel.add_header_widgets(self._chk_ignore_warnings, self._chk_ignore_errors)

        # Status column not sortable
        self._archive_table.horizontalHeaderItem(COL_STATUS).setData(
            Qt.ItemDataRole.UserRole, False
        )
        layout.addWidget(self._table_panel, stretch=1)

        # The summary takes the place of the global progress once the page is idle.
        self._global_progress = self._table_panel.progress

        self._summary_label = QLabel()
        self._summary_label.setTextFormat(Qt.TextFormat.RichText)
        self._summary_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse
        )
        self._summary_label.setMinimumHeight(self._global_progress.sizeHint().height())
        self._summary_label.linkActivated.connect(self._show_filter)
        layout.addWidget(self._summary_label)

        self._update_footer()

    def _create_archive_table(self) -> KeyedTableWidget:
        """Create the archive table, whose last column follows each download."""
        table = KeyedTableWidget(COL_MOD_NAME)

        self._transfer_delegate = ArchiveTransferDelegate(table)
        self._transfer_delegate.start_requested.connect(self._on_start_requested)
        self._transfer_delegate.cancel_requested.connect(self._on_cancel_requested)
        table.setItemDelegateForColumn(COL_TRANSFER, self._transfer_delegate)

        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.customContextMenuRequested.connect(self._show_context_menu)

        return table

    def _create_additional_buttons(self):
        """Create action buttons bar."""
        self._btn_download_all = self._create_action_button(self._session.download_all_missing)
        self._btn_cancel_all = self._create_action_button(
            self._session.cancel_all, enabled=False
        )
        self._btn_open_folder = self._create_action_button(self._open_download_folder)

    def _connect_signals(self) -> None:
        """Follow the archives the session verifies and downloads, while the page is shown."""
        session = self._session
        for signal, slot in (
            (session.status_changed, self._on_status_changed),
            (session.transfer_changed, self._refresh_transfer_cell),
            (session.busy_changed, self._on_busy_changed),
            (session.progress_started, self._on_progress_started),
            (session.progress_extended, self._global_progress.extend),
            (session.progress_advanced, self._global_progress.advance),
            (session.manual_review_needed, self._review_manual_archive),
            (session.downloads.download_started, self._on_download_started),
        ):
            self._follow_while_shown(signal, slot)

    # ========================================
    # Archive Loading
    # ========================================

    def _load_archives(self) -> None:
        """List the archive of every selected mod, with the status the registry proves."""
        self._session.load(self._download_path)
        self._refresh_archive_table()
        self._archive_table.sortItems(COL_ORDER, Qt.SortOrder.AscendingOrder)
        self._update_navigation_buttons()

    def _displayed_filename(self, mod_id: str) -> str:
        manual_path = self._session.manual_path(mod_id)
        if manual_path:
            return manual_path.name
        return self._session.archives[mod_id].filename or "—"

    def _displayed_size(self, mod_id: str) -> int:
        """Size of the associated archive, or the size the catalogue expects."""
        resolution = self._session.resolutions.get(mod_id)
        if self._session.manual_path(mod_id) and resolution.record.size:
            return resolution.record.size
        return self._session.archives[mod_id].file_size

    def _refresh_archive_table(self) -> None:
        """Rebuild the rows of the archives the filter shows."""
        if not self._archive_table:
            return

        # Disable sorting during update
        self._archive_table.setSortingEnabled(False)
        self._archive_table.clear_rows()

        filter_key = self._filter_combo.currentData() if self._filter_combo else None
        shown_statuses = self.FILTER_STATUSES.get(filter_key)

        row = 0
        for rank, mod_id in enumerate(self._session.archives, 1):
            status = self._session.status(mod_id)
            if shown_statuses is not None and status not in shown_statuses:
                continue

            self._archive_table.insertRow(row)
            self._create_archive_row(row, rank, mod_id)
            self._show_archive_state(row, mod_id)
            row += 1

        self._archive_table.setSortingEnabled(True)
        self._refresh_summary()

    def _create_archive_row(self, row: int, rank: int, mod_id: str) -> None:
        """Create the cells of an archive row, filled by `_show_archive_state`."""
        mod = self._mod_manager.get_mod_by_id(mod_id)
        mod_name = mod.local_name if mod else mod_id

        # Download rank (default sort) and mod name, which identifies the row
        self._archive_table.setItem(row, COL_ORDER, SortableTableItem.rank(rank))
        self._archive_table.set_key_item(row, mod_id, QTableWidgetItem(mod_name))

        # Filename and size, both following a manual archive
        self._archive_table.setItem(row, COL_FILENAME, QTableWidgetItem())
        self._archive_table.setItem(row, COL_SIZE, SortableTableItem.size())

        # Status (not sortable, displayed with color)
        self._archive_table.setItem(row, COL_STATUS, QTableWidgetItem())

        # Start button or download progress, painted by its delegate
        self._archive_table.setItem(row, COL_TRANSFER, QTableWidgetItem())

    def _on_status_changed(self, mod_id: str) -> None:
        """Show the new status of an archive in its row and in the summary."""
        self._refresh_summary()

        row = self._archive_table.row_of(mod_id)
        if row is not None and mod_id in self._session.archives:
            self._show_archive_state(row, mod_id)

    def _show_archive_state(self, row: int, mod_id: str) -> None:
        """Show the archive file, the status and the transfer of an archive row."""
        self._show_archive_file(row, mod_id)
        self._show_transfer(self._archive_table.item(row, COL_TRANSFER), mod_id)

        status = self._session.status(mod_id)
        apply_status(
            self._archive_table.item(row, COL_STATUS),
            tr(f"page.download.status.{status.value}"),
            self.STATUS_COLORS[status],
            self._status_tooltip(status, self._session.messages.get(mod_id, "")),
        )

    def _show_archive_file(self, row: int, mod_id: str) -> None:
        """Show the name and size of the archive, which a manual one replaces."""
        filename_item = self._archive_table.item(row, COL_FILENAME)
        if filename_item:
            filename_item.setText(self._displayed_filename(mod_id))

        size_item = self._archive_table.item(row, COL_SIZE)
        if isinstance(size_item, SortableTableItem):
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
        item = self._archive_table.item_of(mod_id, COL_TRANSFER)
        if item is not None:
            self._show_transfer(item, mod_id)

    def _show_transfer(self, item: QTableWidgetItem, mod_id: str) -> None:
        display = self._transfer_display(mod_id)
        item.setData(ROLE_TRANSFER, display)
        item.setToolTip(self._transfer_tooltip(display))

    def _transfer_display(self, mod_id: str) -> TransferDisplay:
        downloads = self._session.downloads
        progress = downloads.get_progress(mod_id)
        if progress is not None:
            return TransferDisplay(
                TransferState.DOWNLOADING,
                int(progress.progress_percent),
                self._progress_text(progress),
            )
        if downloads.is_queued(mod_id):
            return TransferDisplay(
                TransferState.QUEUED, text=tr("page.download.transfer_queued")
            )
        if self._session.can_start_download(mod_id):
            return TransferDisplay(TransferState.STARTABLE)
        return TransferDisplay()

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
        mod_id = self._archive_table.key_at(row)
        if mod_id in self._session.archives and self._session.can_start_download(mod_id):
            self._session.download(mod_id)

    def _on_cancel_requested(self, row: int) -> None:
        mod_id = self._archive_table.key_at(row)
        if mod_id in self._session.archives:
            self._session.cancel_download(mod_id)

    # ========================================
    # Manual Archives
    # ========================================

    def _associate_manual_archive(self, mod_id: str) -> None:
        """Let the user pick the archive of a mod; it is hashed before use."""
        archive_path = select_archive_file(self, self._download_path)
        if archive_path is not None:
            self._session.associate_manual(mod_id, archive_path)

    def _review_manual_archive(self, mod: Mod, resolution: ArchiveResolution) -> None:
        """Ask whether a differing user archive may replace the catalogue one."""
        if self._confirm_mismatch(mod, resolution.record):
            self._session.accept_mismatch(mod, resolution.record)
        else:
            self._session.resolve_again(mod)

    def _accept_current_mismatch(self, mod_id: str) -> None:
        """Accept a verified archive whose size or hash differs from the catalogue."""
        mod = self._mod_manager.get_mod_by_id(mod_id)
        resolution = self._session.resolutions.get(mod_id)
        if mod is None or resolution is None or resolution.record is None:
            return
        if not self._confirm_mismatch(mod, resolution.record):
            return

        self._session.accept_mismatch(mod, resolution.record)
        self._update_navigation_buttons()

    def _confirm_mismatch(self, mod: Mod, record: ArchiveRecord) -> bool:
        return confirm_archive_mismatch(
            self, mod, record, self._session.archives[mod.id].file_size
        )

    def _remove_manual_archive(self, mod_id: str) -> None:
        mod = self._mod_manager.get_mod_by_id(mod_id)
        if mod is None:
            return
        self._session.remove_manual(mod)
        self._update_navigation_buttons()

    # ========================================
    # Context Menu
    # ========================================

    def _show_context_menu(self, position):
        """Show context menu for archive table."""
        mod_id = self._archive_table.key_at_pos(position)
        if mod_id in self._session.archives:
            self._build_context_menu(mod_id).exec(QCursor.pos())

    def _build_context_menu(self, mod_id: str) -> QMenu:
        """Build the actions offered for an archive; inapplicable ones are left out."""
        archive_info = self._session.archives[mod_id]
        status = self._session.status(mod_id)
        busy = status in ACTIVE_STATUSES
        manual_path = self._session.manual_path(mod_id)

        menu = QMenu(self)

        if archive_info.url and not manual_path:
            action_download = QAction(tr("page.download.context.download"), self)
            action_download.triggered.connect(lambda: self._session.download(mod_id))
            menu.addAction(action_download)

        if status not in (ArchiveStatus.MISSING, ArchiveStatus.MANUAL_EXPECTED) and not busy:
            action_verify = QAction(tr("page.download.context.verify"), self)
            action_verify.triggered.connect(lambda: self._session.verify([mod_id]))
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
        """Keep the row being downloaded visible so the user can follow the run."""
        self._archive_table.scroll_to(mod_id)

    def _update_active_downloads(self) -> None:
        """Update the progress shown in the rows of the running downloads."""
        for progress in self._session.downloads.get_active_downloads():
            mod_id = progress.archive_info.mod_id
            if mod_id in self._session.archives:
                self._refresh_transfer_cell(mod_id)

    def _on_busy_changed(self) -> None:
        """A verification or download run started or ended."""
        if self._session.is_downloading:
            if not self._update_timer.isActive():
                self._update_timer.start()
        else:
            self._update_timer.stop()
        self._update_navigation_buttons()
        self._update_footer()

    def _on_progress_started(self, total: int, phase: ProgressPhase) -> None:
        self._global_progress.start(total, tr(self.PROGRESS_LABELS[phase]))

    # ========================================
    # Summary
    # ========================================

    def _update_footer(self) -> None:
        """Show the global progress during an operation, the summary otherwise."""
        busy = self._session.is_busy
        self._global_progress.setVisible(busy)
        self._summary_label.setVisible(not busy)
        self._refresh_summary()

    def _refresh_summary(self) -> None:
        """Count the archives of each summary category, as links to their filter."""
        if self._session.is_busy:
            return  # Hidden meanwhile; refreshed when the operation ends

        statuses = [self._session.status(mod_id) for mod_id in self._session.archives]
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
        if not self._open_local_folder(self._download_path):
            QMessageBox.warning(
                self,
                tr("page.download.open_folder_error_title"),
                tr("page.download.open_folder_error_message", error=str(self._download_path)),
            )

    def _update_navigation_buttons(self) -> None:
        """Update navigation button states."""
        self._btn_download_all.setEnabled(not self._session.is_busy)
        self._btn_cancel_all.setEnabled(self._session.is_downloading)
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
        """Every archive must be usable, unless its problem is ignored."""
        return self._session.is_accepted(
            self._chk_ignore_warnings.isChecked(), self._chk_ignore_errors.isChecked()
        )

    def can_go_to_previous_page(self) -> bool:
        return not self._session.is_busy

    def on_page_shown(self) -> None:
        """Called when page becomes visible."""
        super().on_page_shown()

        # Check if download path changed
        download_folder = self.state_manager.get_download_folder()

        if not download_folder:
            return

        # Statuses are re-read from the registry, which checks the files on disk.
        self._download_path = Path(download_folder)
        self._load_archives()

    def has_critical_task(self) -> bool:
        """Verification and downloads are interrupted by a shutdown."""
        return super().has_critical_task() or self._session.is_busy

    def request_shutdown(self) -> None:
        """Cancel the verification and every queued or active download."""
        super().request_shutdown()
        self._session.shutdown()

    def cancel_shutdown(self) -> None:
        """The application stays open: verified archives may be downloaded again."""
        super().cancel_shutdown()
        self._session.cancel_shutdown()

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

        self._chk_ignore_warnings.setText(tr("page.download.ignore_warnings"))
        self._chk_ignore_warnings.setToolTip(tr("page.download.ignore_warnings_tooltip"))
        self._chk_ignore_errors.setText(tr("page.download.ignore_errors"))
        self._chk_ignore_errors.setToolTip(tr("page.download.ignore_errors_tooltip"))

        self._table_panel.retranslate()
        self._retranslate_filter_combo()
        self._refresh_archive_table()

    def _retranslate_filter_combo(self) -> None:
        """Fill the filter with translated entries, keeping the current one."""
        self._filter_combo.set_entries(
            [
                (tr("page.download.filter.all"), "all"),
                (tr("page.download.filter.missing"), "missing"),
                (tr("page.download.filter.invalid"), "invalid"),
                (tr("page.download.filter.valid"), "valid"),
                (tr("page.download.filter.unknown"), "unknown"),
                (tr("page.download.filter.manual_expected"), "manual_expected"),
                (tr("page.download.filter.error"), "error"),
                (tr("page.download.filter.active"), "active"),
            ]
        )
