"""Window of the standalone synchronization tool: the mods to check, then their synchronization."""

from __future__ import annotations

import logging

from PySide6.QtCore import QByteArray, Qt, QThread
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from core.TranslationManager import get_translator, tr
from ui.ButtonIcons import button_icon
from ui.widgets.LanguageSelector import LanguageSelector
from util.mod_sync.constants import MOD_SYNC_LANGUAGE_SETTING
from util.mod_sync.gui.background_tasks import GitHubQuotaWorker, ModListWorker, PinWorker
from util.mod_sync.gui.pin_dialog import PinDialog
from util.mod_sync.gui.sync_settings import ToolSettings, open_sync_settings
from util.mod_sync.gui.sync_settings_dialog import SyncSettingsDialog
from util.mod_sync.gui.sync_table import SyncTable
from util.mod_sync.gui.sync_worker import SyncWorker
from util.mod_sync.models.sync_progress import ModEntry
from util.mod_sync.models.sync_result import SyncStats
from util.mod_sync.processors.github_processor import GitHubQuota

# Window layout of the tool, remembered between sessions; the columns are kept
# under a new name since the check column was added
MOD_SYNC_GEOMETRY_SETTING = "window_geometry"
MOD_SYNC_COLUMNS_SETTING = "mod_table_columns"

# Default size of the window
MOD_SYNC_WINDOW_SIZE: tuple[int, int] = (1200, 760)


logger = logging.getLogger(__name__)


class ModSyncDialog(QDialog):
    """Synchronization of the mod definitions, followed mod by mod.

    The mods are listed when the window opens; the checked ones, or those
    shown, are then synchronized. The settings and the language of the tool
    cannot change while a run goes on. The GitHub quota left is read when
    the window opens, after each run and once the token changes. A mod
    pinned or unpinned from its row is synchronized at once.
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.worker: SyncWorker | None = None
        self.list_worker: ModListWorker | None = None
        self.quota_worker: GitHubQuotaWorker | None = None
        # Background reads replaced by a newer one, kept until they end
        self._finishing_workers: list[QThread] = []
        self._close_pending = False
        self._listed = False
        self.settings = open_sync_settings()
        self.tool_settings = ToolSettings.load(self.settings)
        self._github_text_key = "mod_sync.github.checking"
        self._github_text_args: dict[str, int] = {}

        self._setup_ui()
        self._restore_window_state()
        self.retranslate_ui()
        self._list_mods()
        self._check_github()

    # ========================================
    # UI CREATION
    # ========================================

    def _setup_ui(self) -> None:
        self.resize(*MOD_SYNC_WINDOW_SIZE)

        self.sync_table = SyncTable()
        self.sync_table.checks_changed.connect(self._refresh_run_buttons)
        self.sync_table.sync_requested.connect(self._start_sync)
        self.sync_table.pin_requested.connect(self._pin_mod)
        self.sync_table.unpin_requested.connect(self._unpin_mod)

        layout = QVBoxLayout(self)
        layout.addLayout(self._create_run_bar())
        layout.addWidget(self.sync_table, 1)

    def _create_run_bar(self) -> QHBoxLayout:
        """Run buttons, then the GitHub quota, the settings and the language of the tool."""
        self.sync_checked_button = QPushButton()
        self.sync_checked_button.setIcon(button_icon("fa6s.play"))
        self.sync_checked_button.clicked.connect(
            lambda: self._start_sync(self.sync_table.checked_mods())
        )
        self.sync_shown_button = QPushButton()
        self.sync_shown_button.clicked.connect(
            lambda: self._start_sync(self.sync_table.shown_mods())
        )

        self.stop_button = QPushButton()
        self.stop_button.setIcon(button_icon("fa6s.stop"))
        self.stop_button.clicked.connect(self._request_stop)
        self.stop_button.setEnabled(False)

        self.github_label = QLabel()
        self.settings_button = QToolButton()
        self.settings_button.setAutoRaise(True)
        self.settings_button.setIcon(button_icon("fa6s.gear"))
        self.settings_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_button.clicked.connect(self._edit_settings)

        translator = get_translator()
        self.language_selector = LanguageSelector(translator.get_available_languages())
        self.language_selector.show_language(translator.current_language)
        self.language_selector.language_changed.connect(self._on_language_selected)

        run_bar = QHBoxLayout()
        run_bar.addWidget(self.sync_checked_button)
        run_bar.addWidget(self.sync_shown_button)
        run_bar.addWidget(self.stop_button)
        run_bar.addStretch()
        run_bar.addWidget(self.github_label)
        run_bar.addWidget(self.settings_button)
        run_bar.addWidget(self.language_selector)
        return run_bar

    def retranslate_ui(self) -> None:
        self.setWindowTitle(tr("mod_sync.title"))
        stopping = self._is_running() and self.worker.stop_requested
        self.stop_button.setText(
            tr("mod_sync.stop.stopping") if stopping else tr("mod_sync.stop.button")
        )
        self.settings_button.setToolTip(tr("mod_sync.settings.title"))
        self.github_label.setText(tr(self._github_text_key, **self._github_text_args))
        self.language_selector.retranslate_ui()
        self.sync_table.retranslate_ui()
        self._refresh_run_buttons()

    def _on_language_selected(self, language: str) -> None:
        """Translate the tool at once and remember its language, apart from the application."""
        get_translator().set_language(language)
        self.settings.setValue(MOD_SYNC_LANGUAGE_SETTING, language)
        self.retranslate_ui()

    def _refresh_run_buttons(self) -> None:
        """Count what each button synchronizes; nothing starts before the mods are listed."""
        checked_count = len(self.sync_table.checked_mods())
        shown_count = len(self.sync_table.shown_mods())
        self.sync_checked_button.setText(tr("mod_sync.run.checked", count=checked_count))
        self.sync_shown_button.setText(tr("mod_sync.run.shown", count=shown_count))

        can_start = self._listed and not self._is_running()
        self.sync_checked_button.setEnabled(can_start and checked_count > 0)
        self.sync_shown_button.setEnabled(can_start and shown_count > 0)

    # ========================================
    # MODS AND SETTINGS
    # ========================================

    def _list_mods(self) -> None:
        """Read in the background the mods a run may process."""
        self.list_worker = ModListWorker(self.tool_settings.build_config())
        self.list_worker.stepped.connect(self.sync_table.list_progress)
        self.list_worker.listed.connect(self._on_mods_listed)
        self.list_worker.error.connect(self._on_list_error)
        self.list_worker.start()

    def _on_mods_listed(self, entries: list[ModEntry]) -> None:
        self._listed = True
        self.sync_table.set_mods(entries)
        self._refresh_run_buttons()

    def _on_list_error(self, error: str) -> None:
        self.sync_table.list_failed()
        QMessageBox.critical(
            self, tr("mod_sync.title"), tr("mod_sync.error.list_failed", error=error)
        )

    def _edit_settings(self) -> None:
        """Edit the settings of the tool; a changed token is checked at once."""
        github_status = tr(self._github_text_key, **self._github_text_args)
        dialog = SyncSettingsDialog(self.tool_settings, github_status, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        previous_token = self.tool_settings.github_token
        self.tool_settings = dialog.tool_settings()
        self.tool_settings.save(self.settings)
        if self.tool_settings.github_token != previous_token:
            self._check_github()

    # ========================================
    # PINS
    # ========================================

    def _pin_mod(self, entry: ModEntry) -> None:
        """Ask the reference a mod is pinned with, then synchronize the mod from it."""
        if self._is_running():
            return

        dialog = PinDialog(self.tool_settings.build_config(), entry, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._start_sync([entry.tp2_name])

    def _unpin_mod(self, tp2_name: str) -> None:
        """Download a mod from its sources again, synchronizing it once unpinned."""
        if self._is_running():
            return

        worker = PinWorker(self.tool_settings.build_config(), tp2_name, None)
        worker.done.connect(lambda: self._start_sync([tp2_name]))
        worker.failed.connect(self._on_unpin_failed)
        self._keep_until_finished(worker)
        worker.start()

    def _on_unpin_failed(self, error: str) -> None:
        QMessageBox.critical(
            self, tr("mod_sync.title"), tr("mod_sync.pin.unpin_failed", error=error)
        )

    # ========================================
    # GITHUB QUOTA
    # ========================================

    def _check_github(self) -> None:
        """Read the GitHub quota left with the current token, replacing a pending read."""
        if self.quota_worker is not None and self.quota_worker.isRunning():
            self.quota_worker.checked.disconnect()
            self.quota_worker.failed.disconnect()
            self._keep_until_finished(self.quota_worker)

        self._show_github("mod_sync.github.checking")
        self.quota_worker = GitHubQuotaWorker(self.tool_settings.github_token or None)
        self.quota_worker.checked.connect(self._on_quota_checked)
        self.quota_worker.failed.connect(self._on_quota_failed)
        self.quota_worker.start()

    def _on_quota_checked(self, quota: GitHubQuota) -> None:
        key = "mod_sync.github.quota" if quota.authenticated else "mod_sync.github.anonymous"
        self._show_github(key, remaining=quota.remaining, limit=quota.limit)

    def _on_quota_failed(self, token_rejected: bool) -> None:
        self._show_github(
            "mod_sync.github.rejected" if token_rejected else "mod_sync.github.unreachable"
        )

    def _show_github(self, key: str, **arguments: int) -> None:
        self._github_text_key = key
        self._github_text_args = arguments
        self.github_label.setText(tr(key, **arguments))

    def _keep_until_finished(self, worker: QThread) -> None:
        self._finishing_workers.append(worker)
        worker.finished.connect(lambda: self._finishing_workers.remove(worker))

    # ========================================
    # RUN
    # ========================================

    def _start_sync(self, tp2_names: list[str]) -> None:
        """Synchronize the given mods with the settings of the tool."""
        if not tp2_names or self._is_running():
            return

        config = self.tool_settings.build_config(frozenset(tp2_names))
        self.sync_table.start_run()

        self._close_pending = False
        self.worker = SyncWorker(config)
        self.worker.list_stepped.connect(self.sync_table.list_progress)
        self.worker.selection_made.connect(self.sync_table.show_mods)
        self.worker.mod_begun.connect(self.sync_table.mod_started)
        self.worker.step_changed.connect(self.sync_table.step_started)
        self.worker.step_percent.connect(self.sync_table.step_progress)
        self.worker.mod_done.connect(self.sync_table.mod_finished)
        self.worker.rules_written.connect(self.sync_table.rules_progress)
        self.worker.completed.connect(self._on_finished)
        self.worker.error.connect(self._on_error)
        self.worker.start()
        self._set_running(True)

    def _set_running(self, running: bool) -> None:
        """Lock what a run uses; only a running synchronization can be stopped."""
        self.stop_button.setEnabled(running)
        self.stop_button.setText(tr("mod_sync.stop.button"))
        self.settings_button.setEnabled(not running)
        self.language_selector.setEnabled(not running)
        self.sync_table.set_running(running)
        self._refresh_run_buttons()

    def _on_finished(self, stats: SyncStats) -> None:
        self._set_running(False)
        self.sync_table.finish_run(stats)
        self._check_github()

    def _on_error(self, error: str) -> None:
        self._set_running(False)
        self.sync_table.fail_run()
        QMessageBox.critical(
            self, tr("mod_sync.title"), tr("mod_sync.error.failed", error=error)
        )

    # ========================================
    # STOP AND CLOSE
    # ========================================

    def _request_stop(self) -> None:
        """Stop the running synchronization, once confirmed."""
        if self._is_running() and self._confirm_stop(tr("mod_sync.stop.confirm")):
            self._stop_worker()

    def _confirm_stop(self, question: str) -> bool:
        answer = QMessageBox.question(
            self,
            tr("mod_sync.stop.confirm_title"),
            question,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _stop_worker(self) -> None:
        self.worker.stop()
        self.stop_button.setEnabled(False)
        self.stop_button.setText(tr("mod_sync.stop.stopping"))

    def _is_running(self) -> bool:
        return self.worker is not None and self.worker.isRunning()

    def reject(self) -> None:
        # Escape closes the window like its close button, asking to stop a run first
        self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        """Close at once, or once the running synchronization is stopped.

        Closing during a synchronization asks to stop it, unless a stop is
        already under way; the window closes when the worker ends. The short
        background reads are waited for: a thread must not outlive its window.
        """
        if not self._is_running():
            self._wait_background_reads()
            self._save_window_state()
            event.accept()
            return

        event.ignore()
        if self._close_pending:
            return

        if not self.worker.stop_requested:
            if not self._confirm_stop(tr("mod_sync.stop.confirm_close")):
                return
            self._stop_worker()

        self._close_pending = True
        self.worker.finished.connect(self.close)

    def _wait_background_reads(self) -> None:
        for worker in (self.list_worker, self.quota_worker, *self._finishing_workers):
            if worker is not None:
                worker.wait()

    # ========================================
    # WINDOW STATE
    # ========================================

    def _restore_window_state(self) -> None:
        """Restore the window size and the table columns."""
        geometry = self.settings.value(MOD_SYNC_GEOMETRY_SETTING)
        if isinstance(geometry, QByteArray):
            self.restoreGeometry(geometry)

        columns = self.settings.value(MOD_SYNC_COLUMNS_SETTING)
        if isinstance(columns, QByteArray):
            self.sync_table.restore_state(columns)

    def _save_window_state(self) -> None:
        self.settings.setValue(MOD_SYNC_GEOMETRY_SETTING, self.saveGeometry())
        self.settings.setValue(MOD_SYNC_COLUMNS_SETTING, self.sync_table.save_state())
