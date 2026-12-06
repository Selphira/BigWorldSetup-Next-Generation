"""Installation run driven sequence after sequence, without any widget.

The executor decides what each sequence installs; the session starts one
worker per sequence, chains them and tracks the pause, stop and cancellation
requests. Pages and the quick installation share it, each presenting the run
its own way.
"""

import logging

from PySide6.QtCore import QObject, Signal

from core.InstallationExecutor import InstallationError, InstallationExecutor, StartReport
from core.InstallationJournal import InstallationJournal
from core.InstallationWorker import InstallationWorker, UserDecision
from core.StateManager import StateManager
from core.ThreadStarter import ThreadStarter, start_detached
from core.TranslationManager import tr

logger = logging.getLogger(__name__)


class InstallationSession(QObject):
    """Runs the sequences of the open run one after another.

    Signals:
        state_changed: The running, paused or pending pause state changed
        problem: Message explaining why the run cannot start or go on
        sequence_started: (sequence number, sequence count, game folder)
        sequence_completed: Sequence number, its worker having exited normally
        run_played: ReconciliationReport of the games checked once every sequence ran
        run_stopped: Last batch reached by a run stopped before its end
        cancellation_ready: The worker exited after a cancellation; the run can be closed
        batch_started, component_started, component_finished, output_received,
        error_occurred, warning_occurred, dependents_blocked, installation_paused,
        installation_retryed, command_created: relayed from the running worker
    """

    state_changed = Signal()
    problem = Signal(str)
    sequence_started = Signal(int, int, str)
    sequence_completed = Signal(int)
    run_played = Signal(object)
    run_stopped = Signal(int)
    cancellation_ready = Signal()

    batch_started = Signal(int, int, str)
    component_started = Signal(int, str, str, str)
    component_finished = Signal(str, object)
    output_received = Signal(str, str)
    error_occurred = Signal(str, list)
    warning_occurred = Signal(str, list)
    dependents_blocked = Signal(list)
    installation_paused = Signal(int, str)
    installation_retryed = Signal(int)
    command_created = Signal(str)

    def __init__(
        self,
        state_manager: StateManager,
        executor: InstallationExecutor | None = None,
        start_thread: ThreadStarter = start_detached,
    ) -> None:
        """
        Args:
            state_manager: Application state, for the rules of the blocked components
            executor: Owner of the run plan and journal
            start_thread: Starts a worker; its owner keeps it until it has exited
        """
        super().__init__()
        self._state = state_manager
        self.executor = executor or InstallationExecutor(state_manager)
        self._start_thread = start_thread

        self.worker: InstallationWorker | None = None
        self.current_sequence = 0

        self.batch_install = True
        self.pause_on_error = True
        self.pause_on_warning = True

        self.is_installing = False
        self.is_paused = False
        # Pause requested; the worker honours it once the current batch ends
        self.pause_pending = False
        self.is_cancelling = False
        self._closing = False

        # Connected first: the state is paused before the pause is shown
        self.installation_paused.connect(self._on_paused)

    @property
    def journal(self) -> InstallationJournal | None:
        return self.executor.journal

    # ========================================
    # Start
    # ========================================

    def acquire_run_lock(self) -> bool:
        """Take the run lock; on failure, report why and leave it released."""
        try:
            if self.executor.acquire():
                return True
            problem = tr("page.installation.active_run")
        except OSError as error:
            problem = str(error)
        self.executor.release()
        self.problem.emit(problem)
        return False

    def open(self) -> StartReport | None:
        """Lock and start or resume the run; None once the problem is reported.

        The journal must have been loaded and found readable. The caller settles
        the undetermined operations of the report, then calls `run`, or releases
        the executor to give up.
        """
        if self.is_installing or not self.acquire_run_lock():
            return None

        try:
            return self.executor.start(self.batch_install)
        except InstallationError as error:
            self.executor.release()
            self.problem.emit(str(error))
            return None

    def run(self) -> None:
        """Install every sequence still having work, from the first one."""
        self.is_installing = True
        self.is_paused = False
        self.pause_pending = False
        self.state_changed.emit()
        self._start_next_sequence(0)

    def _start_next_sequence(self, start: int) -> None:
        """Start the first sequence from `start` that still has work."""
        if self._closing or self.is_cancelling:
            return

        try:
            prepared = self.executor.next_sequence(start)
            if prepared is None:
                self._conclude_played()
                return
            engine = self.executor.create_engine(prepared)
        except InstallationError as error:
            self.problem.emit(str(error))
            self._conclude_stopped(0)
            return

        self.current_sequence = prepared.number
        total = len(self.journal.sequences)
        logger.info(
            "Starting sequence %d/%d in folder: %s", prepared.number + 1, total, prepared.folder
        )
        self.sequence_started.emit(prepared.number, total, str(prepared.folder))

        self.worker = InstallationWorker(
            engine=engine,
            batches=prepared.batches,
            journal=self.journal,
            rules=self._state.get_rule_manager(),
            sequence=prepared.number,
            pause_on_error=self.pause_on_error,
            pause_on_warning=self.pause_on_warning,
        )
        self._connect_worker(self.worker)
        if self.pause_pending:
            # A pause requested at the end of the previous sequence applies to this one.
            self.worker.pause()
        self._start_thread(self.worker)

    def _connect_worker(self, worker: InstallationWorker) -> None:
        worker.finished.connect(self._on_worker_finished)
        worker.diagnostic.connect(self.problem)
        for name in (
            "batch_started",
            "component_started",
            "component_finished",
            "output_received",
            "error_occurred",
            "warning_occurred",
            "dependents_blocked",
            "installation_paused",
            "installation_retryed",
            "command_created",
        ):
            getattr(worker, name).connect(getattr(self, name))

    # ========================================
    # Requests during the run
    # ========================================

    def pause(self) -> None:
        """Ask the worker to pause once the current batch is over; WeiDU is not interrupted."""
        if not self.is_installing or self.is_paused or not self.worker:
            return

        self.worker.pause()
        self.pause_pending = True
        self.state_changed.emit()
        logger.info("Installation pause requested")

    def resume(self) -> None:
        """Resume a run paused by the user, a decision or a pause entry."""
        if not self.is_paused or not self.worker:
            return

        self.is_paused = False
        self.worker.resume()
        self.state_changed.emit()
        logger.info("Installation resumed")

    def stop(self) -> None:
        """Interrupt WeiDU at once; the run stays resumable."""
        if not self.is_installing or not self.worker:
            return

        self._interrupt_worker()
        logger.info("Installation stop requested, WeiDU terminated")

    def cancel(self) -> bool:
        """Abandon the run; True when it can be closed now, else `cancellation_ready` follows."""
        self.is_cancelling = True
        if self.worker and self.worker.isRunning():
            self._interrupt_worker()
            return False

        self.is_cancelling = False
        self._set_idle()
        return True

    def set_user_decision(self, decision: UserDecision | None) -> None:
        """Answer the error or warning the worker waits on."""
        if self.worker:
            self.worker.set_user_decision(decision)

    def set_pause_settings(self, pause_on_error: bool, pause_on_warning: bool) -> None:
        """Apply the pause preferences, to the running worker too."""
        self.pause_on_error = pause_on_error
        self.pause_on_warning = pause_on_warning
        if self.worker and self.worker.isRunning():
            self.worker.update_pause_settings(pause_on_error, pause_on_warning)

    def send_input(self, text: str) -> None:
        """Send a line to the running WeiDU process."""
        if self.worker:
            self.worker.send_input(text)

    def shutdown(self) -> None:
        """The application closes: no further sequence starts."""
        self._closing = True

    def cancel_shutdown(self) -> None:
        self._closing = False

    def _interrupt_worker(self) -> None:
        """Stop the worker and terminate WeiDU now: the user already confirmed."""
        self.worker.stop()
        self.worker.force_stop()

    # ========================================
    # End of a worker
    # ========================================

    def _on_paused(self, _batch: int, _description: str) -> None:
        self.is_paused = True
        self.pause_pending = False
        self.state_changed.emit()

    def _on_worker_finished(self) -> None:
        worker = self.sender()
        if self.worker is not worker:
            return
        self.worker = None

        if self.is_cancelling:
            self.is_cancelling = False
            self._set_idle()
            self.cancellation_ready.emit()
        elif self._closing or worker.is_stopped:
            self._conclude_stopped(worker.last_batch)
        else:
            logger.info("Sequence %d complete", self.current_sequence)
            self.sequence_completed.emit(self.current_sequence)
            self._start_next_sequence(self.current_sequence + 1)

    def _conclude_played(self) -> None:
        """Check the games once every sequence ran; the run stays open until it is finished."""
        try:
            report = self.executor.verify_played()
        except InstallationError as error:
            self.problem.emit(str(error))
            self._conclude_stopped(0)
            return

        self.executor.release()
        self._set_idle()
        logger.info("All sequences installation complete")
        self.run_played.emit(report)

    def _conclude_stopped(self, last_batch: int) -> None:
        self.executor.release()
        self._set_idle()
        logger.info("Installation stopped at %d", last_batch)
        self.run_stopped.emit(last_batch)

    def _set_idle(self) -> None:
        """No worker runs any more: forget the pause states."""
        self.is_installing = False
        self.is_paused = False
        self.pause_pending = False
        self.state_changed.emit()
