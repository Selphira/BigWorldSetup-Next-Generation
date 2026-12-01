"""Window of the standalone synchronization tool: its options beside the table of the mods."""

from __future__ import annotations

import logging

from PySide6.QtCore import QByteArray
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from constants import (
    MOD_SYNC_COLUMNS_SETTING,
    MOD_SYNC_DETAILS_SPLITTER_SETTING,
    MOD_SYNC_GEOMETRY_SETTING,
    MOD_SYNC_LANGUAGE_SETTING,
    MOD_SYNC_OPTIONS_COLLAPSED_SETTING,
    MOD_SYNC_WINDOW_SIZE,
    SPACING_MEDIUM,
)
from core.TranslationManager import get_translator, tr
from ui.widgets.LanguageSelector import LanguageSelector
from util.mod_sync.gui.sync_options_panel import SyncOptionsPanel
from util.mod_sync.gui.sync_settings import open_sync_settings
from util.mod_sync.gui.sync_table import SyncTable
from util.mod_sync.gui.sync_worker import SyncWorker
from util.mod_sync.models.sync_result import SyncStats

logger = logging.getLogger(__name__)


class ModSyncDialog(QDialog):
    """Synchronization of the mod definitions, followed mod by mod.

    The options panel folds away when a run starts and cannot be changed
    until it ends; the language of the tool cannot change meanwhile either.
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.worker: SyncWorker | None = None
        self._close_pending = False
        self.settings = open_sync_settings()

        self._setup_ui()
        self._restore_window_state()
        self.retranslate_ui()

    # ========================================
    # UI CREATION
    # ========================================

    def _setup_ui(self) -> None:
        self.resize(*MOD_SYNC_WINDOW_SIZE)

        self.options_panel = SyncOptionsPanel(self.settings)
        self.sync_table = SyncTable()

        main_layout = QVBoxLayout()
        main_layout.addLayout(self._create_header())
        main_layout.addWidget(self.sync_table, 1)

        layout = QHBoxLayout(self)
        layout.setSpacing(SPACING_MEDIUM)
        layout.addWidget(self.options_panel)
        layout.addLayout(main_layout, 1)

    def _create_header(self) -> QHBoxLayout:
        """Start and stop buttons, then the language of the tool."""
        self.start_button = QPushButton()
        self.start_button.clicked.connect(self._start_sync)

        self.stop_button = QPushButton()
        self.stop_button.clicked.connect(self._request_stop)
        self.stop_button.setEnabled(False)

        translator = get_translator()
        self.language_selector = LanguageSelector(translator.get_available_languages())
        self.language_selector.show_language(translator.current_language)
        self.language_selector.language_changed.connect(self._on_language_selected)

        header = QHBoxLayout()
        header.addWidget(self.start_button)
        header.addWidget(self.stop_button)
        header.addStretch()
        header.addWidget(self.language_selector)
        return header

    def retranslate_ui(self) -> None:
        self.setWindowTitle(tr("mod_sync.title"))
        self.start_button.setText(tr("mod_sync.start"))
        stopping = self._is_running() and self.worker.stop_requested
        self.stop_button.setText(
            tr("mod_sync.stop.stopping") if stopping else tr("mod_sync.stop.button")
        )
        self.language_selector.retranslate_ui()
        self.options_panel.retranslate_ui()
        self.sync_table.retranslate_ui()

    def _on_language_selected(self, language: str) -> None:
        """Translate the tool at once and remember its language, apart from the application."""
        get_translator().set_language(language)
        self.settings.setValue(MOD_SYNC_LANGUAGE_SETTING, language)
        self.retranslate_ui()

    # ========================================
    # RUN
    # ========================================

    def _start_sync(self) -> None:
        """Start a run with the options of the panel, once they are valid."""
        self.options_panel.save_settings()
        if error := self.options_panel.validation_error():
            QMessageBox.warning(self, tr("mod_sync.title"), error)
            return

        config = self.options_panel.build_config()
        self.options_panel.set_collapsed(True)
        self.sync_table.start_run()
        self._set_running(True)

        self._close_pending = False
        self.worker = SyncWorker(config)
        self.worker.selection_made.connect(self.sync_table.show_mods)
        self.worker.mod_begun.connect(self.sync_table.mod_started)
        self.worker.step_changed.connect(self.sync_table.step_started)
        self.worker.step_percent.connect(self.sync_table.step_progress)
        self.worker.mod_done.connect(self.sync_table.mod_finished)
        self.worker.completed.connect(self._on_finished)
        self.worker.error.connect(self._on_error)
        self.worker.start()

    def _set_running(self, running: bool) -> None:
        """Lock what a run uses; only a running synchronization can be stopped."""
        self.start_button.setEnabled(not running)
        self.stop_button.setEnabled(running)
        self.stop_button.setText(tr("mod_sync.stop.button"))
        self.options_panel.set_locked(running)
        self.language_selector.setEnabled(not running)

    def _on_finished(self, stats: SyncStats) -> None:
        self._set_running(False)
        self.sync_table.finish_run(stats)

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
        already under way; the window closes when the worker ends.
        """
        if not self._is_running():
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

    # ========================================
    # WINDOW STATE
    # ========================================

    def _restore_window_state(self) -> None:
        """Restore the window size, the options panel, the table columns and the details height."""
        geometry = self.settings.value(MOD_SYNC_GEOMETRY_SETTING)
        if isinstance(geometry, QByteArray):
            self.restoreGeometry(geometry)

        self.options_panel.set_collapsed(
            self.settings.value(MOD_SYNC_OPTIONS_COLLAPSED_SETTING, False, type=bool)
        )

        columns = self.settings.value(MOD_SYNC_COLUMNS_SETTING)
        if isinstance(columns, QByteArray):
            self.sync_table.restore_state(columns)

        splitter = self.settings.value(MOD_SYNC_DETAILS_SPLITTER_SETTING)
        if isinstance(splitter, QByteArray):
            self.sync_table.restore_splitter_state(splitter)

    def _save_window_state(self) -> None:
        self.settings.setValue(MOD_SYNC_GEOMETRY_SETTING, self.saveGeometry())
        self.settings.setValue(
            MOD_SYNC_OPTIONS_COLLAPSED_SETTING, self.options_panel.is_collapsed()
        )
        self.settings.setValue(MOD_SYNC_COLUMNS_SETTING, self.sync_table.save_state())
        self.settings.setValue(
            MOD_SYNC_DETAILS_SPLITTER_SETTING, self.sync_table.save_splitter_state()
        )
