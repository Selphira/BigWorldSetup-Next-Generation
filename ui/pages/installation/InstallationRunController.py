"""What both installation pages do the same way around the shared installation session.

The custom installation page and the quick installation page present the run
differently, but ask the same questions, report the same problems, close the
run the same way and launch the same game.
"""

from __future__ import annotations

from collections.abc import Callable
from enum import Enum, auto
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.InstallationDiagnostic import describe_evidence, describe_log_presence
from core.InstallationExecutor import InstallationError
from core.InstallationJournal import OperationDecision
from core.InstallationWorker import UserDecision
from core.TranslationManager import tr
from ui.ButtonIcons import button_icon
from ui.Stylesheet import (
    BUTTON_ICON_LAUNCH_GAME,
    BUTTON_ICON_PAUSE,
    BUTTON_ICON_PAUSE_PENDING,
    BUTTON_ICON_START,
    COLOR_ERROR,
    SPACING_LARGE,
)
from ui.widgets.DiagnosticExport import export_diagnostic
from ui.widgets.GameLauncher import launch_game
from ui.widgets.InstallationLogPanel import InstallationLogPanel

if TYPE_CHECKING:
    from ui.pages.BasePage import BasePage

logger = logging.getLogger(__name__)

# Wait after a stop request before offering to force the stop of the process
PROCESS_STOP_GRACE_MS = 3000

# Installation decision dialogs listing WeiDU messages
DECISION_DIALOG_MIN_WIDTH = 700
DECISION_DETAILS_MIN_HEIGHT = 250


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


# ============================================================================
# Main button
# ============================================================================


class RunAction(Enum):
    """Action of the main button, which depends on the state of the run."""

    START = auto()
    RESUME = auto()
    PAUSE = auto()
    PAUSE_PENDING = auto()
    LAUNCH_GAME = auto()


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
    RunAction.LAUNCH_GAME: (
        "page.installation.btn_launch_game",
        "page.installation.btn_launch_game_tooltip",
        BUTTON_ICON_LAUNCH_GAME,
    ),
}


class ProcessWorker(Protocol):
    """Worker running WeiDU, which can be asked to stop, then forced to."""

    def stop(self) -> None: ...

    def force_stop(self) -> None: ...

    def has_live_process(self) -> bool: ...


# ============================================================================
# Controller
# ============================================================================


class InstallationRunController(QObject):
    """Questions, problems, closing and game launch of the run a page presents.

    It belongs to its page: its dialogs open over the page and they are not
    shown while the page is closing. Problems are written in the page's log.
    """

    def __init__(
        self,
        page: BasePage,
        log: InstallationLogPanel,
        notify: Callable[[str], None] | None = None,
    ) -> None:
        """
        Args:
            page: Page presenting the run
            log: Log of the page, where the problems are written
            notify: Tells the user away from the window that the run waits on them
        """
        super().__init__(page)
        self._page = page
        self._log = log
        self._notify = notify or (lambda _message: None)
        self.session = page.services.installation
        self.executor = self.session.executor

    # ========================================
    # Main button
    # ========================================

    def run_action(self, played: bool, idle: RunAction) -> RunAction:
        """Pause or resume while installing; launch the game once played; `idle` otherwise."""
        session = self.session
        if session.is_installing:
            if session.is_paused:
                return RunAction.RESUME
            return RunAction.PAUSE_PENDING if session.pause_pending else RunAction.PAUSE
        return RunAction.LAUNCH_GAME if played else idle

    def show_run_action(self, button: QPushButton, action: RunAction, available: bool) -> None:
        """Label, tooltip, icon and state of a main button offering an action.

        A pending pause waits for the batch; the game needs its executable.
        """
        label, tooltip, icon = RUN_ACTION_BUTTONS[action]
        button.setText(tr(label))
        button.setToolTip(tr(tooltip))
        button.setIcon(button_icon(icon))
        if action == RunAction.LAUNCH_GAME:
            available = self.game_executable() is not None
        elif action == RunAction.PAUSE_PENDING:
            available = False
        button.setEnabled(available)

    def perform(self, action: RunAction, start: Callable[[], None]) -> None:
        """Launch the game, pause or resume the installation, or `start` the run."""
        if action == RunAction.LAUNCH_GAME:
            self.launch_game()
        elif self.session.is_installing:
            if action == RunAction.PAUSE:
                self.session.pause()
            elif action == RunAction.RESUME:
                self.session.resume()
        else:
            start()

    def game_executable(self) -> Path | None:
        state = self._page.state_manager
        return self._page.services.games.executable_of(
            state.get_selected_game(), state.get_game_folders()
        )

    def launch_game(self) -> None:
        executable = self.game_executable()
        if executable is not None:
            launch_game(self._page, executable)

    # ========================================
    # Questions
    # ========================================

    def on_error_occurred(self, component_id: str, errors: list[str]) -> None:
        self._ask_worker_decision(
            tr("page.installation.error_title"),
            tr("page.installation.error_message", component=component_id),
            errors,
            ERROR_CHOICES,
            UserDecision.STOP,
            on_diagnostic=self.export_diagnostic,
        )

    def on_warning_occurred(self, component_id: str, warnings: list[str]) -> None:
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
        if self._page._closing or self.session.is_cancelling:
            return
        self._notify(message)
        dialog = DecisionDialog(
            title,
            message,
            details,
            choices,
            default,
            on_diagnostic=on_diagnostic,
            parent=self._page,
        )
        dialog.exec()
        self.session.set_user_decision(dialog.decision)

    def resolve_undetermined(self, positions: list[tuple[int, int]]) -> bool:
        """Ask the user what each unproven operation became; False when they cancel."""
        if positions:
            self._notify(tr("page.installation.decision_title"))
        journal = self.executor.journal
        for sequence, position in positions:
            operation = journal.sequences[sequence].operations[position]
            dialog = DecisionDialog(
                tr("page.installation.decision_title"),
                tr("page.installation.decision_message", component=operation.reference),
                self._describe_operation(sequence, position),
                OPERATION_CHOICES,
                default=None,
                cancellable=True,
                on_diagnostic=self.export_diagnostic,
                parent=self._page,
            )
            dialog.exec()
            if dialog.decision is None:
                return False
            try:
                self.executor.decide(sequence, position, dialog.decision)
            except OSError as error:
                self.report_problem(str(error))
                return False
        return True

    def _describe_operation(self, sequence: int, position: int) -> list[str]:
        operation = self.executor.journal.sequences[sequence].operations[position]
        lines = [
            f"{tr('page.installation.summary.sequence', number=sequence + 1)} — "
            f"{tr(f'page.installation.status.{operation.status.value}')}"
        ]
        if operation.evidence:
            lines.append(describe_evidence(operation.evidence))
        lines.append(
            tr(
                "page.installation.log_now",
                log=describe_log_presence(self.executor.is_logged(sequence, position)),
            )
        )
        return lines + operation.messages

    def confirm_stop(self) -> bool:
        return self._page._confirm(
            tr("page.installation.stop_title"), tr("page.installation.stop_message")
        )

    # ========================================
    # Problems
    # ========================================

    def report_problem(self, detail: str) -> None:
        """Write why the run cannot go on, and tell the user unless the page is closing.

        While closing, a WeiDU process still alive is reported all the same.
        """
        message = tr("page.installation.recovery", detail=detail)
        self._log.append(message, COLOR_ERROR)
        worker = self.session.worker
        if self._page._closing and not (worker and worker.has_live_process()):
            return
        self._show_error(tr("page.installation.recovery_title"), message)

    def report_closure_failure(self, message: str) -> None:
        self._log.append(message, COLOR_ERROR)
        self._show_error(tr("page.installation.close_failed_title"), message)

    def _show_error(self, title: str, message: str) -> None:
        """Show an error with an export button while a current run exists to export."""
        msg_box = QMessageBox(self._page)
        msg_box.setIcon(QMessageBox.Icon.Critical)
        msg_box.setWindowTitle(title)
        msg_box.setText(message)
        msg_box.addButton(QMessageBox.StandardButton.Ok)
        export_button = None
        if self.executor.has_current_run:
            export_button = msg_box.addButton(
                tr("page.installation.btn_diagnostic"), QMessageBox.ButtonRole.ActionRole
            )
        msg_box.exec()
        if export_button is not None and msg_box.clickedButton() is export_button:
            self.export_diagnostic()

    def export_diagnostic(self) -> None:
        export_diagnostic(self._page, self.executor)

    # ========================================
    # Closing the run
    # ========================================

    def finish_run(self) -> bool:
        """Close the played run; False when it stays open.

        Only a run leaving components out asks first: they can no longer be retried in it.
        """
        left_out = self.executor.journal.left_out_count()
        if left_out is not None and not self._page._confirm(
            tr("page.installation.finish_title"),
            tr("page.installation.finish_incomplete_message", count=left_out),
            refuse_by_default=True,
        ):
            return False
        return self.close_run(self.executor.finish)

    def close_run(self, close: Callable[[], Path | None]) -> bool:
        """Finish or cancel the run under its lock; False when it stays current."""
        if not self.session.acquire_run_lock():
            return False
        try:
            close()
        except InstallationError as error:
            self.report_closure_failure(str(error))
            return False
        except OSError as error:
            self.report_problem(str(error))
            return False
        finally:
            self.executor.release()
        return True

    # ========================================
    # Stopping WeiDU
    # ========================================

    def stop_workers(
        self, running: Callable[[], list[ProcessWorker]], offer_force: bool = True
    ) -> None:
        """Ask WeiDU to finish; a forced stop is offered if it does not exit in time.

        `running` gives the workers still running: a worker that exited meanwhile
        is not asked about. Both pages stop the shared worker; only the page on
        screen offers the forced stop, so that the user is asked once.
        """
        for worker in running():
            worker.stop()
            if not offer_force:
                continue
            QTimer.singleShot(
                PROCESS_STOP_GRACE_MS,
                self,
                lambda worker=worker: self._offer_force_stop(worker, running),
            )

    def _offer_force_stop(
        self, worker: ProcessWorker, running: Callable[[], list[ProcessWorker]]
    ) -> None:
        if worker not in running() or not worker.has_live_process():
            return
        if self._page._confirm(
            tr("page.installation.stop_title"),
            tr("page.installation.force_stop"),
            refuse_by_default=True,
        ):
            worker.force_stop()
