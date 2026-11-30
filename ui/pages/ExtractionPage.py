import logging
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QHeaderView,
    QMenu,
    QMessageBox,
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
)
from core.ArchiveExtractor import ExtractionInfo, ExtractionStatus
from core.ArchiveService import ArchiveService
from core.DirectoryMerger import ConflictResolution, DirectoryMerger
from core.ExtractionPipeline import ExtractionPipeline, PreparationError
from core.ExtractionPlanner import ExtractionPlanner
from core.Platform import Platform
from core.StateManager import StateManager
from core.TranslationManager import tr
from ui.pages.BasePage import BasePage
from ui.widgets.ArchiveDialogs import select_archive_file
from ui.widgets.FilterComboBox import FilterComboBox
from ui.widgets.KeyedTableWidget import KeyedTableWidget
from ui.widgets.TableItems import SortableTableItem, apply_status
from ui.widgets.TaskProgressBar import TaskProgressBar
from ui.widgets.TaskTablePanel import ColumnSpec, TaskTablePanel
from ui.workers.SequentialJobWorker import SequentialJobWorker

logger = logging.getLogger(__name__)

# ============================================================================
# Constants
# ============================================================================

COL_ORDER = 0
COL_MOD_NAME = 1
COL_ARCHIVE = 2
COL_DESTINATION = 3
COL_STATUS = 4

COLUMNS = (
    ColumnSpec("page.extraction.col_order"),
    ColumnSpec("page.extraction.col_mod_name", QHeaderView.ResizeMode.Stretch),
    ColumnSpec("page.extraction.col_archive", QHeaderView.ResizeMode.Stretch),
    ColumnSpec("page.extraction.col_destination", QHeaderView.ResizeMode.Stretch),
    ColumnSpec("page.extraction.col_status"),
)

# ============================================================================
# Extraction Worker Thread
# ============================================================================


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
        self._merger = DirectoryMerger(ConflictResolution.MERGE)
        self._pipeline = ExtractionPipeline(self._merger, archive_service, platform)

    def _run_job(self, extraction: ExtractionInfo) -> None:
        self._pipeline.prepare(extraction)


# ============================================================================
# Extraction Page
# ============================================================================


class ExtractionPage(BasePage):
    """Page for extracting mod archives."""

    STATUS_COLORS: dict[ExtractionStatus, str] = {
        ExtractionStatus.TO_EXTRACT: COLOR_STATUS_NONE,
        ExtractionStatus.EXTRACTING: COLOR_WARNING,
        ExtractionStatus.EXTRACTED: COLOR_STATUS_COMPLETE,
        ExtractionStatus.ERROR: COLOR_ERROR,
        ExtractionStatus.MISSING_ARCHIVE: COLOR_WARNING,
        ExtractionStatus.ARCHIVE_NOT_FOUND: COLOR_ERROR,
    }

    def __init__(self, state_manager: StateManager):
        """Initialize extraction page.

        Args:
            state_manager: Application state manager
        """
        super().__init__(state_manager)

        self._mod_manager = self.state_manager.get_mod_manager()
        self._archive_service = ArchiveService(self.state_manager.get_archive_registry())
        self._download_path: Path | None = None
        self._planner: ExtractionPlanner | None = None

        # Extraction tracking
        self._extractions: dict[str, ExtractionInfo] = {}
        self._extraction_status: dict[str, ExtractionStatus] = {}

        # Operation tracking
        self._is_extracting = False
        self._extraction_worker: ExtractionWorker | None = None

        # UI components
        self._extraction_table: KeyedTableWidget | None = None
        self._table_panel: TaskTablePanel | None = None
        self._filter_combo: FilterComboBox | None = None
        self._btn_extract_all: QPushButton | None = None
        self._progress_bar: TaskProgressBar | None = None

        self._create_widgets()
        self._create_additional_buttons()

        logger.info("ExtractionPage initialized")

    def _create_widgets(self) -> None:
        """Create page UI layout."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            MARGIN_STANDARD, MARGIN_STANDARD, MARGIN_STANDARD, MARGIN_STANDARD
        )

        self._extraction_table = KeyedTableWidget(COL_MOD_NAME)
        self._extraction_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._extraction_table.customContextMenuRequested.connect(self._show_context_menu)
        self._extraction_table.itemDoubleClicked.connect(self._on_extraction_double_click)

        self._table_panel = TaskTablePanel(
            self._extraction_table,
            "page.extraction.title",
            COLUMNS,
            filter_label_key="page.extraction.filter_label",
        )
        self._filter_combo = self._table_panel.filter
        self._filter_combo.currentIndexChanged.connect(self._refresh_extraction_table)
        self._progress_bar = self._table_panel.progress
        layout.addWidget(self._table_panel)

    def _create_additional_buttons(self) -> None:
        self._btn_extract_all = self._create_action_button(self._extract_all)

    # ========================================
    # Extraction Loading
    # ========================================

    def _load_extractions(self) -> None:
        """Plan the extractions of the installation order and check which are prepared."""
        self._extractions.clear()
        self._extraction_status.clear()

        install_order = self.state_manager.get_install_order()
        if not install_order:
            logger.warning("No installation order available")
            return

        selected_game = self.state_manager.get_selected_game()
        game_def = self.state_manager.get_game_manager().get(selected_game)
        if not game_def:
            logger.error(f"Game definition not found: {selected_game}")
            return

        game_dirs = {
            seq_idx: game_path
            for seq_idx, sequence in enumerate(game_def.sequences)
            if (game_path := self.state_manager.get_game_path(sequence.game))
        }
        if not game_dirs:
            logger.warning("No game folders configured")
            return

        self._planner = ExtractionPlanner(
            self._mod_manager,
            self.state_manager.get_custom_archive,
            self._download_path,
            Platform.get_current(),
        )
        self._extractions = self._planner.plan(game_def, game_dirs, install_order)
        for extraction_id, extraction_info in self._extractions.items():
            self._extraction_status[extraction_id] = self._initial_status(extraction_info)

        self._refresh_extraction_table()

    def _refresh_extractions_of(self, mod_id: str) -> None:
        """Plan again the extractions of one archive after the user changed it.

        The other extractions keep their status: their manifests are not read again.
        """
        mod = self._mod_manager.get_mod_by_id(mod_id)
        archive_path = self._planner.archive_path(mod) if mod else None

        for extraction_id, extraction_info in list(self._extractions.items()):
            if extraction_info.mod_id != mod_id:
                continue
            # The planner lists no extraction without an archive
            if archive_path is None:
                del self._extractions[extraction_id]
                self._extraction_status.pop(extraction_id, None)
                continue
            extraction_info.archive_path = archive_path
            extraction_info.error_message = None
            self._extraction_status[extraction_id] = self._initial_status(extraction_info)

        self._refresh_extraction_table()

    def _initial_status(self, extraction_info: ExtractionInfo) -> ExtractionStatus:
        record = self.state_manager.get_archive_registry().get(extraction_info.mod_id)
        return ExtractionPipeline.initial_status(extraction_info, record)

    def _refresh_extraction_table(self) -> None:
        """Refresh the extraction table display."""
        if not self._extraction_table:
            return

        # Disable sorting during update
        self._extraction_table.setSortingEnabled(False)
        self._extraction_table.clear_rows()

        filter_status = self._filter_combo.currentData() if self._filter_combo else None

        row = 0
        for rank, (extraction_id, extraction_info) in enumerate(self._extractions.items(), 1):
            status = self._extraction_status.get(extraction_id, ExtractionStatus.TO_EXTRACT)

            if filter_status and status != filter_status:
                continue

            self._extraction_table.insertRow(row)

            # Column 0: Extraction rank (default sort)
            self._extraction_table.setItem(row, COL_ORDER, SortableTableItem.rank(rank))

            # Column 1: Mod name (sortable)
            display_name = extraction_info.mod_name
            has_custom = self.state_manager.has_custom_archive(extraction_info.mod_id)

            self._extraction_table.set_key_item(
                row, extraction_id, QTableWidgetItem(display_name)
            )

            # Column 2: Archive (sortable)
            if extraction_info.archive_path:
                archive_text = extraction_info.archive_path.name
                if has_custom:
                    archive_text = f"{archive_text} ⚙️"
            else:
                archive_text = tr("page.extraction.no_archive")

            archive_item = QTableWidgetItem(archive_text)
            if status in [ExtractionStatus.MISSING_ARCHIVE, ExtractionStatus.ARCHIVE_NOT_FOUND]:
                archive_item.setForeground(QColor(self.STATUS_COLORS[status]))
            if has_custom:
                archive_item.setToolTip(tr("page.extraction.custom_archive_tooltip"))
            self._extraction_table.setItem(row, COL_ARCHIVE, archive_item)

            # Column 3: Destination (sortable)
            dest_item = QTableWidgetItem(str(extraction_info.destination_path))
            self._extraction_table.setItem(row, COL_DESTINATION, dest_item)

            # Column 4: Status (sortable by status enum order)
            status_item = QTableWidgetItem()
            status_item.setData(Qt.ItemDataRole.UserRole, status.value)
            apply_status(
                status_item,
                tr(f"page.extraction.status.{status.value}"),
                self.STATUS_COLORS[status],
                extraction_info.error_message or "",
            )
            self._extraction_table.setItem(row, COL_STATUS, status_item)

            row += 1

        self._extraction_table.setSortingEnabled(True)
        self._extraction_table.sortItems(COL_ORDER, Qt.SortOrder.AscendingOrder)

    # ========================================
    # Extraction
    # ========================================

    def _extract_all(self) -> None:
        """Start extraction of all pending archives."""
        if self._is_extracting:
            return

        to_extract = [
            info
            for extraction_id, info in self._extractions.items()
            if self._extraction_status.get(
                extraction_id, ExtractionStatus.TO_EXTRACT
            ).needs_extraction
        ]

        if not to_extract:
            QMessageBox.information(
                self,
                tr("page.extraction.no_extraction_title"),
                tr("page.extraction.no_extraction_message"),
            )
            return

        self._extract_archives(to_extract)

        logger.info(f"Started extraction of {len(to_extract)} archives")

    def _extract_single(self, extraction_info: ExtractionInfo) -> None:
        """Extract a single archive."""
        if self._is_extracting:
            return

        if not extraction_info.archive_path or not extraction_info.archive_path.exists():
            self._show_archive_not_found_dialog(extraction_info)
            return

        self._extract_archives([extraction_info])

        logger.info(f"Started single extraction: {extraction_info.extraction_id}")

    def _extract_archives(self, to_extract: list[ExtractionInfo]) -> None:
        self._is_extracting = True
        self._update_navigation_buttons()

        self._progress_bar.start(len(to_extract))
        self._extraction_current = 0
        self._extraction_total = len(to_extract)

        self._extraction_worker = ExtractionWorker(
            to_extract, self._archive_service, Platform.get_current()
        )
        self._extraction_worker.job_started.connect(self._on_extraction_started)
        self._extraction_worker.job_completed.connect(self._on_extraction_completed)
        self._extraction_worker.job_failed.connect(self._on_extraction_error)
        self._extraction_worker.all_completed.connect(
            lambda: self._on_all_extractions_completed(to_extract)
        )

        self.start_task(self._extraction_worker)

    def _on_extraction_started(self, extraction_id: str, extraction: ExtractionInfo) -> None:
        """Handle extraction start."""
        self._update_extraction_status(extraction_id, ExtractionStatus.EXTRACTING)
        # Keep the row being extracted visible so the user can follow the run
        self._extraction_table.scroll_to(extraction_id)
        self._extraction_current += 1
        self._progress_bar.setFormat(
            f"%p% ({self._extraction_current}/{self._extraction_total})"
            f" - {extraction.archive_path.name}"
        )
        logger.debug(f"Started extraction: {extraction_id}")

    def _on_extraction_completed(self, extraction_id: str, _result: None) -> None:
        """Handle extraction completion."""
        self._update_extraction_status(extraction_id, ExtractionStatus.EXTRACTED)

        self._progress_bar.advance()

        logger.debug(f"Completed extraction: {extraction_id}")

    def _on_extraction_error(self, extraction_id: str, error_message: str) -> None:
        """Handle extraction error."""
        self._update_extraction_status(extraction_id, ExtractionStatus.ERROR, error_message)

        self._progress_bar.advance()

        logger.error(f"Extraction error for {extraction_id}: {error_message}")

    def _on_all_extractions_completed(self, extractions: list[ExtractionInfo]) -> None:
        """Handle completion of all extractions."""
        self._is_extracting = False
        self._extraction_worker = None
        self._progress_bar.reset_idle()
        self._update_navigation_buttons()

        if self._closing:
            return

        # Count successes and failures
        success_count = sum(
            1
            for extraction in extractions
            if self._extraction_status.get(extraction.extraction_id)
            == ExtractionStatus.EXTRACTED
        )
        error_count = sum(
            1
            for extraction in extractions
            if self._extraction_status.get(extraction.extraction_id) == ExtractionStatus.ERROR
        )

        if error_count > 0:
            QMessageBox.warning(
                self,
                tr("page.extraction.complete_with_errors_title"),
                tr(
                    "page.extraction.complete_with_errors_message",
                    success=success_count,
                    errors=error_count,
                ),
            )
        else:
            QMessageBox.information(
                self,
                tr("page.extraction.complete_title"),
                tr("page.extraction.complete_message", count=success_count),
            )

        logger.info(f"Extraction completed: {success_count} success, {error_count} errors")

    def _on_extraction_double_click(self, item: QTableWidgetItem) -> None:
        """Handle double-click on extraction entry."""
        extraction_id = self._extraction_table.key_at(item.row())
        if extraction_id is None:
            return

        extraction_info = self._extractions[extraction_id]
        status = self._extraction_status.get(extraction_id, ExtractionStatus.TO_EXTRACT)

        if status == ExtractionStatus.MISSING_ARCHIVE:
            self._show_change_archive_dialog(extraction_info)
            return

        if status == ExtractionStatus.ARCHIVE_NOT_FOUND:
            self._show_archive_not_found_dialog(extraction_info)
            return

        if status == ExtractionStatus.EXTRACTED:
            self._show_reextract_dialog(extraction_info)
            return

        if status == ExtractionStatus.TO_EXTRACT:
            self._extract_single(extraction_info)

    def _show_change_archive_dialog(self, extraction_info: ExtractionInfo):
        """Show dialog to link an archive to a mod."""
        archive_path = select_archive_file(self, self._download_path)
        if archive_path:
            self.state_manager.add_custom_archive(extraction_info.mod_id, archive_path)
            self._refresh_extractions_of(extraction_info.mod_id)

    def _show_archive_not_found_dialog(self, extraction_info: ExtractionInfo):
        """Show dialog when archive file is not found."""
        msg = QMessageBox(self)
        msg.setWindowTitle(tr("page.extraction.archive_not_found_title"))
        msg.setIcon(QMessageBox.Icon.Warning)
        msg.setText(
            tr(
                "page.extraction.archive_not_found_text",
                filename=extraction_info.archive_path.name,
            )
        )

        btn_change = msg.addButton(
            tr("page.extraction.btn_change_archive"), QMessageBox.ButtonRole.AcceptRole
        )
        msg.addButton(QMessageBox.StandardButton.Cancel)

        msg.exec()

        if msg.clickedButton() == btn_change:
            self._show_change_archive_dialog(extraction_info)

    def _show_reextract_dialog(self, extraction_info: ExtractionInfo):
        """Show dialog to confirm re-extraction."""
        if self._confirm(
            tr("page.extraction.confirm_reextract_title"),
            tr("page.extraction.confirm_reextract_text", mod_name=extraction_info.mod_name),
            refuse_by_default=True,
        ):
            ExtractionPipeline.discard_preparation(extraction_info)
            self._update_extraction_status(
                extraction_info.extraction_id, ExtractionStatus.TO_EXTRACT
            )
            self._extract_single(extraction_info)

    def _show_context_menu(self, pos):
        """Show context menu on extraction table."""
        extraction_id = self._extraction_table.key_at_pos(pos)
        extraction_info = self._extractions.get(extraction_id)
        if not extraction_info:
            return

        status = self._extraction_status.get(extraction_id, ExtractionStatus.TO_EXTRACT)
        has_custom = self.state_manager.has_custom_archive(extraction_info.mod_id)

        menu = QMenu(self)

        action_extract = None
        action_restore = None

        if status == ExtractionStatus.EXTRACTED and extraction_info.archive_path is not None:
            action_extract = menu.addAction(tr("page.extraction.context.reextract"))
        elif (
            status in [ExtractionStatus.TO_EXTRACT, ExtractionStatus.ERROR]
            and extraction_info.archive_path is not None
        ):
            action_extract = menu.addAction(tr("page.extraction.context.extract"))

        menu.addSeparator()

        action_change = menu.addAction(tr("page.extraction.context.change_archive"))

        if has_custom:
            action_restore = menu.addAction(tr("page.extraction.context.restore_archive"))

        action = menu.exec(self._extraction_table.viewport().mapToGlobal(pos))

        if not action:
            return

        if action == action_extract:
            if status == ExtractionStatus.EXTRACTED:
                self._show_reextract_dialog(extraction_info)
            else:
                self._extract_single(extraction_info)
        elif action == action_change:
            self._show_change_archive_dialog(extraction_info)
        elif action_restore and action == action_restore:
            self.state_manager.remove_custom_archive(extraction_info.mod_id)
            self._refresh_extractions_of(extraction_info.mod_id)

    # ========================================
    # UI Actions
    # ========================================

    def _update_extraction_status(
        self, extraction_id: str, status: ExtractionStatus, error_message: str | None = None
    ) -> None:
        """Record the status of an extraction and show it in its row."""
        self._extraction_status[extraction_id] = status

        if error_message and extraction_id in self._extractions:
            self._extractions[extraction_id].error_message = error_message

        status_item = self._extraction_table.item_of(extraction_id, COL_STATUS)
        if not status_item:
            return

        apply_status(
            status_item,
            tr(f"page.extraction.status.{status.value}"),
            self.STATUS_COLORS[status],
            error_message or "",
        )
        status_item.setData(Qt.ItemDataRole.UserRole, status.value)

    def _update_navigation_buttons(self) -> None:
        """Update navigation button states."""
        can_operate = not self._is_extracting
        self._btn_extract_all.setEnabled(can_operate)

        # Disable filter combo during extraction
        self._filter_combo.setEnabled(can_operate)

        self.notify_navigation_changed()

    # ========================================
    # BasePage Implementation
    # ========================================

    def get_page_id(self) -> str:
        """Get unique page identifier."""
        return "extraction"

    def get_page_title(self) -> str:
        """Get page title for display."""
        return tr("page.extraction.title")

    def get_additional_buttons(self) -> list[QPushButton]:
        """Get additional buttons."""
        return [self._btn_extract_all]

    def can_go_to_next_page(self) -> bool:
        """Check if can proceed to next page."""
        if self._is_extracting or not self._extractions:
            return False

        # All extractions must be extracted successfully
        # FIXME: Authorize MISSING_ARCHIVE temporary
        return all(
            status in [ExtractionStatus.EXTRACTED, ExtractionStatus.MISSING_ARCHIVE]
            for status in self._extraction_status.values()
        )

    def can_go_to_previous_page(self) -> bool:
        """Check if can proceed to next page."""
        return not self._is_extracting

    def on_page_shown(self) -> None:
        """Called when page becomes visible."""
        super().on_page_shown()
        download_path = self.state_manager.get_download_folder()
        if download_path:
            self._download_path = Path(download_path)
            self._load_extractions()

    def request_shutdown(self) -> None:
        """Stop the extraction between two archives."""
        super().request_shutdown()
        if self._extraction_worker:
            self._extraction_worker.cancel()

    def on_page_hidden(self) -> None:
        """Called when page becomes hidden."""
        super().on_page_hidden()

        if self._extraction_worker and self._extraction_worker.isRunning():
            self._extraction_worker.cancel()

    def retranslate_ui(self) -> None:
        """Update UI text for language change."""
        self._table_panel.retranslate()
        self._btn_extract_all.setText(tr("page.extraction.btn_extract_all"))

        self._filter_combo.set_entries(
            [
                (tr("page.extraction.filter.all"), None),
                (tr("page.extraction.filter.to_extract"), ExtractionStatus.TO_EXTRACT),
                (tr("page.extraction.filter.extracted"), ExtractionStatus.EXTRACTED),
                (tr("page.extraction.filter.error"), ExtractionStatus.ERROR),
                (
                    tr("page.extraction.filter.missing_archive"),
                    ExtractionStatus.MISSING_ARCHIVE,
                ),
                (
                    tr("page.extraction.filter.archive_not_found"),
                    ExtractionStatus.ARCHIVE_NOT_FOUND,
                ),
            ]
        )

        self._refresh_extraction_table()
