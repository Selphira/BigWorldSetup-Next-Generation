"""Progress of a quick installation: phases, problems to settle, then the result."""

from collections.abc import Callable
import html
import logging

from PySide6.QtCore import QProcess, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from constants import (
    INSTALLATION_TYPE_PAGE_ID,
    QUICK_INSTALL_PAGE_ID,
    QUICK_INSTALL_START_OPTION,
    QUICK_MODE_OPTION,
)
from core.ArchiveService import ArchiveResolution
from core.InstallationExecutor import InstallationError
from core.InstallationWorker import UserDecision
from core.Mod import Mod
from core.QuickInstallReport import QuickInstallReport, ReportCategory
from core.QuickInstallRunner import QuickInstallRunner, QuickPhase
from core.StateManager import StateManager
from core.TranslationManager import tr
from ui.DesktopNotifier import DesktopNotifier
from ui.ItemRoles import ROLE_MOD
from ui.pages.BasePage import BasePage, ButtonConfig
from ui.pages.InstallationPage import (
    ERROR_CHOICES,
    OPERATION_CHOICES,
    WARNING_CHOICES,
    DecisionDialog,
)
from ui.Stylesheet import (
    BUTTON_ICON_FINISH,
    COLOR_ERROR,
    COLOR_INFO,
    COLOR_STATUS_COMPLETE,
    COLOR_STATUS_NONE,
    COLOR_TEXT,
    COLOR_WARNING,
    MARGIN_STANDARD,
    SPACING_LARGE,
    SPACING_MEDIUM,
)
from ui.widgets.ArchiveDialogs import confirm_archive_mismatch, select_archive_file
from ui.widgets.DiagnosticExport import export_diagnostic
from ui.widgets.TransferList import TransferList

logger = logging.getLogger(__name__)


# Page carrying on each phase step by step, in custom mode
CUSTOM_MODE_PAGES: dict[QuickPhase | None, str] = {
    None: "mod_selection",
    QuickPhase.BACKUP: "backup",
    QuickPhase.DOWNLOAD: "download",
    QuickPhase.EXTRACTION: "extraction",
    QuickPhase.INSTALLATION: "installation",
}

# Between two phase names of the breadcrumb
BREADCRUMB_SEPARATOR = ">"

# Text of the progress bar: what is being done, then the count of the phase
PROGRESS_FORMAT = "{text} — %v/%m"
PROGRESS_COUNT_FORMAT = "%v/%m"

# Color of a phase label for each of its states
STEP_COLORS: dict[str, str] = {
    "pending": COLOR_STATUS_NONE,
    "active": COLOR_INFO,
    "done": COLOR_STATUS_COMPLETE,
    "waiting": COLOR_WARNING,
    "stopped": COLOR_ERROR,
}


class QuickInstallPage(BasePage):
    """Page following a quick installation from its backups to its result.

    It is never reached by the default sequence: the installation type page
    leads to it, and the application opens it while its run is open.
    """

    def __init__(self, state_manager: StateManager) -> None:
        super().__init__(state_manager)

        self._runner = QuickInstallRunner(state_manager, start_thread=self.start_task)
        self._notifier = DesktopNotifier(self.window)
        self._step_states: dict[QuickPhase, str] = dict.fromkeys(QuickPhase, "pending")
        self._issues_phase: QuickPhase | None = None
        self._progress_text = ""
        self._done = False

        self._create_widgets()
        self._create_additional_buttons()
        self._connect_runner()

        logger.info("QuickInstallPage initialized")

    # ========================================
    # UI creation
    # ========================================

    def _create_widgets(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            MARGIN_STANDARD, MARGIN_STANDARD, MARGIN_STANDARD, MARGIN_STANDARD
        )
        layout.setSpacing(SPACING_LARGE)

        layout.addLayout(self._create_breadcrumb())

        self._activity_label = QLabel()
        self._activity_label.setWordWrap(True)
        layout.addWidget(self._activity_label)
        self._progress_bar = QProgressBar()
        layout.addWidget(self._progress_bar)
        self._transfers = TransferList()
        layout.addWidget(self._transfers)

        layout.addWidget(self._create_issues_panel())
        layout.addWidget(self._create_done_panel())

        log_row = QHBoxLayout()
        self._log_toggle = QPushButton()
        self._log_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._log_toggle.setCheckable(True)
        self._log_toggle.toggled.connect(self._on_log_toggled)
        log_row.addWidget(self._log_toggle)
        log_row.addStretch()
        self._btn_launch = self._create_panel_button(log_row, self._launch_game)
        self._btn_export_logs = self._create_panel_button(
            log_row, lambda: export_diagnostic(self, self._runner.installation.executor)
        )
        self._show_result_buttons(False)
        layout.addLayout(log_row)

        self._log = QPlainTextEdit()
        self._log.setReadOnly(True)
        self._log.hide()
        layout.addWidget(self._log, stretch=1)
        layout.addStretch()

        self._clear_progress(done=False)

    def _create_issues_panel(self) -> QFrame:
        self._issues_panel = QFrame()
        self._issues_panel.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QVBoxLayout(self._issues_panel)
        layout.setSpacing(SPACING_MEDIUM)

        self._issues_label = QLabel()
        self._issues_label.setWordWrap(True)
        layout.addWidget(self._issues_label)
        self._issues_list = QListWidget()
        self._issues_list.setWordWrap(True)
        layout.addWidget(self._issues_list)

        buttons = QHBoxLayout()
        self._btn_retry = self._create_panel_button(buttons, self._runner_retry)
        self._btn_provide = self._create_panel_button(buttons, self._provide_archive)
        self._btn_ignore = self._create_panel_button(buttons, self._ignore_issues)
        buttons.addStretch()
        layout.addLayout(buttons)

        self._issues_panel.hide()
        return self._issues_panel

    def _create_done_panel(self) -> QFrame:
        self._done_panel = QFrame()
        self._done_panel.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QVBoxLayout(self._done_panel)
        layout.setSpacing(SPACING_MEDIUM)

        self._done_label = QLabel()
        self._done_label.setWordWrap(True)
        layout.addWidget(self._done_label)
        self._report_list = QListWidget()
        self._report_list.setWordWrap(True)
        layout.addWidget(self._report_list)
        self._thanks_label = QLabel()
        self._thanks_label.setWordWrap(True)
        layout.addWidget(self._thanks_label)

        self._done_panel.hide()
        return self._done_panel

    def _create_breadcrumb(self) -> QHBoxLayout:
        """Phase names separated by chevrons, each colored by its state."""
        breadcrumb = QHBoxLayout()
        breadcrumb.setSpacing(SPACING_MEDIUM)
        self._step_labels: dict[QuickPhase, QLabel] = {}
        for phase in QuickPhase:
            if self._step_labels:
                separator = self._create_section_title()
                separator.setText(BREADCRUMB_SEPARATOR)
                separator.setStyleSheet(f"color: {COLOR_STATUS_NONE};")
                breadcrumb.addWidget(separator)
            label = self._create_section_title()
            self._step_labels[phase] = label
            breadcrumb.addWidget(label)
        breadcrumb.addStretch()
        return breadcrumb

    @classmethod
    def _create_panel_button(cls, layout: QHBoxLayout, slot: Callable[[], None]) -> QPushButton:
        button = cls._create_action_button(slot)
        layout.addWidget(button)
        return button

    def _create_additional_buttons(self) -> None:
        self._btn_run = self._create_action_button(self._on_run_clicked)
        self._btn_stop = self._create_action_button(self._stop)
        self._btn_custom = self._create_action_button(self._switch_to_custom_mode)

    def _connect_runner(self) -> None:
        runner = self._runner
        runner.phase_started.connect(self._on_phase_started)
        runner.phase_completed.connect(self._on_phase_completed)
        runner.progress.connect(self._on_progress)
        runner.issues_found.connect(self._on_issues_found)
        runner.undetermined_found.connect(self._resolve_undetermined)
        runner.finished.connect(self._on_finished)
        runner.stopped.connect(self._on_stopped)
        runner.failed.connect(self._on_failed)

        runner.downloads.manual_review_needed.connect(self._review_manual_archive)
        transfers = runner.downloads.downloads
        transfers.download_progress.connect(self._transfers.show_progress)
        transfers.download_finished.connect(self._transfers.remove)
        transfers.download_canceled.connect(self._transfers.remove)
        transfers.download_error.connect(lambda mod_id, _error: self._transfers.remove(mod_id))

        installation = runner.installation
        installation.state_changed.connect(self._refresh_controls)
        installation.problem.connect(self._on_installation_problem)
        installation.component_started.connect(self._on_component_started)
        installation.component_finished.connect(self._on_component_finished)
        installation.command_created.connect(
            lambda command: self._append_log(command, COLOR_INFO)
        )
        installation.output_received.connect(lambda text, _stream: self._append_log(text))
        installation.error_occurred.connect(self._on_installation_error)
        installation.warning_occurred.connect(self._on_installation_warning)

    # ========================================
    # Run
    # ========================================

    def _start(self) -> None:
        self._done = False
        self._step_states = dict.fromkeys(QuickPhase, "pending")
        self._show_steps()
        self._issues_panel.hide()
        self._done_panel.hide()
        self._show_result_buttons(False)
        self._runner.start()
        self._refresh_controls()

    def _on_run_clicked(self) -> None:
        """Start or resume the run, or pause and resume the installation."""
        installation = self._runner.installation
        if installation.is_installing:
            if installation.is_paused:
                installation.resume()
            else:
                installation.pause()
        elif not self._runner.is_running:
            self._start()

    def _stop(self) -> None:
        if not self._runner.is_running:
            return
        if self._runner.installation.is_installing and not self._confirm(
            tr("page.installation.stop_title"), tr("page.installation.stop_message")
        ):
            return
        self._runner.stop()

    def _switch_to_custom_mode(self) -> None:
        """Carry on step by step, on the page of the current phase."""
        if self._runner.installation.is_installing and not self._confirm(
            tr("page.installation.stop_title"), tr("page.installation.stop_message")
        ):
            return
        if self._runner.is_running:
            self._runner.stop()

        target = CUSTOM_MODE_PAGES[self._runner.phase]
        logger.info("Quick installation carried on in custom mode, page %s", target)
        self.state_manager.set_page_option(INSTALLATION_TYPE_PAGE_ID, QUICK_MODE_OPTION, False)
        self.state_replaced.emit()
        self.navigation_requested.emit(target)

    # ========================================
    # Phases
    # ========================================

    def _on_phase_started(self, phase: QuickPhase) -> None:
        for earlier in QuickPhase:
            if earlier is phase:
                break
            self._step_states[earlier] = "done"
        self._set_step(phase, "active")
        self._issues_panel.hide()
        self._transfers.clear()
        phase_text = tr(f"page.quick_install.phase.{phase.value}")
        self._activity_label.setText(phase_text)
        self._show_progress(0, 0, phase_text)
        self._append_log(phase_text, COLOR_INFO)
        self._refresh_controls()

    def _on_phase_completed(self, phase: QuickPhase) -> None:
        self._set_step(phase, "done")

    def _on_progress(self, done: int, total: int, text: str) -> None:
        self._show_progress(done, total, text or self._progress_text)

    def _show_progress(self, done: int, total: int, text: str) -> None:
        """What is being done and the count of the phase, written in the bar."""
        self._progress_text = text
        self._progress_bar.setRange(0, total)
        self._progress_bar.setValue(done)
        # Qt replaces only %v, %m and %p: a lone % of a name is kept as is
        self._progress_bar.setFormat(
            PROGRESS_FORMAT.format(text=text) if text else PROGRESS_COUNT_FORMAT
        )

    def _clear_progress(self, done: bool) -> None:
        """Empty or full bar without text: the line above tells the state of the run."""
        self._progress_text = ""
        self._progress_bar.setRange(0, 1)
        self._progress_bar.setValue(int(done))
        self._progress_bar.setFormat("")
        self._transfers.clear()

    def _on_stopped(self) -> None:
        if self._runner.phase is not None and self._step_states[self._runner.phase] == "active":
            self._set_step(self._runner.phase, "stopped")
        self._clear_progress(done=False)
        self._activity_label.setText(tr("page.quick_install.stopped"))
        self._append_log(tr("page.quick_install.stopped"), COLOR_WARNING)
        self._refresh_controls()

    def _on_failed(self, message: str) -> None:
        self._append_log(message, COLOR_ERROR)
        if not self._closing:
            QMessageBox.critical(self, tr("page.quick_install.failed_title"), message)

    def _on_finished(self) -> None:
        self._show_result()
        self._notifier.notify(
            tr("page.quick_install.notification_title"), tr("page.quick_install.finished")
        )

    def _show_result(self) -> None:
        """Show what became of every component of the logs, and thank the user."""
        self._done = True
        self._clear_progress(done=True)
        self._activity_label.setText(tr("page.quick_install.finished"))
        self._show_report(self._runner.report())
        self._thanks_label.setText(tr("page.quick_install.thanks"))
        self._done_panel.show()
        self._show_result_buttons(True)
        self._btn_launch.setEnabled(self._runner.game_executable() is not None)
        self._append_log(tr("page.quick_install.finished"), COLOR_STATUS_COMPLETE)
        self._refresh_controls()

    def _show_report(self, report: QuickInstallReport) -> None:
        """Counters of the run, then every component the game lacks and why."""
        headline = "complete" if report.is_complete else "incomplete"
        counters = [
            tr(f"page.quick_install.report.{category.value}", count=report.count(category))
            for category in ReportCategory
            if report.count(category)
        ]
        self._done_label.setText(
            "\n".join([tr(f"page.quick_install.report.{headline}"), " · ".join(counters)])
        )

        self._report_list.clear()
        for category, reference in report.not_installed():
            color = COLOR_ERROR if category is ReportCategory.FAILED else COLOR_WARNING
            text = tr(
                f"page.quick_install.report.item.{category.value}",
                component=self._component_label(reference),
            )
            self._add_report_item(text, color)
        for mod_id in report.left_out_mods:
            text = tr("page.quick_install.report.item.left_out", mod=self._mod_name(mod_id))
            self._add_report_item(text, COLOR_WARNING)
        for entry in report.set_aside_entries:
            self._add_report_item(
                tr("page.quick_install.report.item.set_aside", entry=entry), COLOR_WARNING
            )
        self._report_list.setVisible(self._report_list.count() > 0)

    def _show_result_buttons(self, shown: bool) -> None:
        self._btn_launch.setVisible(shown)
        self._btn_export_logs.setVisible(shown)

    def _add_report_item(self, text: str, color: str) -> None:
        item = QListWidgetItem(text)
        item.setToolTip(text)
        item.setForeground(QColor(color))
        self._report_list.addItem(item)

    def _mod_name(self, mod_id: str) -> str:
        mod = self.state_manager.get_mod_manager().get_mod_by_id(mod_id)
        return mod.local_name if mod else mod_id

    def _component_label(self, reference: str) -> str:
        """Mod and component names of a reference, the reference itself kept for searches."""
        mod_id, _, key = reference.partition(":")
        mod = self.state_manager.get_mod_manager().get_mod_by_id(mod_id)
        component = mod.get_component(key) if mod else None
        if component is None or not component.text:
            return reference
        return f"{mod.local_name} — {component.text} ({reference})"

    def _set_step(self, phase: QuickPhase, state: str) -> None:
        self._step_states[phase] = state
        self._show_steps()

    def _show_steps(self) -> None:
        for phase, label in self._step_labels.items():
            state = self._step_states[phase]
            label.setText(tr(f"page.quick_install.step.{phase.value}"))
            label.setStyleSheet(f"color: {STEP_COLORS[state]};")
            label.setToolTip(tr(f"page.quick_install.step_state.{state}"))

    # ========================================
    # Archives to settle
    # ========================================

    def _on_issues_found(self, phase: QuickPhase, mod_ids: list[str]) -> None:
        """List the archives blocking the phase; the user decides how to go on."""
        self._issues_phase = phase
        self._set_step(phase, "waiting")
        self._issues_label.setText(tr(f"page.quick_install.issues.{phase.value}"))
        self._issues_list.clear()
        for mod_id in mod_ids:
            item = QListWidgetItem(self._issue_text(phase, mod_id))
            item.setData(ROLE_MOD, mod_id)
            item.setToolTip(item.text())
            self._issues_list.addItem(item)
        self._issues_list.setCurrentRow(0)
        self._btn_provide.setVisible(phase is QuickPhase.DOWNLOAD)
        self._issues_panel.show()
        self._refresh_controls()
        self._notifier.notify(
            tr("page.quick_install.notification_title"),
            tr(f"page.quick_install.issues.{phase.value}"),
        )

    def _issue_text(self, phase: QuickPhase, mod_id: str) -> str:
        mod = self.state_manager.get_mod_manager().get_mod_by_id(mod_id)
        name = mod.local_name if mod else mod_id
        if phase is QuickPhase.DOWNLOAD:
            downloads = self._runner.downloads
            status = tr(f"page.download.status.{downloads.status(mod_id).value}")
            message = downloads.messages.get(mod_id, "")
        else:
            extraction = self._runner.extraction
            infos = [info for info in extraction.extractions.values() if info.mod_id == mod_id]
            status = (
                tr(f"page.extraction.status.{extraction.status(infos[0].extraction_id).value}")
                if infos
                else ""
            )
            message = next((info.error_message for info in infos if info.error_message), "")
        return " — ".join(part for part in (name, status, message) if part)

    def _selected_issue(self) -> str | None:
        item = self._issues_list.currentItem()
        return item.data(ROLE_MOD) if item else None

    def _runner_retry(self) -> None:
        self._issues_panel.hide()
        self._set_step(self._issues_phase, "active")
        self._runner.retry()
        self._refresh_controls()

    def _provide_archive(self) -> None:
        mod_id = self._selected_issue()
        if mod_id is None:
            return
        download_dir = self._runner.downloads.download_path
        archive_path = select_archive_file(self, download_dir)
        if archive_path is None:
            return
        self._issues_panel.hide()
        self._set_step(QuickPhase.DOWNLOAD, "active")
        self._runner.provide_archive(mod_id, archive_path)
        self._refresh_controls()

    def _review_manual_archive(self, mod: Mod, resolution: ArchiveResolution) -> None:
        """Ask whether a differing archive chosen by the user may be installed."""
        downloads = self._runner.downloads
        expected_size = (
            downloads.archives[mod.id].file_size if mod.id in downloads.archives else 0
        )
        if confirm_archive_mismatch(self, mod, resolution.record, expected_size):
            downloads.accept_mismatch(mod, resolution.record)
        else:
            downloads.resolve_again(mod)
        self._runner.check_again()

    def _ignore_issues(self) -> None:
        mod_ids = [
            self._issues_list.item(row).data(ROLE_MOD)
            for row in range(self._issues_list.count())
        ]
        if not self._confirm(
            tr("page.quick_install.ignore_title"),
            tr("page.quick_install.ignore_message", mods=", ".join(mod_ids)),
        ):
            return
        self._issues_panel.hide()
        self._runner.ignore(mod_ids)
        self._refresh_controls()

    # ========================================
    # Installation
    # ========================================

    def _resolve_undetermined(self, positions: list[tuple[int, int]]) -> None:
        """Ask what each unproven operation of the resumed run became."""
        executor = self._runner.installation.executor
        self._notifier.notify(
            tr("page.quick_install.notification_title"), tr("page.installation.decision_title")
        )
        for sequence, position in positions:
            operation = executor.journal.sequences[sequence].operations[position]
            dialog = DecisionDialog(
                tr("page.installation.decision_title"),
                tr("page.installation.decision_message", component=operation.reference),
                operation.messages,
                OPERATION_CHOICES,
                default=None,
                cancellable=True,
                parent=self,
            )
            dialog.exec()
            if dialog.decision is None:
                self._runner.give_up_installation()
                return
            try:
                executor.decide(sequence, position, dialog.decision)
            except OSError as error:
                self._on_installation_problem(str(error))
                self._runner.give_up_installation()
                return
        self._runner.install()

    def _on_component_started(
        self, _position: int, component_id: str, mod_name: str, component_name: str
    ) -> None:
        game_name = self._sequence_game_name(self._runner.installation.current_sequence)
        if game_name:
            text = tr(
                "page.quick_install.progress.installation_sequence",
                mod=mod_name,
                component=component_name,
                game=game_name,
            )
        else:
            text = tr(
                "page.quick_install.progress.installation",
                mod=mod_name,
                component=component_name,
            )
        self._show_progress(*self._installation_counts(), text)
        self._append_log(
            tr("page.installation.component_started", component=component_id, mod=mod_name),
            COLOR_INFO,
        )

    def _on_component_finished(self, component_id: str, result: object) -> None:
        self._show_progress(*self._installation_counts(), self._progress_text)
        status = tr(f"page.installation.status.{result.status.value}")
        self._append_log(f"{status}: {component_id}")

    def _installation_counts(self) -> tuple[int, int]:
        """Components settled and components of the whole run, pauses left aside."""
        journal = self._runner.installation.journal
        operations = [
            op for seq in journal.sequences for op in seq.operations if not op.is_pause
        ]
        return sum(not op.needs_work for op in operations), max(len(operations), 1)

    def _sequence_game_name(self, index: int) -> str:
        """Game installed by a sequence, named only when the game has several of them."""
        game_manager = self.state_manager.get_game_manager()
        game = game_manager.get(self.state_manager.get_selected_game())
        if game is None or not game.has_multiple_sequences or index >= len(game.sequences):
            return ""
        game_code = game.sequences[index].game
        referenced = game_manager.get(game_code)
        return referenced.name if referenced else game_code

    def _on_installation_error(self, component_id: str, errors: list[str]) -> None:
        self._ask_installation_decision(
            tr("page.installation.error_title"),
            tr("page.installation.error_message", component=component_id),
            errors,
            ERROR_CHOICES,
            UserDecision.STOP,
        )

    def _on_installation_warning(self, component_id: str, warnings: list[str]) -> None:
        self._ask_installation_decision(
            tr("page.installation.warning_title"),
            tr("page.installation.warning_message", component=component_id),
            warnings,
            WARNING_CHOICES,
            UserDecision.SKIP,
        )

    def _ask_installation_decision(
        self,
        title: str,
        message: str,
        details: list[str],
        choices: tuple[tuple[str, UserDecision], ...],
        default: UserDecision,
    ) -> None:
        session = self._runner.installation
        if self._closing or session.is_cancelling:
            return
        self._notifier.notify(tr("page.quick_install.notification_title"), message)
        dialog = DecisionDialog(title, message, details, choices, default, parent=self)
        dialog.exec()
        session.set_user_decision(dialog.decision)

    def _on_installation_problem(self, detail: str) -> None:
        message = tr("page.installation.recovery", detail=detail)
        self._append_log(message, COLOR_ERROR)
        if not self._closing:
            QMessageBox.critical(self, tr("page.installation.recovery_title"), message)

    def _launch_game(self) -> None:
        """Start the installed game from its folder, as its shortcut would."""
        executable = self._runner.game_executable()
        if executable is None:
            return
        logger.info("Launching the game: %s", executable)
        started, _pid = QProcess.startDetached(str(executable), [], str(executable.parent))
        if not started:
            QMessageBox.critical(
                self,
                tr("page.quick_install.failed_title"),
                tr("page.quick_install.launch_failed", path=str(executable)),
            )

    # ========================================
    # Finish
    # ========================================

    def _finish_run(self) -> None:
        """Close the played run, then start over from the first page."""
        try:
            self._runner.installation.executor.finish()
        except InstallationError as error:
            QMessageBox.critical(self, tr("page.installation.recovery_title"), str(error))
            return
        self._done = False
        logger.info("Quick installation run closed")
        self.state_manager.reset_workflow()

    # ========================================
    # Display helpers
    # ========================================

    def _append_log(self, text: str, color: str = COLOR_TEXT) -> None:
        """Append a line; each line states its color, an HTML line keeping the last one."""
        text = text.rstrip("\n")
        if not text:
            return
        escaped = html.escape(text).replace("\n", "<br>")
        self._log.appendHtml(f'<span style="color: {color};">{escaped}</span>')

    def _on_log_toggled(self, shown: bool) -> None:
        self._log.setVisible(shown)
        self._log_toggle.setText(
            tr("page.quick_install.hide_log" if shown else "page.quick_install.show_log")
        )

    def _refresh_controls(self) -> None:
        runner = self._runner
        installation = runner.installation
        if installation.is_installing:
            key = (
                "page.installation.btn_resume"
                if installation.is_paused
                else "page.installation.btn_pause"
            )
            self._btn_run.setEnabled(not installation.pause_pending)
        else:
            key = "page.quick_install.btn_resume"
            self._btn_run.setEnabled(not runner.is_running and not self._done)
        self._btn_run.setText(tr(key))
        self._btn_stop.setEnabled(runner.is_running)
        self._btn_custom.setEnabled(not self._done)
        self.notify_navigation_changed()

    # ========================================
    # BasePage implementation
    # ========================================

    def get_page_id(self) -> str:
        return QUICK_INSTALL_PAGE_ID

    def get_page_title(self) -> str:
        return tr("page.quick_install.title")

    def get_additional_buttons(self) -> list[QPushButton]:
        return [self._btn_run, self._btn_stop, self._btn_custom]

    @staticmethod
    def should_skip_page() -> bool:
        """Reached only from the installation type page, never in sequence."""
        return True

    @staticmethod
    def get_previous_page_id() -> str | None:
        return INSTALLATION_TYPE_PAGE_ID

    def can_go_to_previous_page(self) -> bool:
        return not self._runner.is_running and not self._runner.is_resumable

    def get_next_button_config(self) -> ButtonConfig:
        """Finish closes the played run."""
        return ButtonConfig(
            enabled=self._done, text=tr("page.installation.btn_finish"), icon=BUTTON_ICON_FINISH
        )

    def can_go_to_next_page(self) -> bool:
        return self._done

    def validate(self) -> bool:
        """Next is Finish here: it closes the run, then the workflow starts over."""
        if self._done:
            self._finish_run()
        return False

    def on_page_shown(self) -> None:
        """Start the run the user asked for; otherwise it waits for them to resume it.

        Reopened at startup, the page never starts downloading or installing by itself.
        """
        super().on_page_shown()
        runner = self._runner
        if runner.is_running or self._done:
            return

        page_id = self.get_page_id()
        start_requested = self.state_manager.get_page_option(
            page_id, QUICK_INSTALL_START_OPTION, False
        )
        self.state_manager.set_page_option(page_id, QUICK_INSTALL_START_OPTION, False)

        runner.installation.executor.load()
        if runner.installation.executor.is_played:
            runner.phase = QuickPhase.INSTALLATION
            self._show_result()
        elif start_requested and not runner.is_resumable:
            self._start()
        else:
            self._activity_label.setText(tr("page.quick_install.resumable"))
            self._refresh_controls()

    def has_critical_task(self) -> bool:
        return super().has_critical_task() or self._runner.is_running

    def request_shutdown(self) -> None:
        """Nothing new starts; WeiDU is asked to finish its batch."""
        super().request_shutdown()
        self._runner.shutdown()
        worker = self._runner.installation.worker
        if worker and worker.isRunning():
            worker.stop()

    def cancel_shutdown(self) -> None:
        super().cancel_shutdown()
        self._runner.installation.cancel_shutdown()

    def retranslate_ui(self) -> None:
        self._show_steps()
        self._btn_stop.setText(tr("page.installation.btn_stop"))
        self._btn_custom.setText(tr("page.quick_install.btn_custom_mode"))
        self._btn_retry.setText(tr("page.quick_install.btn_retry"))
        self._btn_provide.setText(tr("page.quick_install.btn_provide_archive"))
        self._btn_ignore.setText(tr("page.quick_install.btn_ignore"))
        self._btn_launch.setText(tr("page.quick_install.btn_launch_game"))
        self._btn_export_logs.setText(tr("page.installation.btn_diagnostic"))
        self._btn_export_logs.setToolTip(tr("page.installation.btn_diagnostic_tooltip"))
        self._on_log_toggled(self._log_toggle.isChecked())
        self._refresh_controls()
