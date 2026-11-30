from collections.abc import Callable
from datetime import datetime
import logging
from pathlib import Path
import shutil

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QHelpEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidgetItem,
    QToolTip,
    QVBoxLayout,
)

from constants import (
    COLOR_ERROR,
    COLOR_STATUS_COMPLETE,
    COLOR_STATUS_NONE,
    COLOR_WARNING,
    MARGIN_STANDARD,
    SPACING_LARGE,
    SPACING_SMALL,
)
from core.BackupInfo import BackupInfo, BackupStatus
from core.BackupManager import BackupManager
from core.BackupNames import BackupNames
from core.File import format_size
from core.StateManager import StateManager
from core.TranslationManager import tr
from ui.pages.BasePage import BasePage
from ui.widgets.BackupDetailsDialog import BackupDetailsDialog
from ui.widgets.HoverTableWidget import HoverTableWidget
from ui.widgets.SortValueTableItem import SortValueTableItem

logger = logging.getLogger(__name__)

# ============================================================================
# Constants
# ============================================================================

COL_BACKUP_NAME = 0
COL_GAME_CODE = 1
COL_DATE = 2
COL_SIZE = 3
COL_MODDED = 4
COL_STATUS = 5
COLUMN_COUNT = 6


# ============================================================================
# Worker Threads
# ============================================================================


class BackupSizeCalculatorWorker(QThread):
    """Worker thread for calculating backup size."""

    completed = Signal(object, bool)  # size_bytes, is_modded

    def __init__(self, manager: BackupManager, game_path: Path):
        super().__init__()
        self._manager = manager
        self._game_path = game_path

    def run(self) -> None:
        """Calculate backup size."""
        try:
            is_modded = self._manager.is_game_modded(self._game_path)
            size = self._manager.calculate_backup_size(self._game_path)
            self.completed.emit(size, is_modded)
        except Exception as e:
            logger.error(f"Error calculating backup size: {e}")
            self.completed.emit(0, False)


class BackupCreationWorker(QThread):
    """Worker thread for creating backups."""

    progress = Signal(str, int, int)  # message, current, total
    completed = Signal(bool, str)  # success, message

    def __init__(
        self,
        manager: BackupManager,
        game_code: str,
        game_name: str,
        game_path: Path,
        custom_name: str,
        notes: str,
    ):
        super().__init__()
        self._manager = manager
        self._game_code = game_code
        self._game_name = game_name
        self._game_path = game_path
        self._custom_name = custom_name
        self._notes = notes

    def run(self) -> None:
        """Run backup creation."""
        try:
            success, backup_info, error = self._manager.create_backup(
                self._game_code,
                self._game_name,
                self._game_path,
                self.progress.emit,
                custom_name=self._custom_name,
                notes=self._notes,
            )

            if success:
                self.completed.emit(True, tr("page.backup.backup_created_successfully"))
            else:
                self.completed.emit(False, error)

        except Exception as e:
            logger.error(f"Error creating backup: {e}")
            self.completed.emit(False, str(e))


class BackupValidationWorker(QThread):
    """Verify snapshot hashes off the UI thread and emit the result."""

    completed = Signal(bool, str)

    def __init__(self, manager: BackupManager, backup_id: str) -> None:
        super().__init__()
        self._manager: BackupManager = manager
        self._backup_id: str = backup_id

    def run(self) -> None:
        try:
            self.completed.emit(*self._manager.validate_backup(self._backup_id))
        except Exception as e:
            # Always answer so the page leaves its locked state
            logger.error(f"Error validating backup: {e}")
            self.completed.emit(False, str(e))


class BackupRestorationWorker(QThread):
    """Worker thread for restoring backups."""

    progress = Signal(str, int, int)  # message, current, total
    completed = Signal(bool, Path, str)  # success, removed_dir, error message

    def __init__(self, manager: BackupManager, backup_id: str, game_path: Path):
        super().__init__()
        self._manager = manager
        self._backup_id = backup_id
        self._game_path = game_path

    def run(self) -> None:
        """Run backup restoration."""
        try:
            success, removed_dir, error = self._manager.restore_backup(
                self._backup_id, self._game_path, self.progress.emit
            )
            self.completed.emit(success, removed_dir, error)

        except Exception as e:
            logger.error(f"Error restoring backup: {e}")
            self.completed.emit(False, None, str(e))


# ============================================================================
# Backup Page
# ============================================================================


class BackupPage(BasePage):
    """Page for managing game backups."""

    STATUS_COLORS = {
        BackupStatus.VALID: QColor(COLOR_STATUS_COMPLETE),
        BackupStatus.CORRUPTED: QColor(COLOR_ERROR),
        BackupStatus.INCOMPLETE: QColor(COLOR_WARNING),
    }

    def __init__(self, state_manager: StateManager):
        """Initialize backup page.

        Args:
            state_manager: Application state manager
        """
        super().__init__(state_manager)

        self._backup_manager = BackupManager()
        self._game_manager = self.state_manager.get_game_manager()

        # Tracking
        self._backups: dict[str, BackupInfo] = {}
        self._is_operating = False
        self._worker: QThread | None = None
        self._modded_games: set[str] = set()
        self._selected_backup_id: str | None = None

        # UI components
        self._backup_table: HoverTableWidget | None = None
        self._filter_combo: QComboBox | None = None
        self._btn_create_backup: QPushButton | None = None
        self._btn_restore: QPushButton | None = None
        self._btn_edit: QPushButton | None = None
        self._btn_delete: QPushButton | None = None
        self._progress_bar: QProgressBar | None = None
        self._warning_label: QLabel | None = None

        self._create_widgets()
        self._create_additional_buttons()

        logger.info("BackupPage initialized")

    def _create_widgets(self) -> None:
        """Create page UI layout."""
        layout = QVBoxLayout(self)
        layout.setSpacing(SPACING_LARGE)
        layout.setContentsMargins(
            MARGIN_STANDARD, MARGIN_STANDARD, MARGIN_STANDARD, MARGIN_STANDARD
        )

        vlayout = QVBoxLayout()
        vlayout.setSpacing(SPACING_SMALL)
        vlayout.setContentsMargins(0, 0, 0, 0)

        # Header
        header_layout = QHBoxLayout()
        header_layout.setSpacing(SPACING_SMALL)

        self._title_label = self._create_section_title()
        header_layout.addWidget(self._title_label)
        header_layout.addStretch()

        # Game filter
        filter_label = QLabel()
        header_layout.addWidget(filter_label)
        self._filter_label = filter_label

        self._filter_combo = QComboBox()
        self._filter_combo.currentIndexChanged.connect(self._refresh_backup_table)
        header_layout.addWidget(self._filter_combo)

        vlayout.addLayout(header_layout)

        # Warning label for modded games
        self._warning_label = QLabel()
        self._warning_label.setWordWrap(True)
        self._warning_label.setObjectName("warning")
        self._warning_label.setVisible(False)
        vlayout.addWidget(self._warning_label)

        # Backup table
        self._backup_table = HoverTableWidget()
        self._backup_table.setColumnCount(COLUMN_COUNT)
        self._backup_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._backup_table.customContextMenuRequested.connect(self._show_context_menu)
        self._backup_table.itemSelectionChanged.connect(self._on_selection_changed)
        self._backup_table.itemDoubleClicked.connect(
            lambda: self._restore_selected_backup() if self._selected_backup_id else None
        )
        # Install event filter for tooltips on entire rows
        self._backup_table.viewport().installEventFilter(self)

        header = self._backup_table.horizontalHeader()
        header.setSectionResizeMode(COL_BACKUP_NAME, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(COL_GAME_CODE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(COL_DATE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(COL_SIZE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(COL_MODDED, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(COL_STATUS, QHeaderView.ResizeMode.ResizeToContents)

        vlayout.addWidget(self._backup_table, stretch=1)

        layout.addLayout(vlayout)

        # Progress bar
        self._progress_bar = QProgressBar()
        self._progress_bar.setVisible(False)
        self._progress_bar.setTextVisible(True)
        layout.addWidget(self._progress_bar)

    def _create_additional_buttons(self) -> None:
        """Create additional action buttons."""
        self._btn_create_backup = self._create_action_button(self._create_backup)

        self._btn_restore = QPushButton()
        self._btn_restore.setEnabled(False)
        self._btn_restore.clicked.connect(self._restore_selected_backup)

        self._btn_edit = QPushButton()
        self._btn_edit.setEnabled(False)
        self._btn_edit.clicked.connect(self._edit_selected_backup)

        self._btn_delete = QPushButton()
        self._btn_delete.setEnabled(False)
        self._btn_delete.clicked.connect(self._delete_selected_backup)

    # ========================================
    # Event Filter for Tooltips
    # ========================================

    def eventFilter(self, obj, event) -> bool:
        """Event filter to show tooltips on entire table rows.

        Args:
            obj: Object that triggered event
            event: Event

        Returns:
            True if event handled
        """
        if obj == self._backup_table.viewport() and event.type() == event.Type.ToolTip:
            help_event = QHelpEvent(event)
            pos = help_event.pos()
            row = self._backup_table.rowAt(pos.y())
            col = self._backup_table.columnAt(pos.x())

            # Don't show tooltip on actions column
            if row >= 0 and col >= 0:
                backup_id_item = self._backup_table.item(row, COL_BACKUP_NAME)
                if backup_id_item:
                    backup_id = backup_id_item.data(Qt.ItemDataRole.UserRole)
                    backup_info = self._backups.get(backup_id)
                    if backup_info and backup_info.notes:
                        QToolTip.showText(help_event.globalPos(), backup_info.notes)
                        return True

        return super().eventFilter(obj, event)

    # ========================================
    # Loading & Display
    # ========================================

    def _load_backups(self) -> None:
        """Load backups for selected game sequences."""
        self._backups.clear()
        self._modded_games.clear()

        self._backup_manager.set_backup_root(self.state_manager.get_backup_folder())

        selected_game = self.state_manager.get_selected_game()
        game_def = self._game_manager.get(selected_game)
        game_codes = game_def.sequence_games()

        for game_code in game_codes:
            game_path = self.state_manager.get_game_path(game_code)
            if (
                game_path
                and game_path.exists()
                and self._backup_manager.is_game_modded(game_path)
            ):
                self._modded_games.add(game_code)

        backups = self._backup_manager.list_backups(game_codes)
        for backup in backups:
            self._backups[backup.backup_id] = backup

        self._refresh_backup_table()
        self._update_filter_combo(set(game_codes))
        self._update_modded_warning()

        logger.info(f"Loaded {len(self._backups)} backups")

    def _update_filter_combo(self, game_codes: set[str]) -> None:
        """Update filter combo with game codes.

        Args:
            game_codes: Set of game codes
        """
        if len(game_codes) > 1:
            current = self._filter_combo.currentData()
            self._filter_label.setVisible(True)
            self._filter_combo.setVisible(True)
            self._filter_combo.blockSignals(True)
            self._filter_combo.clear()
            self._filter_combo.addItem(tr("page.backup.filter.all"), None)

            for game_code in sorted(game_codes):
                game_def = self._game_manager.get(game_code)
                if game_def:
                    self._filter_combo.addItem(game_def.name, game_code)

            for i in range(self._filter_combo.count()):
                if self._filter_combo.itemData(i) == current:
                    self._filter_combo.setCurrentIndex(i)
                    break

            self._filter_combo.blockSignals(False)
        else:
            self._filter_label.setVisible(False)
            self._filter_combo.setVisible(False)

    def _update_modded_warning(self) -> None:
        """Update warning label if games are modded."""
        if self._modded_games:
            game_names = []
            for game_code in self._modded_games:
                game = self._game_manager.get(game_code)
                if game:
                    game_names.append(game.name)

            warning_text = tr("page.backup.warning_modded_games", games=", ".join(game_names))
            self._warning_label.setText(warning_text)
            self._warning_label.setVisible(True)
        else:
            self._warning_label.setVisible(False)

    def _refresh_backup_table(self) -> None:
        """Refresh the backup table display."""
        if not self._backup_table:
            return

        self._selected_backup_id = None
        self._backup_table.setSortingEnabled(False)
        self._backup_table.setRowCount(0)
        self._update_navigation_buttons()

        filter_game = self._filter_combo.currentData() if self._filter_combo else None

        row = 0
        for backup_id, backup_info in self._backups.items():
            if filter_game and backup_info.game_code != filter_game:
                continue

            self._backup_table.insertRow(row)

            # Column 0: Backup name (display name or ID)
            name_item = QTableWidgetItem(backup_info.display_name)
            name_item.setData(Qt.ItemDataRole.UserRole, backup_id)
            self._backup_table.setItem(row, COL_BACKUP_NAME, name_item)

            # Column 1: Game code
            code_item = QTableWidgetItem(backup_info.game_code)
            self._backup_table.setItem(row, COL_GAME_CODE, code_item)

            # Column 2: Date
            date_item = SortValueTableItem(
                self._format_date(backup_info.creation_date), backup_info.creation_date
            )
            self._backup_table.setItem(row, COL_DATE, date_item)

            # Column 3: Size
            size_item = SortValueTableItem(
                format_size(backup_info.total_size), backup_info.total_size
            )
            self._backup_table.setItem(row, COL_SIZE, size_item)

            # Column 4: Modded
            modded_text = (
                tr("page.backup.yes") if backup_info.is_modded else tr("page.backup.no")
            )
            modded_item = QTableWidgetItem(modded_text)
            modded_item.setData(Qt.ItemDataRole.UserRole, backup_info.is_modded)
            if backup_info.is_modded:
                modded_item.setForeground(QColor(COLOR_WARNING))
            self._backup_table.setItem(row, COL_MODDED, modded_item)

            # Column 5: Status
            status_text = tr(f"page.backup.status.{backup_info.status.value}")
            status_item = QTableWidgetItem(status_text)
            status_item.setData(Qt.ItemDataRole.UserRole, backup_info.status.value)
            color = self.STATUS_COLORS.get(backup_info.status, QColor(COLOR_STATUS_NONE))
            status_item.setForeground(color)
            self._backup_table.setItem(row, COL_STATUS, status_item)

            row += 1

        self._backup_table.setSortingEnabled(True)
        self._backup_table.sortItems(COL_DATE, Qt.SortOrder.DescendingOrder)

    # ========================================
    # Actions
    # ========================================

    def _create_backup(self) -> None:
        """Create a new backup."""
        if self._is_operating:
            return

        selected_game = self.state_manager.get_selected_game()
        game_def = self._game_manager.get(selected_game)
        game_codes = game_def.sequence_games()

        # Select game to backup
        selected_code = None
        if len(game_codes) == 1:
            selected_code = game_codes[0]
        else:
            # Show selection dialog
            game_names = [self._game_manager.get(code).name for code in game_codes]
            selected_name, ok = QInputDialog.getItem(
                self,
                tr("page.backup.select_game_title"),
                tr("page.backup.select_game_message"),
                game_names,
                0,
                False,
            )
            if ok:
                idx = game_names.index(selected_name)
                selected_code = game_codes[idx]

        if not selected_code:
            return

        game = self._game_manager.get(selected_code)
        game_path = self.state_manager.get_game_path(selected_code)

        calculator = BackupSizeCalculatorWorker(self._backup_manager, game_path)
        self._progress_bar.setFormat(tr("page.backup.calculating_size"))
        self._begin_operation(
            calculator,
            lambda size, is_modded: self._on_size_calculated(
                size, is_modded, selected_code, game.name, game_path
            ),
            critical=False,
        )

    def _restore_selected_backup(self) -> None:
        """Restore the selected backup."""
        if self._selected_backup_id:
            self._restore_backup(self._selected_backup_id)

    def _edit_selected_backup(self) -> None:
        """Edit the selected backup."""
        if self._selected_backup_id:
            self._edit_backup(self._selected_backup_id)

    def _delete_selected_backup(self) -> None:
        """Delete the selected backup."""
        if self._selected_backup_id:
            self._delete_backup(self._selected_backup_id)

    def _on_size_calculated(
        self,
        backup_size: int | object,
        is_modded: bool,
        game_code: str,
        game_name: str,
        game_path: Path,
    ) -> None:
        """Handle size calculation completion.

        Args:
            backup_size: Calculated backup size in bytes
            is_modded: Whether game is modded
            game_code: Game code
            game_name: Game name
            game_path: Game path
        """
        self._end_operation()

        if self._closing:
            return
        backup_size = int(backup_size)

        if backup_size == 0:
            QMessageBox.critical(
                self,
                tr("page.backup.error_title"),
                tr("page.backup.error_calculating_size"),
            )
            return

        free_space = self._backup_manager.get_free_space()
        if not self._has_enough_space(backup_size, free_space):
            return
        details = self._ask_backup_details(game_name, is_modded, backup_size, free_space)
        if not details:
            return

        custom_name, notes = details
        worker = BackupCreationWorker(
            self._backup_manager, game_code, game_name, game_path, custom_name, notes
        )
        worker.started.connect(self._on_operation_started)
        worker.progress.connect(self._on_backup_progress)
        self._begin_operation(worker, self._on_backup_created)

        logger.info(f"Starting backup creation for {game_code}")

    def _has_enough_space(self, backup_size: int, free_space: int) -> bool:
        """Warn the user and return False when the backup would not fit on disk.

        Args:
            backup_size: Backup size in bytes
            free_space: Free space on the backup drive in bytes

        Returns:
            True if the backup fits
        """
        free_gb = free_space / (1024**3)
        size_gb = backup_size / (1024**3)

        if free_gb > size_gb:
            return True

        QMessageBox.warning(
            self,
            tr("page.backup.warning_title"),
            tr(
                "page.backup.warning_low_disk_space",
                space=f"{free_gb:.1f}",
                size=f"{size_gb:.1f}",
            ),
        )
        return False

    def _ask_backup_details(
        self, game_name: str, is_modded: bool, backup_size: int, free_space: int
    ) -> tuple[str, str] | None:
        """Ask the user to confirm the backup creation, name it and describe it.

        The suggested name holds the date, so accepting it never repeats the
        name of an earlier backup.

        Args:
            game_name: Game name
            is_modded: Whether game is modded
            backup_size: Backup size in bytes
            free_space: Free space on the backup drive in bytes

        Returns:
            Custom name and notes, or None if the user cancelled
        """
        modded_status = tr("page.backup.modded") if is_modded else tr("page.backup.vanilla")
        summary = tr(
            "page.backup.confirm_create_message",
            game=game_name,
            status=modded_status,
            size=f"{backup_size / (1024**3):.2f}",
            free=f"{free_space / (1024**3):.1f}",
        )

        suggested_name = tr(
            "page.backup.suggested_name",
            game=game_name,
            status=modded_status,
            date=self._format_date(datetime.now()),
        )

        dialog = BackupDetailsDialog(
            self,
            tr("page.backup.confirm_create_title"),
            tr("page.backup.btn_confirm_create"),
            self._used_backup_names(),
            summary=summary,
            name=suggested_name,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return dialog.get_name(), dialog.get_notes()

    def _on_selection_changed(self) -> None:
        """Handle backup selection change."""
        selected_rows = self._backup_table.selectionModel().selectedRows()

        if selected_rows and not self._is_operating:
            row = selected_rows[0].row()
            backup_id_item = self._backup_table.item(row, COL_BACKUP_NAME)
            if backup_id_item:
                self._selected_backup_id = backup_id_item.data(Qt.ItemDataRole.UserRole)
                self._update_action_buttons(True)
                return

        self._selected_backup_id = None
        self._update_action_buttons(False)

    def _update_action_buttons(self, enabled: bool) -> None:
        """Update state of action buttons.

        Args:
            enabled: Whether buttons should be enabled
        """
        self._btn_restore.setEnabled(enabled)
        self._btn_edit.setEnabled(enabled)
        self._btn_delete.setEnabled(enabled)

    def _restore_backup(self, backup_id: str) -> None:
        """Restore a backup.

        Args:
            backup_id: Backup ID
        """
        backup_info = self._operable_backup(backup_id)
        if not backup_info:
            return

        game = self._game_manager.get(backup_info.game_code)

        response = QMessageBox.question(
            self,
            tr("page.backup.confirm_restore_title"),
            tr(
                "page.backup.confirm_restore_message",
                game=game.name,
                name=backup_info.display_name,
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if response != QMessageBox.StandardButton.Yes:
            return

        game_path = self.state_manager.get_game_path(backup_info.game_code)
        worker = BackupRestorationWorker(self._backup_manager, backup_id, game_path)
        worker.started.connect(self._on_operation_started)
        worker.progress.connect(self._on_backup_progress)
        self._begin_operation(
            worker,
            lambda success, removed_dir, error: self._on_backup_restored(
                backup_info, game.name, success, removed_dir, error
            ),
        )

        logger.info(f"Starting backup restoration: {backup_id}")

    def _delete_backup(self, backup_id: str) -> None:
        """Delete a backup.

        Args:
            backup_id: Backup ID
        """
        backup_info = self._operable_backup(backup_id)
        if not backup_info:
            return

        response = QMessageBox.question(
            self,
            tr("page.backup.confirm_delete_title"),
            tr("page.backup.confirm_delete_message", name=backup_info.display_name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if response != QMessageBox.StandardButton.Yes:
            return

        success, error = self._backup_manager.delete_backup(backup_id)

        if success:
            del self._backups[backup_id]
            self._refresh_backup_table()
            QMessageBox.information(
                self,
                tr("page.backup.success_title"),
                tr("page.backup.backup_deleted_successfully"),
            )
        else:
            QMessageBox.critical(self, tr("page.backup.error_title"), error)

        logger.info(f"Deleted backup: {backup_id}")

    def _edit_backup(self, backup_id: str) -> None:
        """Edit backup name and notes.

        Args:
            backup_id: Backup ID
        """
        backup_info = self._operable_backup(backup_id)
        if not backup_info:
            return

        dialog = BackupDetailsDialog(
            self,
            tr("page.backup.edit_title"),
            tr("button.ok"),
            self._used_backup_names(backup_id),
            name=backup_info.custom_name,
            name_placeholder=backup_info.backup_id,
            notes=backup_info.notes,
        )

        if dialog.exec() == QDialog.DialogCode.Accepted:
            custom_name = dialog.get_name()
            notes = dialog.get_notes()

            success, error = self._backup_manager.update_backup_metadata(
                backup_id, custom_name, notes
            )

            if success:
                backup_info.custom_name = custom_name
                backup_info.notes = notes
                self._refresh_backup_table()
            else:
                QMessageBox.critical(self, tr("page.backup.error_title"), error)

    @staticmethod
    def _format_date(date: datetime) -> str:
        """Format a backup creation date in the interface language."""
        return date.strftime(tr("page.backup.date_format"))

    def _used_backup_names(self, excluding_backup_id: str | None = None) -> BackupNames:
        """Return the names of the backups of the selected installation's games.

        Args:
            excluding_backup_id: Backup being renamed, whose name is ignored

        Returns:
            Names in use
        """
        game_def = self._game_manager.get(self.state_manager.get_selected_game())
        return BackupNames(
            self._backups.values(), game_def.sequence_games(), excluding_backup_id
        )

    def _validate_backup(self, backup_id: str) -> None:
        """Validate a backup's integrity.

        Args:
            backup_id: Backup ID
        """
        if self._is_operating:
            return

        worker = BackupValidationWorker(self._backup_manager, backup_id)
        self._begin_operation(worker, self._on_backup_validated, indeterminate=True)

    def _on_backup_validated(self, is_valid: bool, error: str) -> None:
        self._end_operation()

        if self._closing:
            return
        if is_valid:
            QMessageBox.information(
                self,
                tr("page.backup.success_title"),
                tr("page.backup.backup_valid"),
            )
        else:
            QMessageBox.warning(
                self,
                tr("page.backup.warning_title"),
                tr("page.backup.backup_invalid", error=error),
            )

    def _open_in_explorer(self, backup_id: str) -> None:
        """Open backup directory in file explorer.

        Args:
            backup_id: Backup ID
        """
        backup_info = self._backups.get(backup_id)
        if backup_info:
            backup_root = self.state_manager.get_backup_folder()
            if backup_root:
                backup_dir = backup_info.get_backup_dir(Path(backup_root))
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(backup_dir)))

    # ========================================
    # Context Menu
    # ========================================

    def _show_context_menu(self, position) -> None:
        """Show context menu for backup row.

        Args:
            position: Menu position
        """
        if self._is_operating:
            return

        item = self._backup_table.itemAt(position)
        if not item:
            return

        row = item.row()
        backup_id_item = self._backup_table.item(row, COL_BACKUP_NAME)
        if not backup_id_item:
            return

        backup_id = backup_id_item.data(Qt.ItemDataRole.UserRole)

        menu = QMenu(self)

        action_restore = menu.addAction(tr("page.backup.context_restore"))
        action_restore.triggered.connect(lambda: self._restore_backup(backup_id))

        action_edit = menu.addAction(tr("page.backup.context_edit"))
        action_edit.triggered.connect(lambda: self._edit_backup(backup_id))

        action_validate = menu.addAction(tr("page.backup.context_validate"))
        action_validate.triggered.connect(lambda: self._validate_backup(backup_id))

        action_open = menu.addAction(tr("page.backup.context_open_folder"))
        action_open.triggered.connect(lambda: self._open_in_explorer(backup_id))

        menu.addSeparator()

        action_delete = menu.addAction(tr("page.backup.context_delete"))
        action_delete.triggered.connect(lambda: self._delete_backup(backup_id))

        menu.exec(self._backup_table.viewport().mapToGlobal(position))

    # ========================================
    # Operation Lifecycle
    # ========================================

    def _operable_backup(self, backup_id: str) -> BackupInfo | None:
        """Return the backup an action may act on, or None while busy or if unknown.

        Args:
            backup_id: Backup ID

        Returns:
            Backup info, or None if no action is possible
        """
        if self._is_operating:
            return None
        return self._backups.get(backup_id)

    def _begin_operation(
        self,
        worker: QThread,
        on_completed: Callable[..., None],
        *,
        indeterminate: bool = False,
        critical: bool = True,
    ) -> None:
        """Lock the page, show the progress bar and start a long-running worker.

        Args:
            worker: Worker exposing a ``completed`` signal
            on_completed: Slot receiving the worker's result
            indeterminate: Whether the progress bar shows a busy indicator
            critical: Whether closing the application must be confirmed while it runs
        """
        self._is_operating = True
        self._update_navigation_buttons()

        self._progress_bar.setVisible(True)
        if indeterminate:
            self._progress_bar.setRange(0, 0)
        else:
            self._progress_bar.setRange(0, 100)
            self._progress_bar.setValue(0)

        self._worker = worker
        worker.completed.connect(on_completed)
        self.start_task(worker, critical=critical)

    def _end_operation(self) -> None:
        """Unlock the page once the running worker has reported its result."""
        self._is_operating = False
        self._worker = None
        self._progress_bar.setVisible(False)
        self._update_navigation_buttons()

    # ========================================
    # Worker Callbacks
    # ========================================

    def _on_operation_started(self) -> None:
        """Handle operation start."""

    def _on_backup_progress(self, message: str, current: int, total: int) -> None:
        """Handle backup/restore progress update.

        Args:
            message: Progress message
            current: Current progress
            total: Total items
        """
        if total > 0:
            percent = int((current / total) * 100)
            self._progress_bar.setValue(percent)
            self._progress_bar.setFormat(f"{message} ({percent}%)")
        else:
            self._progress_bar.setFormat(message)

    def _on_backup_created(self, success: bool, message: str) -> None:
        """Handle backup creation completion.

        Args:
            success: Whether operation succeeded
            message: Result message
        """
        self._end_operation()

        if self._closing:
            return
        if success:
            self._load_backups()
            QMessageBox.information(self, tr("page.backup.success_title"), message)
        else:
            QMessageBox.critical(self, tr("page.backup.error_title"), message)

    def _on_backup_restored(
        self,
        backup_info: BackupInfo,
        game_name: str,
        success: bool,
        removed_dir: Path | None,
        error: str,
    ) -> None:
        """Handle backup restoration completion.

        Args:
            backup_info: Restored backup
            game_name: Name of the restored game
            success: Whether operation succeeded
            removed_dir: Directory holding the game files replaced by the restoration
            error: Error message when the restoration failed
        """
        self._end_operation()

        if self._closing:
            return
        if not success:
            QMessageBox.critical(self, tr("page.backup.restore_failed_title"), error)
            return

        moved_files_dir = removed_dir if removed_dir and removed_dir.exists() else None
        if self._confirm_restore_complete(backup_info, game_name, moved_files_dir):
            self._delete_moved_files(moved_files_dir)

        self._load_backups()

    def _confirm_restore_complete(
        self, backup_info: BackupInfo, game_name: str, moved_files_dir: Path | None
    ) -> bool:
        """Report the completed restoration in a single message.

        When the replaced game files were kept aside, the same message offers
        to delete them.

        Args:
            backup_info: Restored backup
            game_name: Name of the restored game
            moved_files_dir: Directory holding the replaced game files, if any

        Returns:
            True if the user asked to delete the replaced game files
        """
        message = tr(
            "page.backup.restore_complete_message",
            name=backup_info.display_name,
            game=game_name,
        )

        dialog = QMessageBox(self)
        dialog.setIcon(QMessageBox.Icon.Information)
        dialog.setWindowTitle(tr("page.backup.restore_complete_title"))

        if not moved_files_dir:
            dialog.setText(message)
            dialog.addButton(tr("button.ok"), QMessageBox.ButtonRole.AcceptRole)
            dialog.exec()
            return False

        moved_files = tr("page.backup.restore_moved_files", path=str(moved_files_dir))
        dialog.setText(f"{message}\n\n{moved_files}")
        delete_button = dialog.addButton(
            tr("page.backup.btn_delete_moved_files"), QMessageBox.ButtonRole.DestructiveRole
        )
        keep_button = dialog.addButton(
            tr("page.backup.btn_keep_moved_files"), QMessageBox.ButtonRole.RejectRole
        )
        dialog.setDefaultButton(keep_button)
        dialog.exec()
        return dialog.clickedButton() == delete_button

    def _delete_moved_files(self, moved_files_dir: Path) -> None:
        """Delete the game files replaced by a restoration, reporting only a failure.

        Args:
            moved_files_dir: Directory holding the replaced game files
        """
        try:
            shutil.rmtree(moved_files_dir)
            logger.info(f"Deleted moved game files: {moved_files_dir}")
        except OSError as e:
            logger.error(f"Cannot delete moved game files {moved_files_dir}: {e}")
            QMessageBox.warning(
                self,
                tr("page.backup.warning_title"),
                tr("page.backup.cleanup_failed", error=str(e)),
            )

    # ========================================
    # UI Updates
    # ========================================

    def _update_navigation_buttons(self) -> None:
        """Update navigation button states."""
        can_operate = not self._is_operating
        self._btn_create_backup.setEnabled(can_operate)
        self._filter_combo.setEnabled(can_operate)

        if self._is_operating:
            self._update_action_buttons(False)
        else:
            self._update_action_buttons(self._selected_backup_id is not None)

        self.notify_navigation_changed()

    # ========================================
    # BasePage Implementation
    # ========================================

    def get_page_id(self) -> str:
        """Get unique page identifier."""
        return "backup"

    def get_page_title(self) -> str:
        """Get page title for display."""
        return tr("page.backup.title")

    def get_additional_buttons(self) -> list[QPushButton]:
        """Get additional buttons."""
        return [self._btn_create_backup, self._btn_restore, self._btn_edit, self._btn_delete]

    def can_go_to_next_page(self) -> bool:
        """Check if can proceed to next page."""
        if self._is_operating:
            return False

        # Cannot proceed if any game is modded (needs clean backup)
        return not self._modded_games

    def can_go_to_previous_page(self) -> bool:
        """Check if can go to previous page."""
        return not self._is_operating

    def on_page_shown(self) -> None:
        """Called when page becomes visible."""
        super().on_page_shown()
        self._load_backups()

    def on_page_hidden(self) -> None:
        """Called when page becomes hidden."""
        super().on_page_hidden()

    def retranslate_ui(self) -> None:
        """Update UI text for language change."""
        self._title_label.setText(tr("page.backup.title"))
        self._filter_label.setText(tr("page.backup.filter_label"))
        self._btn_create_backup.setText(tr("page.backup.btn_create_backup"))
        self._btn_restore.setText(tr("page.backup.btn_restore"))
        self._btn_edit.setText(tr("page.backup.btn_edit"))
        self._btn_delete.setText(tr("page.backup.btn_delete"))

        # Update table headers
        self._backup_table.setHorizontalHeaderLabels(
            [
                tr("page.backup.col_backup_name"),
                tr("page.backup.col_game_code"),
                tr("page.backup.col_date"),
                tr("page.backup.col_size"),
                tr("page.backup.col_modded"),
                tr("page.backup.col_status"),
            ]
        )

        self._refresh_backup_table()
        self._update_modded_warning()
