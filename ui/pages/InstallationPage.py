"""
Installation page for mod installation process.
"""

from enum import Enum, auto
import logging

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from constants import PROGRESS_IDLE_FORMAT
from core.AppServices import AppServices
from core.InstallationExecutor import DisplayedPlan, InstallationError
from core.InstallationJournal import InstallationJournal, ReconciliationReport
from core.InstallationRows import InstallationRows
from core.InstallationUninstaller import UninstallPlan, UninstallWorker
from core.InstallationWorker import InstallationWorker
from core.StateManager import StateManager
from core.TranslationManager import tr
from core.weidu_types import ComponentStatus, InstallResult
from ui.ButtonIcons import button_icon
from ui.pages.BasePage import BasePage, ButtonConfig
from ui.pages.installation.InstallationRunController import (
    DecisionDialog,
    InstallationRunController,
    RunAction,
)
from ui.pages.installation.InstallationTable import InstallationTable, RowAction
from ui.Stylesheet import (
    BUTTON_ICON_CANCEL,
    BUTTON_ICON_DIAGNOSTIC,
    BUTTON_ICON_FINISH,
    BUTTON_ICON_STOP,
    COLOR_ERROR,
    COLOR_INFO,
    COLOR_STATUS_COMPLETE,
    COLOR_WARNING,
    MARGIN_STANDARD,
    SPACING_LARGE,
    SPACING_SMALL,
)
from ui.widgets.InstallationLogPanel import InstallationLogPanel
from ui.widgets.TaskTablePanel import TaskTablePanel

# Width, in characters, of the rules framing installation log sections
INSTALL_OUTPUT_RULE_WIDTH = 80

# Width of the installation options column, and initial share of the table over the log
INSTALL_OPTIONS_MAX_WIDTH = 200
INSTALL_TABLE_STRETCH = 65
INSTALL_LOG_STRETCH = 35


logger = logging.getLogger(__name__)


class UninstallConfirmation(Enum):
    """Only choice of the uninstall dialog besides cancelling it."""

    CONFIRM = auto()


UNINSTALL_CHOICES: tuple[tuple[str, UninstallConfirmation], ...] = (
    ("page.installation.uninstall.confirm", UninstallConfirmation.CONFIRM),
)


# ============================================================================
# Installation Page
# ============================================================================


class InstallationPage(BasePage):
    """Page presenting an installation run; InstallationExecutor makes the decisions."""

    def __init__(self, state_manager: StateManager, services: AppServices):
        super().__init__(state_manager, services)

        self._mod_manager = self.services.mods
        self._session = services.installation
        self._executor = self._session.executor
        self._uninstall_worker: UninstallWorker | None = None
        self._rows = InstallationRows(self._mod_manager)
        # Position in the log of the output of each component, for this display
        self._log_anchors: dict[tuple[int, int], int] = {}

        # The queue changed since the games were last checked: Resume checks them
        # again before Finish is offered.
        self._needs_verification = False

        # UI components
        self._table_panel: TaskTablePanel | None = None
        self._table: InstallationTable | None = None
        self._log: InstallationLogPanel | None = None
        self._input_text: QLineEdit | None = None
        self._progress_bar: QProgressBar | None = None
        self._btn_run_action: QPushButton | None = None
        self._btn_stop: QPushButton | None = None
        self._btn_cancel: QPushButton | None = None
        self._btn_diagnostic: QPushButton | None = None

        self._create_widgets()
        self._run = InstallationRunController(self, self._log)
        self._create_additional_buttons()
        self._connect_session()

        logger.info("InstallPage initialized")

    # ========================================
    # UI Creation
    # ========================================

    def _create_widgets(self):
        """Create page UI layout."""
        layout = QVBoxLayout(self)
        layout.setSpacing(SPACING_SMALL)
        layout.setContentsMargins(
            MARGIN_STANDARD, MARGIN_STANDARD, MARGIN_STANDARD, MARGIN_STANDARD
        )

        # The table spans the whole width; the log and the options share the lower part.
        bottom = QWidget()
        hlayout = QHBoxLayout(bottom)
        hlayout.setSpacing(SPACING_LARGE)
        hlayout.setContentsMargins(0, 0, 0, 0)
        self._log = InstallationLogPanel()
        hlayout.addWidget(self._log, stretch=1)
        hlayout.addWidget(self._create_options_panel())

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(True)
        splitter.addWidget(self._create_table_panel())
        splitter.addWidget(bottom)
        splitter.setStretchFactor(0, INSTALL_TABLE_STRETCH)
        splitter.setStretchFactor(1, INSTALL_LOG_STRETCH)
        splitter.setCollapsible(0, False)

        layout.addWidget(splitter, stretch=1)

        # Progress bar
        self._progress_bar = QProgressBar()
        self._progress_bar.setTextVisible(True)
        self._progress_bar.setFormat(PROGRESS_IDLE_FORMAT)
        layout.addWidget(self._progress_bar)

    def _create_table_panel(self) -> QWidget:
        """Planned components in installation order, with their state."""
        self._table = InstallationTable(self._can_perform)
        self._table.action_requested.connect(self._perform)
        self._table.log_requested.connect(self._show_component_log)

        self._table_panel = TaskTablePanel(
            self._table, "page.installation.lbl_components", framed=True, with_progress=False
        )
        return self._table_panel

    def _create_options_panel(self) -> QWidget:
        """Installation options and the input sent to WeiDU prompts."""
        panel = QFrame()
        panel.setFrameShape(QFrame.Shape.StyledPanel)
        panel.setMaximumWidth(INSTALL_OPTIONS_MAX_WIDTH)

        layout = QVBoxLayout(panel)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSpacing(SPACING_SMALL)
        layout.setContentsMargins(0, 0, 0, 0)

        layout.addStretch()

        self._cb_batch_install = QCheckBox()
        self._cb_batch_install.stateChanged.connect(self._on_batch_install_changed)
        self._cb_batch_install.setChecked(True)
        layout.addWidget(self._cb_batch_install)

        self._cb_pause_on_warning = QCheckBox()
        self._cb_pause_on_error = QCheckBox()
        for checkbox in (self._cb_pause_on_warning, self._cb_pause_on_error):
            checkbox.setChecked(True)
            checkbox.stateChanged.connect(self._on_pause_settings_changed)
            layout.addWidget(checkbox)

        hlayout = QHBoxLayout()
        self._input_text = QLineEdit()
        self._input_text.setEnabled(False)
        self._input_text.setMaximumWidth(150)
        hlayout.addWidget(self._input_text)

        self._btn_send_input = self._create_action_button(self._send_input_text, enabled=False)
        hlayout.addWidget(self._btn_send_input)

        layout.addLayout(hlayout)

        return panel

    def _create_additional_buttons(self):
        """Create action buttons."""
        self._btn_run_action = self._create_action_button(self._on_run_action)

        self._btn_stop = self._create_action_button(self._stop_installation, enabled=False)
        self._btn_stop.setIcon(button_icon(BUTTON_ICON_STOP))

        self._btn_cancel = self._create_action_button(self._cancel_installation, enabled=False)
        self._btn_cancel.setIcon(button_icon(BUTTON_ICON_CANCEL))

        self._btn_diagnostic = self._create_action_button(self._run.export_diagnostic)
        self._btn_diagnostic.setIcon(button_icon(BUTTON_ICON_DIAGNOSTIC))

    # ========================================
    # Installation Control
    # ========================================

    def _connect_session(self) -> None:
        """Follow the shared installation session while the page is shown."""
        session = self._session
        for signal, slot in (
            (session.state_changed, self._refresh_controls),
            (session.problem, self._run.report_problem),
            (session.sequence_started, self._on_sequence_started),
            (session.sequence_completed, self._on_sequence_complete),
            (session.run_played, self._on_all_sequences_complete),
            (session.run_stopped, self._on_installation_stopped),
            (session.cancellation_ready, self._finish_cancellation),
            (session.dependents_blocked, self._show_blocked),
            (session.batch_started, self._on_batch_started),
            (session.component_started, self._on_component_started),
            (session.component_finished, self._on_component_finished),
            (session.output_received, self._on_output_received),
            (session.error_occurred, self._run.on_error_occurred),
            (session.warning_occurred, self._run.on_warning_occurred),
            (session.installation_paused, self._on_installation_paused),
            (session.installation_retryed, self._on_installation_retryed),
            (session.command_created, self._on_command_created),
        ):
            self._follow_while_shown(signal, slot)

    def _run_action(self) -> RunAction:
        """Action offered by the main button in the current state of the run."""
        idle = RunAction.RESUME if self._executor.is_active else RunAction.START
        return self._run.run_action(self._can_finish(), idle)

    def _on_run_action(self) -> None:
        """Start, pause or resume the run, or launch the game once it is played."""
        self._run.perform(self._run_action(), self._start_installation)

    def _start_installation(self):
        """Start a new run, or resume the active one once its state is decided."""
        if self._session.is_installing or self._is_uninstalling:
            return

        self._executor.load()
        if not self._ensure_readable_journal():
            return
        report = self._session.open()
        if report is None:
            return

        self._show_catalogue_changes(report.catalogue_changes)
        self._show_reconciliation(report.reconciliation)
        if not self._run.resolve_undetermined(report.reconciliation.undetermined):
            self._executor.release()
            return

        logger.info("Installation started (resumed: %s)", report.resumed)
        self._session.run()

    def _on_sequence_started(self, number: int, total: int, folder: str) -> None:
        self._append_banner(
            "#",
            [
                tr("page.installation.sequence.started", current=number + 1, total=total),
                tr("page.installation.sequence.folder", folder=folder),
            ],
            COLOR_INFO,
        )
        self._refresh_table()
        self._refresh_progress()

    def _stop_installation(self):
        """Interrupt WeiDU at once, after a single confirmation; the run stays resumable."""
        if not self._session.is_installing or not self._session.worker:
            return

        if self._run.confirm_stop():
            self._session.stop()

    def _cancel_installation(self):
        """Abandon the run after a single confirmation; a running WeiDU is interrupted at once."""
        if not self._can_cancel():
            return

        if not self._confirm(
            tr("page.installation.cancel_title"), tr("page.installation.cancel_message")
        ):
            return

        logger.info("Installation cancellation confirmed")
        if self._session.cancel():
            self._finish_cancellation()

    def _finish_cancellation(self) -> None:
        """Close the cancelled run, once no worker runs any more."""
        if self._executor.is_active and not self._run.close_run(self._executor.cancel):
            self._refresh_controls()
            return

        self._refresh_controls()
        self.workflow_reset_requested.emit()

        logger.info("Installation cancelled, navigating to installation_type page")

    def _can_cancel(self) -> bool:
        """A run can be cancelled while it is running, interrupted or suspended."""
        return self._executor.is_active and not self._executor.is_played

    def _can_finish(self) -> bool:
        """Finish is offered once nothing is left to install and the games were checked."""
        return (
            self._executor.is_played
            and not self._needs_verification
            and not self._session.is_installing
            and not self._is_uninstalling
        )

    def _finish_run(self) -> None:
        """Close the played run, then go back to the first step.

        Only a run leaving components out asks first: they can no longer be retried in it.
        """
        if not self._can_finish():
            return
        if not self._run.finish_run():
            self._refresh_controls()
            return

        self.workflow_reset_requested.emit()
        logger.info("Installation run finished, back to the first step")

    def _send_input_text(self):
        """Send input text."""
        text = self._input_text.text()
        if text:
            self._session.send_input(text)

    # ========================================
    # Shutdown
    # ========================================

    def request_shutdown(self) -> None:
        """Ask WeiDU to finish; a forced stop is offered if it does not exit."""
        super().request_shutdown()
        self._session.shutdown()
        self._run.stop_workers(self._running_workers, offer_force=self._following)

    def cancel_shutdown(self) -> None:
        """The application stays open: the next sequences may start again."""
        super().cancel_shutdown()
        self._session.cancel_shutdown()

    def _running_workers(self) -> list[InstallationWorker | UninstallWorker]:
        workers = (self._session.worker, self._uninstall_worker)
        return [worker for worker in workers if worker and worker.isRunning()]

    # ========================================
    # Journal and decisions
    # ========================================

    @property
    def _journal(self) -> InstallationJournal | None:
        return self._executor.journal

    def _ensure_readable_journal(self) -> bool:
        """Offer to set an unreadable journal aside; False keeps the page blocked."""
        if not self._executor.load_error:
            return True

        if not self._confirm(
            tr("page.installation.journal_unreadable_title"),
            tr(
                "page.installation.journal_unreadable",
                path=str(self._executor.journal_path),
                error=self._executor.load_error,
            ),
            refuse_by_default=True,
        ):
            return False
        try:
            target = self._executor.set_aside_unreadable_journal()
        except OSError as error:
            self._run.report_problem(str(error))
            return False
        self._log.append(
            tr("page.installation.journal_set_aside", path=str(target)), COLOR_WARNING
        )
        return True

    def _show_catalogue_changes(self, references: list[str]) -> None:
        if references:
            self._log.append(
                tr("page.installation.catalogue_changed", components=", ".join(references)),
                COLOR_WARNING,
            )

    def _show_reconciliation(self, report: ReconciliationReport) -> None:
        if report.reopened:
            self._log.append(
                tr("page.installation.log_reopened", components=", ".join(report.reopened)),
                COLOR_WARNING,
            )
        if report.unexpected:
            self._log.append(
                tr("page.installation.log_unexpected", entries="\n".join(report.unexpected)),
                COLOR_WARNING,
            )

    # ========================================
    # Worker Signal Handlers
    # ========================================

    def _on_batch_started(self, current: int, total: int, mod_id: str):
        """Handle batch start."""
        self._btn_send_input.setEnabled(True)
        self._input_text.setEnabled(True)
        mod = self._mod_manager.get_mod_by_id(mod_id)

        logger.info("Batch %d/%d : %s", current, total, mod.name)
        self._append_banner(
            "=",
            [
                tr(
                    "page.installation.batch_started",
                    current=current,
                    total=total,
                    mod=mod.local_name,
                )
            ],
        )

    def _on_component_started(
        self, position: int, component_id: str, mod_name: str, component_name: str
    ):
        """Show the component WeiDU is installing in the table, the progress bar and the log."""
        logger.info("Installing: %s", component_id)
        key = (self._session.current_sequence, position)
        self._table.component_started(key)
        # QProgressBar expands %v, %m and %p in its format.
        label = f"{mod_name} — {component_name}".replace("%", "%%")
        self._progress_bar.setFormat(f"{label} - %p%")
        self._log_anchors[key] = self._log.end_position()
        self._log.append(
            f"\n>>> {tr('page.installation.component_started', component=component_id, mod=mod_name)}\n",
            color=COLOR_INFO,
        )

    def _on_component_finished(self, component_id: str, result: InstallResult):
        """Display a recorded result in the table and the output."""
        self._table.batch_finished()
        self._refresh_table()
        self._refresh_progress()

        status_color = {
            ComponentStatus.SUCCESS: COLOR_STATUS_COMPLETE,
            ComponentStatus.WARNING: COLOR_WARNING,
            ComponentStatus.ERROR: COLOR_ERROR,
            ComponentStatus.STOPPED: COLOR_ERROR,
            ComponentStatus.UNKNOWN: COLOR_ERROR,
            ComponentStatus.BLOCKED: COLOR_WARNING,
            ComponentStatus.ALREADY_INSTALLED: COLOR_INFO,
        }.get(result.status)

        status_text = tr(f"page.installation.status.{result.status.value}")
        self._log.append(f"\n<<< {status_text}: {component_id}\n", color=status_color)

        for warning in result.warnings[:5]:
            self._log.append(f"  ⚠ {warning}", COLOR_WARNING)
        for error in result.errors[:5]:
            self._log.append(f"  ✖ {error}", COLOR_ERROR)

    def _on_output_received(self, text: str, stream_type: str):
        self._log.append_stream(text, stream_type)

    def _on_sequence_complete(self, number: int) -> None:
        self._append_banner(
            "#",
            [tr("page.installation.sequence.complete", sequence=number + 1)],
            COLOR_STATUS_COMPLETE,
        )

    def _on_all_sequences_complete(self, report: ReconciliationReport) -> None:
        """Show the result of the games check; the run stays open until Finish."""
        self._needs_verification = False
        self._refresh_controls()
        self._show_reconciliation(report)
        if self._executor.is_played:
            self._log.append(
                tr("page.installation.summary.ready_to_finish"), COLOR_STATUS_COMPLETE
            )

        self.save_state()
        self._refresh_table()

    def _on_installation_stopped(self, last_index: int):
        """Show where the run stopped; it stays resumable."""
        self._table.batch_finished()
        self._refresh_table()

        if self._closing:
            return
        self._log.append(
            f"\n{tr('page.installation.stopped_message', index=last_index)}\n",
            color=COLOR_WARNING,
        )

    def _on_installation_paused(self, last_index: int, description: str):
        """Show the pause; the session already switched to the paused state."""
        logger.info("Installation paused at batch %d", last_index)

        if description:
            self._log.append(
                f"\n{tr('page.installation.paused_with_description', description=description)}\n",
                color=COLOR_WARNING,
            )
        else:
            self._log.append(f"\n{tr('page.installation.paused')}\n", color=COLOR_WARNING)

    def _on_installation_retryed(self) -> None:
        """Handle retry."""
        self._btn_send_input.setEnabled(True)
        self._input_text.setEnabled(True)
        self._refresh_progress()

    def _on_command_created(self, command: str) -> None:
        self._log.append(
            f"\n{command}\n\n",
            color=COLOR_INFO,
        )

    def _show_blocked(self, components: list[str]) -> None:
        for reference in components:
            self._log.append(
                f"{tr('page.installation.status.blocked')}: {reference}", COLOR_ERROR
            )
        self._refresh_table()

    # ========================================
    # Queue edition: uninstall, ignore, requeue
    # ========================================

    @property
    def _is_uninstalling(self) -> bool:
        return self._uninstall_worker is not None

    def _can_perform(self, action: RowAction, sequence: int, position: int) -> bool:
        """Row actions are offered while no WeiDU process runs or waits to run."""
        if self._session.is_installing or self._is_uninstalling or not self._executor.is_active:
            return False
        allowed = {
            RowAction.UNINSTALL: self._executor.can_uninstall,
            RowAction.IGNORE: self._journal.can_ignore,
            RowAction.REQUEUE: self._journal.can_requeue,
        }[action]
        return allowed(sequence, position)

    def _perform(self, action: RowAction, sequence: int, position: int) -> None:
        if not self._can_perform(action, sequence, position):
            return
        if action == RowAction.UNINSTALL:
            self._uninstall_component(sequence, position)
        else:
            self._edit_queue(action, sequence, position)

    def _edit_queue(self, action: RowAction, sequence: int, position: int) -> None:
        """Ignore or requeue a component, under the run lock."""
        reference = self._journal.sequences[sequence].operations[position].reference
        if not self._session.acquire_run_lock():
            return
        try:
            if action == RowAction.IGNORE:
                self._executor.ignore(sequence, position)
                message = tr("page.installation.queue.ignored", component=reference)
            else:
                released = self._executor.requeue(sequence, position)
                message = tr("page.installation.queue.requeued", component=reference)
                if released:
                    message += "\n" + tr(
                        "page.installation.queue.released", components=", ".join(released)
                    )
        except OSError as error:
            self._run.report_problem(str(error))
            return
        finally:
            self._executor.release()

        self._needs_verification = True
        self._log.append(message, COLOR_INFO)
        self._refresh_controls()
        self._refresh_table()
        self._refresh_progress()

    def _uninstall_component(self, sequence: int, position: int) -> None:
        """Confirm, then remove a component and everything installed after it."""
        try:
            plan = self._executor.plan_uninstall(sequence, position)
        except InstallationError as error:
            self._run.report_problem(str(error))
            return
        if not self._confirm_uninstall(plan):
            return

        if not self._session.acquire_run_lock():
            return
        try:
            worker = self._executor.create_uninstall_worker(plan)
        except (InstallationError, OSError) as error:
            self._executor.release()
            self._run.report_problem(str(error))
            return

        logger.info(
            "Uninstalling %s in %d WeiDU processes", plan.target_reference, len(plan.steps)
        )
        self._append_rule("=", COLOR_INFO, blank_after=False)
        self._log.append(
            tr("page.installation.uninstall.started", component=plan.target_reference),
            COLOR_INFO,
        )
        self._append_rule("=", COLOR_INFO, blank_after=False)

        self._uninstall_worker = worker
        worker.step_started.connect(self._on_uninstall_step_started)
        worker.step_finished.connect(self._on_uninstall_step_finished)
        worker.output_received.connect(self._on_output_received)
        worker.command_created.connect(self._on_command_created)
        worker.failed.connect(self._run.report_problem)
        worker.finished.connect(self._on_uninstall_finished)
        self._refresh_controls()
        self.services.tasks.start(worker)

    def _confirm_uninstall(self, plan: UninstallPlan) -> bool:
        """Show everything the uninstallation removes and reinstalls."""
        details: list[str] = []
        sections = (
            ("page.installation.uninstall.details_reinstalled", plan.reinstalled),
            ("page.installation.uninstall.details_outside_run", plan.outside_run),
        )
        for title, references in sections:
            if references:
                if details:
                    details.append("")
                details.append(tr(title, count=len(references)))
                details += [f"  {reference}" for reference in references]

        dialog = DecisionDialog(
            tr("page.installation.uninstall.title"),
            tr("page.installation.uninstall.message", component=plan.target_reference),
            details,
            UNINSTALL_CHOICES,
            default=None,
            cancellable=True,
            parent=self,
        )
        dialog.exec()
        return dialog.decision == UninstallConfirmation.CONFIRM

    def _on_uninstall_step_started(self, current: int, total: int, keys: list) -> None:
        self._table.set_uninstalling([tuple(key) for key in keys])
        self._log.append(
            f"\n>>> {tr('page.installation.uninstall.step', current=current, total=total)}\n",
            color=COLOR_INFO,
        )

    def _on_uninstall_step_finished(self, _current: int) -> None:
        self._table.clear_uninstalling()
        self._refresh_table()
        self._refresh_progress()

    def _on_uninstall_finished(self) -> None:
        worker = self.sender()
        if self._uninstall_worker is not worker:
            return
        self._uninstall_worker = None
        self._executor.release()
        self._needs_verification = True
        self._table.clear_uninstalling()
        if not self._closing:
            self._log.append(tr("page.installation.uninstall.finished"), COLOR_STATUS_COMPLETE)
        self._refresh_controls()
        self._refresh_table()
        self._refresh_progress()

    def _show_component_log(self, sequence: int, position: int) -> None:
        """Scroll the log to the output of a component installed during this display."""
        anchor = self._log_anchors.get((sequence, position))
        if anchor is None:
            return
        self._log.show_position(anchor)

    # ========================================
    # UI Helpers
    # ========================================

    def _refresh_controls(self) -> None:
        """Enable the controls matching the run state."""
        running = self._session.is_installing
        uninstalling = self._is_uninstalling
        if not running:
            self._progress_bar.setFormat(PROGRESS_IDLE_FORMAT)
        self._refresh_run_action()
        self._btn_stop.setEnabled(running)
        self._btn_cancel.setEnabled(self._can_cancel() and not uninstalling)
        accepts_input = (running and not self._session.is_paused) or uninstalling
        self._btn_send_input.setEnabled(accepts_input)
        self._input_text.setEnabled(accepts_input)
        # Batching is part of the frozen plan; pause preferences stay adjustable.
        self._cb_batch_install.setEnabled(not running and not self._executor.is_active)
        self._btn_diagnostic.setEnabled(self._executor.has_current_run)
        self.notify_navigation_changed()

    def _refresh_run_action(self) -> None:
        """Label, icon and state of the main button."""
        self._run.show_run_action(
            self._btn_run_action, self._run_action(), available=not self._is_uninstalling
        )

    def _refresh_progress(self) -> None:
        """Operations done over the whole run, every sequence included."""
        done, total = self._journal.progress() if self._executor.is_active else (0, 0)
        self._progress_bar.setMaximum(max(total, 1))
        self._progress_bar.setValue(done)

    def _refresh_table(self) -> None:
        """Show the frozen plan of the open run, or the current order before it starts."""
        shown = self._executor.displayed_plan()
        if not shown.game or not shown.orders:
            self._table.set_rows([])
            return
        rows = self._rows.build(
            shown.game,
            shown.orders,
            shown.folders,
            shown.journal,
            self._session.is_installing,
        )
        self._table.set_rows(rows)

    def _display_installation_summary(self):
        """Display the frozen plan when a run is active."""
        shown = self._executor.displayed_plan()
        if not shown.game or not shown.orders:
            self._log.append(tr("page.installation.summary.no_data"), COLOR_WARNING)
            return

        is_resume = shown.journal is not None
        self._append_summary_header(is_resume)
        self._append_sequences(shown)

        if is_resume:
            self._append_resume_progress(shown.component_count)

        if self._executor.is_played:
            ready_key = "ready_to_finish"
        else:
            ready_key = "ready_to_resume" if is_resume else "ready"
        self._append_rule("=", COLOR_INFO)
        self._log.append(
            tr(f"page.installation.summary.{ready_key}") + "\n\n", COLOR_STATUS_COMPLETE
        )

    def _append_banner(self, char: str, lines: list[str], color: str | None = None) -> None:
        """Append lines framed by two rules, after a blank line; '#' also starts each line."""
        rule = char * INSTALL_OUTPUT_RULE_WIDTH
        prefix = "# " if char == "#" else ""
        body = "\n".join(prefix + line for line in lines)
        self._log.append(f"\n{rule}\n{body}\n{rule}\n", color)

    def _append_rule(self, char: str, color: str, *, blank_after: bool = True) -> None:
        """Append a horizontal rule separating sections of the summary."""
        trailing = "\n\n" if blank_after else "\n"
        self._log.append(char * INSTALL_OUTPUT_RULE_WIDTH + trailing, color)

    def _append_summary_header(self, is_resume: bool) -> None:
        """Append the title framing the summary, depending on a resumed or new run."""
        self._append_rule("=", COLOR_INFO, blank_after=False)

        if self._executor.is_played:
            self._log.append(
                tr("page.installation.summary.played_title") + "\n", COLOR_STATUS_COMPLETE
            )
        elif is_resume:
            self._log.append(tr("page.installation.summary.resume_title") + "\n", COLOR_WARNING)
        else:
            self._log.append(tr("page.installation.summary.new_title") + "\n", COLOR_INFO)

        self._append_rule("=", COLOR_INFO)

    def _append_sequences(self, shown: DisplayedPlan) -> None:
        """Append the totals, then the folder and component count of each sequence."""
        self._log.append(
            tr("page.installation.summary.total_sequences", count=shown.game.sequence_count)
            + "\n",
            COLOR_INFO,
        )
        self._log.append(
            tr("page.installation.summary.total_components", count=shown.component_count)
            + "\n\n",
            COLOR_INFO,
        )

        for index, sequence in enumerate(shown.game.sequences):
            component_count = len(shown.orders.get(index, []))

            self._log.append(
                f"  {tr('page.installation.summary.sequence', number=index + 1)}: "
                f"{sequence.name} ({sequence.game.upper()})\n"
            )
            self._log.append(
                f"    {tr('page.installation.summary.folder')}: {shown.folders.get(sequence.game)}\n"
            )
            self._log.append(
                f"    {tr('page.installation.summary.components', count=component_count)}\n\n"
            )

    def _append_resume_progress(self, total_components: int) -> None:
        """Append how many components the interrupted run already installed."""
        self._append_rule("-", COLOR_WARNING, blank_after=False)
        self._log.append(tr("page.installation.summary.resume_info") + "\n", COLOR_WARNING)
        self._append_rule("-", COLOR_WARNING)

        installed = sum(
            op.installed for seq in self._journal.sequences for op in seq.operations
        )
        self._log.append(
            tr(
                "page.installation.summary.installed_components",
                index=installed,
                total=total_components,
            )
            + "\n",
            COLOR_INFO,
        )

    def _on_batch_install_changed(self, state: int) -> None:
        """Handle batch install checkbox change."""
        self._session.batch_install = state == Qt.CheckState.Checked.value
        logger.debug(f"Batch install: {self._session.batch_install}")

    def _on_pause_settings_changed(self) -> None:
        """Apply the pause preferences, to the running worker too."""
        self._session.set_pause_settings(
            self._cb_pause_on_error.isChecked(), self._cb_pause_on_warning.isChecked()
        )
        logger.debug(
            "Pause on error: %s, on warning: %s",
            self._session.pause_on_error,
            self._session.pause_on_warning,
        )

    def get_page_id(self) -> str:
        return "installation"

    def get_page_title(self) -> str:
        return tr("page.installation.title")

    def get_additional_buttons(self) -> list[QPushButton]:
        return [self._btn_run_action, self._btn_stop, self._btn_cancel, self._btn_diagnostic]

    def get_next_button_config(self) -> ButtonConfig:
        """Finish takes the place of Next, disabled until the installation is over."""
        return ButtonConfig(
            visible=True,
            enabled=self._can_finish(),
            text=tr("page.installation.btn_finish"),
            icon=BUTTON_ICON_FINISH,
        )

    def can_go_to_next_page(self) -> bool:
        return self._can_finish()

    def validate(self) -> bool:
        """Next is Finish here: it closes the run and the application, never navigates."""
        self._finish_run()
        return False

    def can_go_to_previous_page(self) -> bool:
        """Cannot go back once a run started, until it is finished or cancelled."""
        return (
            not self._session.is_installing
            and not self._is_uninstalling
            and not self._executor.is_active
        )

    def on_page_shown(self):
        """Called when page shown."""
        super().on_page_shown()

        self._log.clear()
        self._log_anchors.clear()

        self._ensure_readable_journal()
        self._display_installation_summary()
        self._refresh_controls()
        self._refresh_table()
        self._refresh_progress()

    def on_page_hidden(self):
        """Called when page hidden."""
        super().on_page_hidden()

        self._run.stop_workers(self._running_workers)

    def retranslate_ui(self):
        """Update UI text."""
        self._refresh_controls()

        self._btn_stop.setText(tr("page.installation.btn_stop"))
        self._btn_stop.setToolTip(tr("page.installation.btn_stop_tooltip"))
        self._btn_cancel.setText(tr("page.installation.btn_cancel"))
        self._btn_cancel.setToolTip(tr("page.installation.btn_cancel_tooltip"))
        self._btn_diagnostic.setText(tr("page.installation.btn_diagnostic"))
        self._btn_diagnostic.setToolTip(tr("page.installation.btn_diagnostic_tooltip"))
        self._btn_send_input.setText(tr("page.installation.btn_send_input"))
        self._table_panel.retranslate()
        self._log.retranslate()
        self._table.retranslate()

        self._cb_batch_install.setText(tr("page.installation.batch_install"))
        self._cb_batch_install.setToolTip(tr("page.installation.batch_install_tooltip"))
        self._cb_pause_on_warning.setText(tr("page.installation.pause_on_warning"))
        self._cb_pause_on_warning.setToolTip(tr("page.installation.pause_on_warning_tooltip"))
        self._cb_pause_on_error.setText(tr("page.installation.pause_on_error"))
        self._cb_pause_on_error.setToolTip(tr("page.installation.pause_on_error_tooltip"))

    def load_state(self) -> None:
        """Load preferences; batching comes from the plan of an active run."""
        super().load_state()

        self._executor.load()
        plan = self._journal.plan if self._executor.is_active else None
        options = self.state_manager.config.install

        self._cb_batch_install.setChecked(plan.batch if plan else options.batch_install)
        self._cb_pause_on_error.setChecked(options.pause_on_error)
        self._cb_pause_on_warning.setChecked(options.pause_on_warning)
        self._cb_batch_install.setEnabled(plan is None)
        # An unchanged box emits nothing: the shared session is given the values all the same
        self._session.batch_install = self._cb_batch_install.isChecked()
        self._on_pause_settings_changed()

    def save_state(self) -> None:
        """Save page data to state manager."""
        super().save_state()

        session = self._session
        options = self.state_manager.config.install
        options.batch_install = session.batch_install
        options.pause_on_error = session.pause_on_error
        options.pause_on_warning = session.pause_on_warning
        if not self.state_manager.save_state():
            QMessageBox.critical(
                self, tr("error.critical_title"), tr("error.state_save_failed")
            )
