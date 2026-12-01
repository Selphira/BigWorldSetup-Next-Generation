"""GUI for mod synchronization using PySide6."""

from __future__ import annotations

import html
import logging
from pathlib import Path
import re
import threading

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
)

from constants import (
    MOD_SYNC_DEPENDENT_OPTION_INDENT,
    MOD_SYNC_GITHUB_CHECK_INTERVAL_HOURS,
    MOD_SYNC_WEASEL_CHECK_INTERVAL_HOURS,
)
from core.enums.GameEnum import GameEnum
from core.TranslationManager import tr
from util.mod_sync.gui.sync_settings import open_sync_settings
from util.mod_sync.models.sync_progress import ModEntry, SyncStep
from util.mod_sync.models.sync_result import (
    ModFilter,
    ModSyncResult,
    SyncConfig,
    SyncStats,
    SyncStatus,
)
from util.mod_sync.orchestrator import ModSyncOrchestrator

logger = logging.getLogger(__name__)


class SyncWorker(QThread):
    """Worker thread for synchronization to avoid blocking UI.

    It observes the run and relays its events as signals, received in the
    thread of the dialog.
    """

    selection_made = Signal(int)  # number of mods selected
    mod_begun = Signal(str)  # tp2
    step_changed = Signal(str, object)  # tp2, SyncStep
    step_percent = Signal(str, int)  # tp2, percent of the current step
    mod_done = Signal(object)  # ModSyncResult
    completed = Signal(object)  # SyncStats
    log = Signal(str)  # Log message
    error = Signal(str)  # Error message

    def __init__(self, config: SyncConfig):
        """Initialize worker.

        Args:
            config: Synchronization configuration
        """
        super().__init__()
        self.config = config
        self._percent = -1
        self._cancel_event = threading.Event()

    @property
    def stop_requested(self) -> bool:
        return self._cancel_event.is_set()

    def stop(self) -> None:
        """Ask the run to stop; it ends once the mod in progress is cancelled."""
        self._cancel_event.set()

    def run(self) -> None:
        """Run synchronization in background thread."""
        try:
            self.log.emit("Starting synchronization...")

            orchestrator = ModSyncOrchestrator(self.config)
            stats = orchestrator.run(self, self._cancel_event)
            self.completed.emit(stats)

        except Exception as e:
            logger.error(f"Synchronization error: {e}", exc_info=True)
            self.error.emit(str(e))

    # ------------------------------------------------------------------
    # SyncObserver, called from the worker thread
    # ------------------------------------------------------------------

    def mods_selected(self, entries: list[ModEntry]) -> None:
        self.selection_made.emit(len(entries))

    def mod_started(self, tp2_name: str) -> None:
        self.mod_begun.emit(tp2_name)

    def step_started(self, tp2_name: str, step: SyncStep) -> None:
        self._percent = -1
        self.step_changed.emit(tp2_name, step)

    def step_progress(self, tp2_name: str, done: int, total: int) -> None:
        # A download reports every block: only a new percentage reaches the dialog
        percent = done * 100 // total if total else 0
        if percent != self._percent:
            self._percent = percent
            self.step_percent.emit(tp2_name, percent)

    def mod_finished(self, result: ModSyncResult) -> None:
        self.mod_done.emit(result)


class ModSyncDialog(QDialog):
    """GUI dialog for mod definition synchronization."""

    def __init__(self, parent=None):
        """Initialize dialog.

        Args:
            parent: Parent widget
        """
        super().__init__(parent)
        self.setWindowTitle("Mod Definition Synchronization")
        self.resize(900, 700)
        self.worker: SyncWorker | None = None
        self._close_pending = False
        # Rank of the mod being processed among the selected ones, and its step
        self._mod_count = 0
        self._mod_rank = 0
        self._current_step: SyncStep | None = None
        self.settings = open_sync_settings()

        self._setup_ui()
        self._load_settings()

    def _setup_ui(self) -> None:
        """Setup user interface."""
        layout = QVBoxLayout(self)

        # === Options Group ===
        options_group = QGroupBox("Options")
        options_layout = QVBoxLayout()

        self.force_lcc_checkbox = QCheckBox("Force LCC refresh (ignore cache)")
        options_layout.addWidget(self.force_lcc_checkbox)

        options_group.setLayout(options_layout)
        layout.addWidget(options_group)

        # === Paths Group ===
        paths_group = QGroupBox("Paths")
        paths_layout = QVBoxLayout()

        # Definitions directory
        def_layout = QHBoxLayout()
        def_layout.addWidget(QLabel("Definitions:"))
        self.def_dir_edit = QLineEdit("data/mods")
        def_layout.addWidget(self.def_dir_edit)
        browse_def = QPushButton("Browse...")
        browse_def.clicked.connect(lambda: self._browse_dir(self.def_dir_edit))
        def_layout.addWidget(browse_def)
        paths_layout.addLayout(def_layout)

        # Archives directory
        arch_layout = QHBoxLayout()
        arch_layout.addWidget(QLabel("Archives:"))
        self.arch_dir_edit = QLineEdit()
        arch_layout.addWidget(self.arch_dir_edit)
        browse_arch = QPushButton("Browse...")
        browse_arch.clicked.connect(lambda: self._browse_dir(self.arch_dir_edit))
        arch_layout.addWidget(browse_arch)
        paths_layout.addLayout(arch_layout)

        # Mods directory (extracted)
        mods_layout = QHBoxLayout()
        mods_layout.addWidget(QLabel("Mods (extracted):"))
        self.mods_dir_edit = QLineEdit()
        mods_layout.addWidget(self.mods_dir_edit)
        browse_mods = QPushButton("Browse...")
        browse_mods.clicked.connect(lambda: self._browse_dir(self.mods_dir_edit))
        mods_layout.addWidget(browse_mods)
        paths_layout.addLayout(mods_layout)

        # GitHub token
        token_layout = QHBoxLayout()
        token_layout.addWidget(QLabel("GitHub Token:"))
        self.token_edit = QLineEdit()
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText("Optional - for higher API rate limit")
        token_layout.addWidget(self.token_edit)
        paths_layout.addLayout(token_layout)

        paths_group.setLayout(paths_layout)
        layout.addWidget(paths_group)

        # === Filters Group ===
        # Filters are deliberately not persisted: a forgotten filter would
        # silently restrict the next run.
        filters_group = QGroupBox("Filters (empty = all)")
        filters_layout = QVBoxLayout()

        only_layout = QHBoxLayout()
        only_layout.addWidget(QLabel("Only mods:"))
        self.only_mods_edit = QLineEdit()
        self.only_mods_edit.setPlaceholderText("tp2 names separated by spaces or commas")
        only_layout.addWidget(self.only_mods_edit)
        filters_layout.addLayout(only_layout)

        games_layout = QHBoxLayout()
        games_layout.addWidget(QLabel("Games:"))
        self.game_checkboxes: dict[str, QCheckBox] = {}
        for game in GameEnum:
            checkbox = QCheckBox(game.value)
            self.game_checkboxes[game.value] = checkbox
            games_layout.addWidget(checkbox)
        games_layout.addStretch()
        filters_layout.addLayout(games_layout)

        filters_group.setLayout(filters_layout)
        layout.addWidget(filters_group)

        # === Actions Group ===
        actions_group = QGroupBox("Actions")
        actions_layout = QVBoxLayout()

        self.extract_archives_checkbox = QCheckBox("Extract archives for TP2/INI parsing")
        actions_layout.addWidget(self.extract_archives_checkbox)

        self.create_new_checkbox = QCheckBox("Create new definitions from LCC")
        self.create_new_checkbox.setChecked(True)
        actions_layout.addWidget(self.create_new_checkbox)

        # Only applies to the creation of definitions: indented under it, and disabled without it
        skip_new_layout = QHBoxLayout()
        skip_new_layout.addSpacing(MOD_SYNC_DEPENDENT_OPTION_INDENT)
        self.skip_new_without_files_checkbox = QCheckBox(
            tr("mod_sync.option.skip_new_without_files")
        )
        self.skip_new_without_files_checkbox.setToolTip(
            tr("mod_sync.option.skip_new_without_files_tooltip")
        )
        self.skip_new_without_files_checkbox.setChecked(True)
        skip_new_layout.addWidget(self.skip_new_without_files_checkbox)
        actions_layout.addLayout(skip_new_layout)
        self.create_new_checkbox.toggled.connect(
            self.skip_new_without_files_checkbox.setEnabled
        )

        self.update_existing_checkbox = QCheckBox("Update existing definitions")
        self.update_existing_checkbox.setChecked(True)
        actions_layout.addWidget(self.update_existing_checkbox)

        self.extract_tp2_checkbox = QCheckBox("Extract data from .tp2 files")
        self.extract_tp2_checkbox.setChecked(True)
        actions_layout.addWidget(self.extract_tp2_checkbox)

        self.extract_ini_checkbox = QCheckBox("Extract data from .ini files")
        self.extract_ini_checkbox.setChecked(True)
        actions_layout.addWidget(self.extract_ini_checkbox)

        sources_layout = QHBoxLayout()
        self.check_sources_checkbox = QCheckBox("Check mod sources")
        self.check_sources_checkbox.setToolTip(
            "GitHub releases and pinned commits, Weasel Mods pages"
        )
        sources_layout.addWidget(self.check_sources_checkbox)
        sources_layout.addWidget(QLabel("at most every"))
        self.github_interval_spinbox = self._interval_spinbox()
        sources_layout.addWidget(self.github_interval_spinbox)
        sources_layout.addWidget(QLabel("(GitHub),"))
        self.weasel_interval_spinbox = self._interval_spinbox()
        sources_layout.addWidget(self.weasel_interval_spinbox)
        sources_layout.addWidget(QLabel("(Weasel Mods)"))
        sources_layout.addStretch()
        actions_layout.addLayout(sources_layout)

        actions_group.setLayout(actions_layout)
        layout.addWidget(actions_group)

        # === Start and Stop Buttons ===
        buttons_layout = QHBoxLayout()
        self.start_button = QPushButton("Start Synchronization")
        self.start_button.clicked.connect(self._start_sync)
        self.start_button.setMinimumHeight(40)
        buttons_layout.addWidget(self.start_button, stretch=1)

        self.stop_button = QPushButton(tr("mod_sync.stop.button"))
        self.stop_button.clicked.connect(self._request_stop)
        self.stop_button.setMinimumHeight(40)
        self.stop_button.setEnabled(False)
        buttons_layout.addWidget(self.stop_button)
        layout.addLayout(buttons_layout)

        # === Progress ===
        self.progress_bar = QProgressBar()
        self.progress_bar.setMinimum(0)
        layout.addWidget(self.progress_bar)

        self.current_label = QLabel("")
        self.current_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.current_label)

        # === Log ===
        log_label = QLabel("Log:")
        layout.addWidget(log_label)

        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setMinimumHeight(200)
        layout.addWidget(self.log_text)

    @staticmethod
    def _interval_spinbox() -> QSpinBox:
        spinbox = QSpinBox()
        spinbox.setRange(0, 24 * 365)
        spinbox.setSuffix(" h")
        spinbox.setToolTip("0: check every mod at each run")
        return spinbox

    def _browse_dir(self, line_edit: QLineEdit) -> None:
        """Open directory browser dialog.

        Args:
            line_edit: Line edit to update with selected path
        """
        current_path = line_edit.text()
        dir_path = QFileDialog.getExistingDirectory(self, "Select Directory", current_path)
        if dir_path:
            line_edit.setText(dir_path)

    def _load_settings(self) -> None:
        """Load settings from QSettings."""
        self.def_dir_edit.setText(self.settings.value("definitions_dir", "data/mods"))
        self.arch_dir_edit.setText(self.settings.value("archives_dir", ""))
        self.mods_dir_edit.setText(self.settings.value("mods_dir", ""))
        self.token_edit.setText(self.settings.value("github_token", ""))

        self.force_lcc_checkbox.setChecked(
            self.settings.value("force_lcc_refresh", False, type=bool)
        )
        self.create_new_checkbox.setChecked(self.settings.value("create_new", True, type=bool))
        self.skip_new_without_files_checkbox.setChecked(
            self.settings.value("skip_new_without_files", True, type=bool)
        )
        self.update_existing_checkbox.setChecked(
            self.settings.value("update_existing", True, type=bool)
        )
        self.extract_tp2_checkbox.setChecked(
            self.settings.value("extract_tp2", True, type=bool)
        )
        self.extract_ini_checkbox.setChecked(
            self.settings.value("extract_ini", True, type=bool)
        )
        self.extract_archives_checkbox.setChecked(
            self.settings.value("extract_archives", False, type=bool)
        )
        # The setting keeps its former name: GitHub was the only source checked
        self.check_sources_checkbox.setChecked(
            self.settings.value("check_github", False, type=bool)
        )
        self.github_interval_spinbox.setValue(
            self.settings.value(
                "github_interval_hours", int(MOD_SYNC_GITHUB_CHECK_INTERVAL_HOURS), type=int
            )
        )
        self.weasel_interval_spinbox.setValue(
            self.settings.value(
                "weasel_interval_hours", int(MOD_SYNC_WEASEL_CHECK_INTERVAL_HOURS), type=int
            )
        )

    def _save_settings(self) -> None:
        """Save settings to QSettings."""
        self.settings.setValue("definitions_dir", self.def_dir_edit.text())
        self.settings.setValue("archives_dir", self.arch_dir_edit.text())
        self.settings.setValue("mods_dir", self.mods_dir_edit.text())
        self.settings.setValue("github_token", self.token_edit.text())

        self.settings.setValue("force_lcc_refresh", self.force_lcc_checkbox.isChecked())
        self.settings.setValue("create_new", self.create_new_checkbox.isChecked())
        self.settings.setValue(
            "skip_new_without_files", self.skip_new_without_files_checkbox.isChecked()
        )
        self.settings.setValue("update_existing", self.update_existing_checkbox.isChecked())
        self.settings.setValue("extract_tp2", self.extract_tp2_checkbox.isChecked())
        self.settings.setValue("extract_ini", self.extract_ini_checkbox.isChecked())
        self.settings.setValue("extract_archives", self.extract_archives_checkbox.isChecked())
        self.settings.setValue("check_github", self.check_sources_checkbox.isChecked())
        self.settings.setValue("github_interval_hours", self.github_interval_spinbox.value())
        self.settings.setValue("weasel_interval_hours", self.weasel_interval_spinbox.value())

    def _start_sync(self) -> None:
        """Start synchronization process."""
        # Save settings
        self._save_settings()

        # Archives are downloaded there to be validated: no synchronization without it
        archives_dir = self.arch_dir_edit.text().strip()
        if not archives_dir:
            self._log_error(tr("mod_sync.error.archives_dir_required"))
            return

        # Build configuration
        config = SyncConfig(
            definitions_dir=Path(self.def_dir_edit.text()),
            archives_dir=Path(archives_dir),
            mods_dir=Path(self.mods_dir_edit.text()) if self.mods_dir_edit.text() else None,
            force_lcc_refresh=self.force_lcc_checkbox.isChecked(),
            github_token=self.token_edit.text() or None,
            create_new=self.create_new_checkbox.isChecked(),
            skip_new_without_files=self.skip_new_without_files_checkbox.isChecked(),
            update_existing=self.update_existing_checkbox.isChecked(),
            extract_tp2=self.extract_tp2_checkbox.isChecked(),
            extract_ini=self.extract_ini_checkbox.isChecked(),
            extract_archives=self.extract_archives_checkbox.isChecked(),
            check_sources=self.check_sources_checkbox.isChecked(),
            github_check_interval_hours=self.github_interval_spinbox.value(),
            weasel_check_interval_hours=self.weasel_interval_spinbox.value(),
            mod_filter=self._build_mod_filter(),
        )

        # Validate paths
        if not config.definitions_dir.exists():
            self._log_error(f"Definitions directory does not exist: {config.definitions_dir}")
            return

        # Disable UI during sync
        self._set_ui_enabled(False)
        self.log_text.clear()
        self.progress_bar.setValue(0)
        self.current_label.setText("")

        # Start worker thread
        self._close_pending = False
        self.worker = SyncWorker(config)
        self.worker.selection_made.connect(self._on_mods_selected)
        self.worker.mod_begun.connect(self._on_mod_started)
        self.worker.step_changed.connect(self._on_step_started)
        self.worker.step_percent.connect(self._on_step_progress)
        self.worker.mod_done.connect(self._on_mod_finished)
        self.worker.log.connect(self._on_log)
        self.worker.completed.connect(self._on_finished)
        self.worker.error.connect(self._on_error)
        self.worker.start()

    def _build_mod_filter(self) -> ModFilter:
        """Build the mod filter from the filter widgets."""
        tp2_names = re.split(r"[\s,;]+", self.only_mods_edit.text().strip())
        games = [
            game for game, checkbox in self.game_checkboxes.items() if checkbox.isChecked()
        ]

        return ModFilter(tp2_names=frozenset(filter(None, tp2_names)), games=frozenset(games))

    def _set_ui_enabled(self, enabled: bool) -> None:
        """Enable or disable UI controls.

        Args:
            enabled: Whether to enable controls
        """
        self.start_button.setEnabled(enabled)
        # Only a running synchronization can be stopped
        self.stop_button.setEnabled(not enabled)
        self.stop_button.setText(tr("mod_sync.stop.button"))
        self.force_lcc_checkbox.setEnabled(enabled)
        self.create_new_checkbox.setEnabled(enabled)
        self.skip_new_without_files_checkbox.setEnabled(
            enabled and self.create_new_checkbox.isChecked()
        )
        self.update_existing_checkbox.setEnabled(enabled)
        self.extract_tp2_checkbox.setEnabled(enabled)
        self.extract_ini_checkbox.setEnabled(enabled)
        self.check_sources_checkbox.setEnabled(enabled)
        self.github_interval_spinbox.setEnabled(enabled)
        self.weasel_interval_spinbox.setEnabled(enabled)
        self.only_mods_edit.setEnabled(enabled)
        for checkbox in self.game_checkboxes.values():
            checkbox.setEnabled(enabled)

    def _on_mods_selected(self, mod_count: int) -> None:
        self._mod_count = mod_count
        self._mod_rank = 0
        self.progress_bar.setMaximum(mod_count)
        self.progress_bar.setValue(0)

    def _on_mod_started(self, tp2_name: str) -> None:
        self._mod_rank += 1
        self._current_step = None
        self.progress_bar.setValue(self._mod_rank)
        self.current_label.setText(
            tr(
                "mod_sync.progress.mod",
                current=self._mod_rank,
                total=self._mod_count,
                tp2=tp2_name,
            )
        )

    def _on_step_started(self, tp2_name: str, step: SyncStep) -> None:
        self._current_step = step
        self.current_label.setText(
            tr(
                "mod_sync.progress.step",
                current=self._mod_rank,
                total=self._mod_count,
                tp2=tp2_name,
                step=tr(f"mod_sync.step.{step.value}"),
            )
        )

    def _on_step_progress(self, tp2_name: str, percent: int) -> None:
        if self._current_step is None:
            return

        self.current_label.setText(
            tr(
                "mod_sync.progress.step_percent",
                current=self._mod_rank,
                total=self._mod_count,
                tp2=tp2_name,
                step=tr(f"mod_sync.step.{self._current_step.value}"),
                percent=percent,
            )
        )

    def _on_mod_finished(self, result: ModSyncResult) -> None:
        """Show the result of a mod, once processed and again if its TP2 rules change it.

        Cancelled mods are only counted, once the run has stopped.
        """
        if result.status is SyncStatus.CANCELLED:
            return

        color = {
            "created": "green",
            "updated": "blue",
            "unchanged": "gray",
            "error": "red",
            "skipped": "orange",
            "deferred": "darkorange",
        }.get(result.status.value, "black")
        self.log_text.append(f"<span style='color: {color};'>{html.escape(str(result))}</span>")

    def _on_log(self, message: str) -> None:
        """Handle log message.

        Args:
            message: Log message to display
        """
        self.log_text.append(message)

    def _on_error(self, error: str) -> None:
        """Handle error.

        Args:
            error: Error message
        """
        self._log_error(f"Synchronization failed: {error}")
        self._set_ui_enabled(True)

    def _log_error(self, message: str) -> None:
        """Log error message with formatting.

        Args:
            message: Error message
        """
        self.log_text.append(f"<span style='color: red;'>✗ {message}</span>")

    def _on_finished(self, stats: SyncStats) -> None:
        """Handle synchronization completion.

        Args:
            stats: Synchronization statistics
        """
        self._set_ui_enabled(True)
        if stats.stopped:
            self.current_label.setText(tr("mod_sync.stop.stopped"))
            self.log_text.append(tr("mod_sync.stop.mods_cancelled", count=stats.cancelled))
        else:
            self.current_label.setText("Synchronization complete!")

        # Display summary
        summary = stats.get_summary()
        self.log_text.append(f"<pre>{summary}</pre>")

        # Display component changes to review
        if component_report := stats.get_component_report():
            self.log_text.append(f"<pre>{component_report}</pre>")

        # Display source checks report if any
        if source_report := stats.get_source_report():
            self.log_text.append(f"<pre>{source_report}</pre>")

    # ------------------------------------------------------------------
    # Stop and close
    # ------------------------------------------------------------------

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
        if self._is_running():
            self.close()
        else:
            super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        """Close at once, or once the running synchronization is stopped.

        Closing during a synchronization asks to stop it, unless a stop is
        already under way; the dialog closes when the worker ends.
        """
        if not self._is_running():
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
