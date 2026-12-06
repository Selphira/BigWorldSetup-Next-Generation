"""
Installation page for mod installation process.
"""

from collections.abc import Callable
from enum import Enum, auto
import logging
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from constants import PROGRESS_IDLE_FORMAT
from core.ComponentReference import IndexManager
from core.InstallationDiagnostic import (
    describe_evidence,
    describe_log_presence,
)
from core.InstallationExecutor import DisplayedPlan, InstallationError
from core.InstallationJournal import InstallationJournal, OperationDecision, RunOutcome
from core.InstallationReconciler import ReconciliationReport
from core.InstallationRows import InstallationRows
from core.InstallationSession import InstallationSession
from core.InstallationUninstaller import UninstallPlan, UninstallWorker
from core.InstallationWorker import InstallationWorker, UserDecision
from core.StateManager import StateManager
from core.TranslationManager import tr
from core.weidu_types import ComponentStatus, InstallResult
from ui.ButtonIcons import button_icon
from ui.pages.BasePage import BasePage, ButtonConfig
from ui.pages.installation.InstallationTable import InstallationTable, RowAction
from ui.Stylesheet import (
    BUTTON_ICON_CANCEL,
    BUTTON_ICON_DIAGNOSTIC,
    BUTTON_ICON_FINISH,
    BUTTON_ICON_PAUSE,
    BUTTON_ICON_PAUSE_PENDING,
    BUTTON_ICON_START,
    BUTTON_ICON_STOP,
    COLOR_ERROR,
    COLOR_INFO,
    COLOR_STATUS_COMPLETE,
    COLOR_WARNING,
    FONT_FAMILIES_MONOSPACE,
    FONT_SIZE_NORMAL,
    MARGIN_STANDARD,
    SPACING_LARGE,
    SPACING_SMALL,
)
from ui.widgets.DiagnosticExport import export_diagnostic
from ui.widgets.TaskTablePanel import TaskTablePanel

# Wait after a stop request before offering to force the stop of the process
PROCESS_STOP_GRACE_MS = 3000

# Installation decision dialogs listing WeiDU messages
DECISION_DIALOG_MIN_WIDTH = 700
DECISION_DETAILS_MIN_HEIGHT = 250

# Width, in characters, of the rules framing installation log sections
INSTALL_OUTPUT_RULE_WIDTH = 80

# Width of the installation options column, and initial share of the table over the log
INSTALL_OPTIONS_MAX_WIDTH = 200
INSTALL_TABLE_STRETCH = 65
INSTALL_LOG_STRETCH = 35


logger = logging.getLogger(__name__)


# ============================================================================
# Dialogs
# ============================================================================


class DecisionDialog(QDialog):
    """Ask the user to choose how an installation step goes on.

    ``decision`` keeps ``default`` when the dialog is closed without a choice.
    ``on_diagnostic`` adds a button exporting the diagnostic without closing the dialog.
    """

    def __init__(
        self,
        title: str,
        message: str,
        details: list[str],
        choices: tuple[tuple[str, Enum], ...],
        default: Enum | None,
        cancellable: bool = False,
        on_diagnostic: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        if details:
            self.setMinimumWidth(DECISION_DIALOG_MIN_WIDTH)
        self.decision: Enum | None = default

        self._create_widgets(message, details, choices, cancellable, on_diagnostic)

    def _create_widgets(
        self,
        message: str,
        details: list[str],
        choices: tuple[tuple[str, Enum], ...],
        cancellable: bool,
        on_diagnostic: Callable[[], None] | None,
    ) -> None:
        """Create dialog layout."""
        layout = QVBoxLayout(self)
        layout.setSpacing(SPACING_LARGE)

        msg = QLabel(message)
        msg.setWordWrap(True)
        layout.addWidget(msg)

        if details:
            details_text = QTextEdit()
            details_text.setReadOnly(True)
            details_text.setMinimumHeight(DECISION_DETAILS_MIN_HEIGHT)
            details_text.setPlainText("\n".join(details))
            layout.addWidget(details_text)

        button_layout = QHBoxLayout()
        for label, decision in choices:
            button = self._create_button(label)
            button.clicked.connect(lambda _=False, choice=decision: self._make_decision(choice))
            button_layout.addWidget(button)

        if cancellable:
            btn_cancel = self._create_button("page.installation.btn_cancel")
            btn_cancel.clicked.connect(self.reject)
            button_layout.addWidget(btn_cancel)

        if on_diagnostic:
            button_layout.addStretch()
            btn_diagnostic = self._create_button("page.installation.btn_diagnostic")
            btn_diagnostic.clicked.connect(on_diagnostic)
            button_layout.addWidget(btn_diagnostic)

        layout.addLayout(button_layout)

    @staticmethod
    def _create_button(label: str) -> QPushButton:
        button = QPushButton(tr(label))
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def _make_decision(self, decision: Enum) -> None:
        """Record decision and close."""
        self.decision = decision
        self.accept()


ERROR_CHOICES: tuple[tuple[str, UserDecision], ...] = (
    ("page.installation.btn_retry", UserDecision.RETRY),
    ("page.installation.btn_continue", UserDecision.SKIP),
    ("page.installation.btn_pause", UserDecision.PAUSE),
    ("page.installation.btn_stop", UserDecision.STOP),
)
WARNING_CHOICES: tuple[tuple[str, UserDecision], ...] = (
    ("page.installation.btn_continue", UserDecision.SKIP),
    ("page.installation.btn_pause", UserDecision.PAUSE),
    ("page.installation.btn_stop", UserDecision.STOP),
)
OPERATION_CHOICES: tuple[tuple[str, OperationDecision], ...] = (
    ("page.installation.decision_installed", OperationDecision.CONFIRM_INSTALLED),
    ("page.installation.decision_retry", OperationDecision.RETRY),
    ("page.installation.decision_failed", OperationDecision.ACCEPT_FAILURE),
)


class UninstallConfirmation(Enum):
    """Only choice of the uninstall dialog besides cancelling it."""

    CONFIRM = auto()


UNINSTALL_CHOICES: tuple[tuple[str, UninstallConfirmation], ...] = (
    ("page.installation.uninstall.confirm", UninstallConfirmation.CONFIRM),
)


class RunAction(Enum):
    """Action of the main button, which depends on the state of the run."""

    START = auto()
    RESUME = auto()
    PAUSE = auto()
    PAUSE_PENDING = auto()


# Label, tooltip and icon of the main button for each action
RUN_ACTION_BUTTONS: dict[RunAction, tuple[str, str, str]] = {
    RunAction.START: (
        "page.installation.btn_start",
        "page.installation.btn_start_tooltip",
        BUTTON_ICON_START,
    ),
    RunAction.RESUME: (
        "page.installation.btn_resume",
        "page.installation.btn_resume_tooltip",
        BUTTON_ICON_START,
    ),
    RunAction.PAUSE: (
        "page.installation.btn_pause",
        "page.installation.btn_pause_tooltip",
        BUTTON_ICON_PAUSE,
    ),
    RunAction.PAUSE_PENDING: (
        "page.installation.btn_pause_pending",
        "page.installation.btn_pause_pending_tooltip",
        BUTTON_ICON_PAUSE_PENDING,
    ),
}


# ============================================================================
# Installation Page
# ============================================================================


class InstallationPage(BasePage):
    """Page presenting an installation run; InstallationExecutor makes the decisions."""

    def __init__(self, state_manager: StateManager):
        super().__init__(state_manager)

        self._mod_manager = self.state_manager.get_mod_manager()
        self._session = InstallationSession(state_manager, start_thread=self.start_task)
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
        self._lbl_log: QLabel | None = None
        self._output_text: QPlainTextEdit | None = None
        self._input_text: QLineEdit | None = None
        self._progress_bar: QProgressBar | None = None
        self._btn_run_action: QPushButton | None = None
        self._btn_stop: QPushButton | None = None
        self._btn_cancel: QPushButton | None = None
        self._btn_diagnostic: QPushButton | None = None

        self._create_widgets()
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
        hlayout.addWidget(self._create_log_panel(), stretch=1)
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

    def _create_log_panel(self) -> QWidget:
        """WeiDU output."""
        panel = QFrame()
        panel.setFrameShape(QFrame.Shape.StyledPanel)

        layout = QVBoxLayout(panel)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSpacing(SPACING_SMALL)
        layout.setContentsMargins(0, 0, 0, 0)

        self._lbl_log = self._create_section_title()
        layout.addWidget(self._lbl_log)

        self._output_text = QPlainTextEdit()
        self._output_text.setReadOnly(True)
        font = QFont()
        font.setFamilies(FONT_FAMILIES_MONOSPACE)
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPointSize(FONT_SIZE_NORMAL)
        self._output_text.setFont(font)
        layout.addWidget(self._output_text, stretch=1)

        return panel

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

        self._btn_diagnostic = self._create_action_button(self._export_diagnostic)
        self._btn_diagnostic.setIcon(button_icon(BUTTON_ICON_DIAGNOSTIC))

    # ========================================
    # Installation Control
    # ========================================

    def _connect_session(self) -> None:
        session = self._session
        session.state_changed.connect(self._refresh_controls)
        session.problem.connect(self._report_problem)
        session.sequence_started.connect(self._on_sequence_started)
        session.sequence_completed.connect(self._on_sequence_complete)
        session.run_played.connect(self._on_all_sequences_complete)
        session.run_stopped.connect(self._on_installation_stopped)
        session.cancellation_ready.connect(self._finish_cancellation)
        session.dependents_blocked.connect(self._show_blocked)
        session.batch_started.connect(self._on_batch_started)
        session.component_started.connect(self._on_component_started)
        session.component_finished.connect(self._on_component_finished)
        session.output_received.connect(self._on_output_received)
        session.error_occurred.connect(self._on_error_occurred)
        session.warning_occurred.connect(self._on_warning_occurred)
        session.installation_paused.connect(self._on_installation_paused)
        session.installation_retryed.connect(self._on_installation_retryed)
        session.command_created.connect(self._on_command_created)

    def _run_action(self) -> RunAction:
        """Action offered by the main button in the current state of the run."""
        session = self._session
        if session.is_installing:
            if session.is_paused:
                return RunAction.RESUME
            return RunAction.PAUSE_PENDING if session.pause_pending else RunAction.PAUSE
        return RunAction.RESUME if self.is_resume() else RunAction.START

    def _on_run_action(self) -> None:
        """Start, pause or resume the run, depending on its state."""
        action = self._run_action()
        if not self._session.is_installing and action in (RunAction.START, RunAction.RESUME):
            self._start_installation()
        elif action == RunAction.RESUME:
            self._session.resume()
        elif action == RunAction.PAUSE:
            self._session.pause()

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
        if not self._resolve_undetermined(report.reconciliation.undetermined):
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

        if self._confirm(
            tr("page.installation.stop_title"), tr("page.installation.stop_message")
        ):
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
        if self._executor.is_active and not self._close_run(self._executor.cancel):
            self._refresh_controls()
            return

        self._refresh_controls()
        self._reset_workflow()

        logger.info("Installation cancelled, navigating to installation_type page")

    def _can_cancel(self) -> bool:
        """A run can be cancelled while it is running, interrupted or suspended."""
        return self.is_resume() and not self._executor.is_played

    def _can_finish(self) -> bool:
        """Finish is offered once nothing is left to install and the games were checked."""
        return (
            self._executor.is_played
            and not self._needs_verification
            and not self._session.is_installing
            and not self._is_uninstalling
        )

    def _finish_run(self) -> None:
        """Close the played run, reset the workflow, then quit the application."""
        if not self._can_finish() or not self._confirm_finish():
            return
        if not self._close_run(self._executor.finish):
            self._refresh_controls()
            return

        self._reset_workflow()
        logger.info("Installation run finished, closing the application")
        self.window().close()

    def _confirm_finish(self) -> bool:
        """Ask to finish the run, recalling how many components it leaves out."""
        stats = self._journal.stats()
        missing = stats["errors"] + stats["skipped"]
        message = (
            tr("page.installation.finish_incomplete_message", count=missing)
            if self._journal.outcome() == RunOutcome.INCOMPLETE
            else tr("page.installation.finish_message")
        )
        return self._confirm(
            tr("page.installation.finish_title"), message, refuse_by_default=True
        )

    def _close_run(self, close: Callable[[], Path | None]) -> bool:
        """Finish or cancel the run under its lock; False when it stays current."""
        if not self._acquire_run_lock():
            return False
        try:
            close()
        except InstallationError as error:
            self._report_closure_failure(str(error))
            return False
        except OSError as error:
            self._report_problem(str(error))
            return False
        finally:
            self._executor.release()
        return True

    def _report_closure_failure(self, message: str) -> None:
        self._append_output(message, COLOR_ERROR)
        msg_box = QMessageBox(self)
        msg_box.setIcon(QMessageBox.Icon.Critical)
        msg_box.setWindowTitle(tr("page.installation.close_failed_title"))
        msg_box.setText(message)
        self._exec_offering_diagnostic(msg_box)

    def _reset_workflow(self) -> None:
        """Forget the selection and the order, then go back to the first step."""
        indexes = IndexManager.get_indexes()
        indexes.clear_selection()
        indexes.clear_selection_violations()
        indexes.clear_order_violations()
        self.state_manager.reset_workflow()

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
        for worker in self._running_workers():
            self._request_worker_stop(worker)

    def cancel_shutdown(self) -> None:
        """The application stays open: the next sequences may start again."""
        super().cancel_shutdown()
        self._session.cancel_shutdown()

    def _running_workers(self) -> list[InstallationWorker | UninstallWorker]:
        workers = (self._session.worker, self._uninstall_worker)
        return [worker for worker in workers if worker and worker.isRunning()]

    def _request_worker_stop(self, worker: InstallationWorker | UninstallWorker) -> None:
        worker.stop()

        def offer_force() -> None:
            if worker not in self._running_workers():
                return
            if not worker.has_live_process():
                return
            if self._confirm(
                tr("page.installation.stop_title"),
                tr("page.installation.force_stop"),
                refuse_by_default=True,
            ):
                worker.force_stop()

        QTimer.singleShot(PROCESS_STOP_GRACE_MS, self, offer_force)

    # ========================================
    # Journal and decisions
    # ========================================

    @property
    def _journal(self) -> InstallationJournal | None:
        return self._executor.journal

    def is_resume(self) -> bool:
        """Whether a run is open: running, interrupted, suspended or played."""
        return self._executor.is_active

    def _acquire_run_lock(self) -> bool:
        """Take the run lock; on failure, the problem is reported and it stays released."""
        return self._session.acquire_run_lock()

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
            self._report_problem(str(error))
            return False
        self._append_output(
            tr("page.installation.journal_set_aside", path=str(target)), COLOR_WARNING
        )
        return True

    def _resolve_undetermined(self, positions: list[tuple[int, int]]) -> bool:
        """Ask the user what each unproven operation became; False when they cancel."""
        for sequence, position in positions:
            operation = self._journal.sequences[sequence].operations[position]
            details = self._describe_operation(sequence, position)
            dialog = DecisionDialog(
                tr("page.installation.decision_title"),
                tr("page.installation.decision_message", component=operation.reference),
                details,
                OPERATION_CHOICES,
                default=None,
                cancellable=True,
                on_diagnostic=self._export_diagnostic,
                parent=self,
            )
            dialog.exec()
            if dialog.decision is None:
                return False
            try:
                self._executor.decide(sequence, position, dialog.decision)
            except OSError as error:
                self._report_problem(str(error))
                return False
        return True

    def _describe_operation(self, sequence: int, position: int) -> list[str]:
        operation = self._journal.sequences[sequence].operations[position]
        lines = [
            f"{tr('page.installation.summary.sequence', number=sequence + 1)} — "
            f"{tr(f'page.installation.status.{operation.status.value}')}"
        ]
        if operation.evidence:
            lines.append(describe_evidence(operation.evidence))
        lines.append(
            tr(
                "page.installation.log_now",
                log=describe_log_presence(self._executor.is_logged(sequence, position)),
            )
        )
        return lines + operation.messages

    def _show_catalogue_changes(self, references: list[str]) -> None:
        if references:
            self._append_output(
                tr("page.installation.catalogue_changed", components=", ".join(references)),
                COLOR_WARNING,
            )

    def _show_reconciliation(self, report: ReconciliationReport) -> None:
        if report.reopened:
            self._append_output(
                tr("page.installation.log_reopened", components=", ".join(report.reopened)),
                COLOR_WARNING,
            )
        if report.unexpected:
            self._append_output(
                tr("page.installation.log_unexpected", entries="\n".join(report.unexpected)),
                COLOR_WARNING,
            )

    def _export_diagnostic(self) -> None:
        export_diagnostic(self, self._executor)

    def _report_problem(self, detail: str) -> None:
        message = tr("page.installation.recovery", detail=detail)
        self._append_output(message, COLOR_ERROR)
        worker = self._session.worker
        if self._closing and not (worker and worker.has_live_process()):
            return

        msg_box = QMessageBox(self)
        msg_box.setIcon(QMessageBox.Icon.Critical)
        msg_box.setWindowTitle(tr("page.installation.recovery_title"))
        msg_box.setText(message)
        self._exec_offering_diagnostic(msg_box)

    def _exec_offering_diagnostic(self, msg_box: QMessageBox) -> None:
        """Show a message box with an export button while a current run exists to export."""
        msg_box.addButton(QMessageBox.StandardButton.Ok)
        export_button = None
        if self._executor.has_current_run:
            export_button = msg_box.addButton(
                tr("page.installation.btn_diagnostic"), QMessageBox.ButtonRole.ActionRole
            )
        msg_box.exec()
        if export_button is not None and msg_box.clickedButton() is export_button:
            self._export_diagnostic()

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
        self._log_anchors[key] = self._output_text.document().characterCount() - 1
        self._append_output(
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
        self._append_output(f"\n<<< {status_text}: {component_id}\n", color=status_color)

        for warning in result.warnings[:5]:
            self._append_output(f"  ⚠ {warning}", COLOR_WARNING)
        for error in result.errors[:5]:
            self._append_output(f"  ✖ {error}", COLOR_ERROR)

    def _on_output_received(self, text: str, stream_type: str):
        """Handle real-time output (stdout/stderr)."""
        color = COLOR_ERROR if stream_type == "stderr" else None
        self._append_output(text, color, newline=False)

    def _on_error_occurred(self, component_id: str, errors: list[str]) -> None:
        self._ask_worker_decision(
            tr("page.installation.error_title"),
            tr("page.installation.error_message", component=component_id),
            errors,
            ERROR_CHOICES,
            UserDecision.STOP,
            on_diagnostic=self._export_diagnostic,
        )

    def _on_warning_occurred(self, component_id: str, warnings: list[str]) -> None:
        self._ask_worker_decision(
            tr("page.installation.warning_title"),
            tr("page.installation.warning_message", component=component_id),
            warnings,
            WARNING_CHOICES,
            UserDecision.SKIP,
        )

    def _ask_worker_decision(
        self,
        title: str,
        message: str,
        details: list[str],
        choices: tuple[tuple[str, UserDecision], ...],
        default: UserDecision,
        on_diagnostic: Callable[[], None] | None = None,
    ) -> None:
        """Ask how the worker goes on after a problem, unless the page is closing."""
        if self._closing or self._session.is_cancelling:
            return
        dialog = DecisionDialog(
            title, message, details, choices, default, on_diagnostic=on_diagnostic, parent=self
        )
        dialog.exec()

        self._session.set_user_decision(dialog.decision)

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
            self._append_output(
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
        self._append_output(
            f"\n{tr('page.installation.stopped_message', index=last_index)}\n",
            color=COLOR_WARNING,
        )

    def _on_installation_paused(self, last_index: int, description: str):
        """Show the pause; the session already switched to the paused state."""
        logger.info("Installation paused at batch %d", last_index)

        if description:
            self._append_output(
                f"\n{tr('page.installation.paused_with_description', description=description)}\n",
                color=COLOR_WARNING,
            )
        else:
            self._append_output(f"\n{tr('page.installation.paused')}\n", color=COLOR_WARNING)

    def _on_installation_retryed(self) -> None:
        """Handle retry."""
        self._btn_send_input.setEnabled(True)
        self._input_text.setEnabled(True)
        self._refresh_progress()

    def _on_command_created(self, command: str) -> None:
        self._append_output(
            f"\n{command}\n\n",
            color=COLOR_INFO,
        )

    def _show_blocked(self, components: list[str]) -> None:
        for reference in components:
            self._append_output(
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
        if self._session.is_installing or self._is_uninstalling:
            return False
        allowed = {
            RowAction.UNINSTALL: self._executor.can_uninstall,
            RowAction.IGNORE: self._executor.can_ignore,
            RowAction.REQUEUE: self._executor.can_requeue,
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
        if not self._acquire_run_lock():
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
            self._report_problem(str(error))
            return
        finally:
            self._executor.release()

        self._needs_verification = True
        self._append_output(message, COLOR_INFO)
        self._refresh_controls()
        self._refresh_table()
        self._refresh_progress()

    def _uninstall_component(self, sequence: int, position: int) -> None:
        """Confirm, then remove a component and everything installed after it."""
        try:
            plan = self._executor.plan_uninstall(sequence, position)
        except InstallationError as error:
            self._report_problem(str(error))
            return
        if not self._confirm_uninstall(plan):
            return

        if not self._acquire_run_lock():
            return
        try:
            worker = self._executor.create_uninstall_worker(plan)
        except (InstallationError, OSError) as error:
            self._executor.release()
            self._report_problem(str(error))
            return

        logger.info(
            "Uninstalling %s in %d WeiDU processes", plan.target_reference, len(plan.steps)
        )
        self._append_rule("=", COLOR_INFO, blank_after=False)
        self._append_output(
            tr("page.installation.uninstall.started", component=plan.target_reference),
            COLOR_INFO,
        )
        self._append_rule("=", COLOR_INFO, blank_after=False)

        self._uninstall_worker = worker
        worker.step_started.connect(self._on_uninstall_step_started)
        worker.step_finished.connect(self._on_uninstall_step_finished)
        worker.output_received.connect(self._on_output_received)
        worker.command_created.connect(self._on_command_created)
        worker.failed.connect(self._report_problem)
        worker.finished.connect(self._on_uninstall_finished)
        self._refresh_controls()
        self.start_task(worker)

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
        self._append_output(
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
            self._append_output(
                tr("page.installation.uninstall.finished"), COLOR_STATUS_COMPLETE
            )
        self._refresh_controls()
        self._refresh_table()
        self._refresh_progress()

    def _show_component_log(self, sequence: int, position: int) -> None:
        """Scroll the log to the output of a component installed during this display."""
        anchor = self._log_anchors.get((sequence, position))
        if anchor is None:
            return
        cursor = self._output_text.textCursor()
        cursor.setPosition(min(anchor, self._output_text.document().characterCount() - 1))
        self._output_text.setTextCursor(cursor)
        self._output_text.ensureCursorVisible()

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
        self._cb_batch_install.setEnabled(not running and not self.is_resume())
        self._btn_diagnostic.setEnabled(self._executor.has_current_run)
        self.notify_navigation_changed()

    def _refresh_run_action(self) -> None:
        """Label, icon and state of the main button."""
        action = self._run_action()
        label, tooltip, icon = RUN_ACTION_BUTTONS[action]
        self._btn_run_action.setText(tr(label))
        self._btn_run_action.setToolTip(tr(tooltip))
        self._btn_run_action.setIcon(button_icon(icon))
        self._btn_run_action.setEnabled(
            action != RunAction.PAUSE_PENDING and not self._is_uninstalling
        )

    def _refresh_progress(self) -> None:
        """Operations done over the whole run, every sequence included."""
        journal = self._journal if self.is_resume() else None
        operations = (
            [op for seq in journal.sequences for op in seq.operations if not op.is_pause]
            if journal
            else []
        )
        self._progress_bar.setMaximum(max(len(operations), 1))
        self._progress_bar.setValue(sum(not op.needs_work for op in operations))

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

    def _append_output(self, text: str, color: str | None = None, newline: bool = True):
        """Append text to output, following it only when the view already shows the end.

        A separate cursor writes at the end, so the user's selection and reading
        position stay untouched while they scroll back through the log.
        """
        scrollbar = self._output_text.verticalScrollBar()
        at_bottom = scrollbar.value() >= scrollbar.maximum()

        cursor = QTextCursor(self._output_text.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)

        fmt = QTextCharFormat()
        if color:
            fmt.setForeground(QColor(color))

        cursor.insertText(text, fmt)

        if newline and not text.endswith("\n"):
            cursor.insertText("\n", fmt)

        if at_bottom:
            scrollbar.setValue(scrollbar.maximum())

    def _display_installation_summary(self):
        """Display the frozen plan when a run is active."""
        shown = self._executor.displayed_plan()
        if not shown.game or not shown.orders:
            self._append_output(tr("page.installation.summary.no_data"), COLOR_WARNING)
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
        self._append_output(
            tr(f"page.installation.summary.{ready_key}") + "\n\n", COLOR_STATUS_COMPLETE
        )

    def _append_banner(self, char: str, lines: list[str], color: str | None = None) -> None:
        """Append lines framed by two rules, after a blank line; '#' also starts each line."""
        rule = char * INSTALL_OUTPUT_RULE_WIDTH
        prefix = "# " if char == "#" else ""
        body = "\n".join(prefix + line for line in lines)
        self._append_output(f"\n{rule}\n{body}\n{rule}\n", color)

    def _append_rule(self, char: str, color: str, *, blank_after: bool = True) -> None:
        """Append a horizontal rule separating sections of the summary."""
        trailing = "\n\n" if blank_after else "\n"
        self._append_output(char * INSTALL_OUTPUT_RULE_WIDTH + trailing, color)

    def _append_summary_header(self, is_resume: bool) -> None:
        """Append the title framing the summary, depending on a resumed or new run."""
        self._append_rule("=", COLOR_INFO, blank_after=False)

        if self._executor.is_played:
            self._append_output(
                tr("page.installation.summary.played_title") + "\n", COLOR_STATUS_COMPLETE
            )
        elif is_resume:
            self._append_output(
                tr("page.installation.summary.resume_title") + "\n", COLOR_WARNING
            )
        else:
            self._append_output(tr("page.installation.summary.new_title") + "\n", COLOR_INFO)

        self._append_rule("=", COLOR_INFO)

    def _append_sequences(self, shown: DisplayedPlan) -> None:
        """Append the totals, then the folder and component count of each sequence."""
        self._append_output(
            tr("page.installation.summary.total_sequences", count=shown.game.sequence_count)
            + "\n",
            COLOR_INFO,
        )
        self._append_output(
            tr("page.installation.summary.total_components", count=shown.component_count)
            + "\n\n",
            COLOR_INFO,
        )

        for index, sequence in enumerate(shown.game.sequences):
            component_count = len(shown.orders.get(index, []))

            self._append_output(
                f"  {tr('page.installation.summary.sequence', number=index + 1)}: "
                f"{sequence.name} ({sequence.game.upper()})\n"
            )
            self._append_output(
                f"    {tr('page.installation.summary.folder')}: {shown.folders.get(sequence.game)}\n"
            )
            self._append_output(
                f"    {tr('page.installation.summary.components', count=component_count)}\n\n"
            )

    def _append_resume_progress(self, total_components: int) -> None:
        """Append how many components the interrupted run already installed."""
        self._append_rule("-", COLOR_WARNING, blank_after=False)
        self._append_output(tr("page.installation.summary.resume_info") + "\n", COLOR_WARNING)
        self._append_rule("-", COLOR_WARNING)

        installed = sum(
            op.installed for seq in self._journal.sequences for op in seq.operations
        )
        self._append_output(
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
            and not self.is_resume()
        )

    def on_page_shown(self):
        """Called when page shown."""
        super().on_page_shown()

        self._output_text.clear()
        self._log_anchors.clear()

        self._ensure_readable_journal()
        self._display_installation_summary()
        self._refresh_controls()
        self._refresh_table()
        self._refresh_progress()

    def on_page_hidden(self):
        """Called when page hidden."""
        super().on_page_hidden()

        for worker in self._running_workers():
            self._request_worker_stop(worker)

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
        self._lbl_log.setText(tr("page.installation.lbl_log"))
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

        page_id = self.get_page_id()
        self._executor.load()
        plan = self._journal.plan if self.is_resume() else None

        self._cb_batch_install.setChecked(
            plan.batch
            if plan
            else self.state_manager.get_page_option(
                page_id, "batch_install", self._session.batch_install
            )
        )
        self._cb_pause_on_error.setChecked(
            self.state_manager.get_page_option(
                page_id, "pause_on_error", self._session.pause_on_error
            )
        )
        self._cb_pause_on_warning.setChecked(
            self.state_manager.get_page_option(
                page_id, "pause_on_warning", self._session.pause_on_warning
            )
        )
        self._cb_batch_install.setEnabled(plan is None)

    def save_state(self) -> None:
        """Save page data to state manager."""
        super().save_state()

        page_id = self.get_page_id()

        session = self._session
        self.state_manager.set_page_option(page_id, "batch_install", session.batch_install)
        self.state_manager.set_page_option(page_id, "pause_on_error", session.pause_on_error)
        self.state_manager.set_page_option(
            page_id, "pause_on_warning", session.pause_on_warning
        )
        if not self.state_manager.save_state():
            QMessageBox.critical(
                self, tr("error.critical_title"), tr("error.state_save_failed")
            )
