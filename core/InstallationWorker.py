"""Execution of the batches of one sequence."""

from collections.abc import Callable
from dataclasses import replace
from enum import Enum
import logging
import subprocess
import threading

from PySide6.QtCore import QThread, Signal

from core.BatchTimer import BatchTimer
from core.InstallationJournal import (
    InstallationJournal,
    JournalDecision,
    Operation,
    OperationDecision,
)
from core.models.PauseEntry import PauseEntry
from core.ProcessRunner import ProcessControlMixin, ProcessRunner
from core.RuleManager import RuleManager
from core.TranslationManager import tr
from core.weidu_types import (
    ComponentInfo,
    ComponentStatus,
    InstallResult,
    ProcessCallbacks,
)
from core.WeiDUInstallerEngine import WeiDUInstallerEngine

logger = logging.getLogger(__name__)


# ============================================================================
# Constants and Enums
# ============================================================================


class UserDecision(Enum):
    """User decision after installation error/warning."""

    RETRY = "retry"
    SKIP = "skip"
    PAUSE = "pause"
    STOP = "stop"


# ============================================================================
# Installation Worker Thread
# ============================================================================


class InstallationEvents:
    """Progress of a sequence, declared once for the worker and the session relaying it.

    Signals:
        batch_started: (batch number, batch count, mod id)
        component_started: (position, component id, mod name, component name) when WeiDU
            reaches it
        component_finished: (component id, InstallResult) once recorded, duration included
        output_received: (text, stream type) of the WeiDU process
        error_occurred: (component id, messages); waits for set_user_decision
        warning_occurred: (component id, messages); waits for set_user_decision
        dependents_blocked: references newly blocked by a failure
        installation_paused: (batch number, pause description)
        installation_retryed: number of operations about to be retried
        command_created: WeiDU command line
    """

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

    def relay_events_to(self, target: "InstallationEvents") -> None:
        """Re-emit every progress signal of this object from the same signal of `target`."""
        for name, value in vars(InstallationEvents).items():
            if isinstance(value, Signal):
                getattr(self, name).connect(getattr(target, name))


class InstallationWorker(InstallationEvents, ProcessControlMixin, QThread):
    """
    Worker thread executing the remaining batches of one sequence.

    Each batch is checkpointed in the journal before WeiDU starts and its
    result is recorded before Qt is notified or the next batch starts.

    Signals:
        the progress signals of InstallationEvents
        diagnostic: message explaining why the run was suspended
    """

    diagnostic = Signal(str)

    def __init__(
        self,
        engine: WeiDUInstallerEngine,
        batches: list[list[ComponentInfo]],
        journal: InstallationJournal,
        rules: RuleManager,
        sequence: int = 0,
        pause_on_error: bool = True,
        pause_on_warning: bool = True,
    ):
        super().__init__()
        self.engine = engine
        self.batches = batches
        self.journal = journal
        self.rules = rules
        self.sequence = sequence
        self.pause_on_error = pause_on_error
        self.pause_on_warning = pause_on_warning

        self.blocked_positions: set[int] = set()
        self.last_batch = 0
        self.is_paused = False
        self.decision_ready = False
        self.user_decision: UserDecision | None = None
        # Set by the interface whenever it changes a flag the worker may wait on
        self._wake = threading.Event()

    @property
    def _operations(self) -> list[Operation]:
        return self.journal.sequences[self.sequence].operations

    # ========================================
    # Execution
    # ========================================

    def run(self) -> None:
        """Execute the batches; any unexpected failure suspends the run."""
        try:
            self._update_blocked()
            for number, batch in enumerate(self.batches, start=1):
                self._wait_while_paused(number)
                if self.is_stopped:
                    break

                self.last_batch = number
                if PauseEntry.is_pause(batch[0].comp_id):
                    self._pause_at_entry(number, batch[0])
                else:
                    self.batch_started.emit(number, len(self.batches), batch[0].mod.id)
                    self._process_batch(number, batch)
                if self.is_stopped:
                    break
        except Exception as error:
            self.is_stopped = True
            logger.exception("Installation suspended at batch %d", self.last_batch)
            self.diagnostic.emit(str(error))

    def _process_batch(self, number: int, batch: list[ComponentInfo]) -> None:
        """Install a batch until its failures are retried away or accepted."""
        while not self.is_stopped:
            results = self._collect_results(batch)
            self._record(batch, results)
            if self.is_stopped:
                return

            undetermined = [
                ref for ref, result in results.items() if result.status.is_undetermined
            ]
            if undetermined:
                self.is_stopped = True
                self.diagnostic.emit(
                    tr("page.installation.undetermined", components=", ".join(undetermined))
                )
                return

            decision = self._batch_decision(results)
            if decision == UserDecision.STOP:
                self.is_stopped = True
                return
            if decision == UserDecision.PAUSE:
                # Once resumed, the same failures are presented again.
                self.is_paused = True
                self._wait_while_paused(number)
                continue
            if decision == UserDecision.RETRY:
                self._retry(batch, results)
                continue

            self._accept_failures(batch)
            return

    def _collect_results(self, batch: list[ComponentInfo]) -> dict[str, InstallResult]:
        """Install the pending operations; blocked and failed ones are reported as is."""
        results = {}
        pending = []
        for comp in batch:
            operation = self._operations[comp.sequence_idx]
            if not operation.needs_work:
                continue
            if comp.sequence_idx in self.blocked_positions:
                results[comp.comp_id] = InstallResult.without_process(ComponentStatus.BLOCKED)
            elif operation.status == ComponentStatus.ERROR:
                results[comp.comp_id] = InstallResult.without_process(
                    ComponentStatus.ERROR, -1, operation.messages
                )
            else:
                pending.append(comp)
        if pending:
            results.update(self._install_batch(pending))
        return results

    def _record(self, batch: list[ComponentInfo], results: dict[str, InstallResult]) -> None:
        """Checkpoint the results, then notify the interface."""
        self.journal.record(
            self.sequence,
            {
                comp.sequence_idx: results[comp.comp_id]
                for comp in batch
                if comp.comp_id in results
            },
        )
        for reference, result in results.items():
            self.component_finished.emit(reference, result)

    def _pause_at_entry(self, number: int, entry: ComponentInfo) -> None:
        _, description = PauseEntry.parse(entry.comp_id)
        self.is_paused = True
        self._wait_while_paused(number, description)
        if not self.is_stopped:
            result = InstallResult.without_process(ComponentStatus.SKIPPED)
            self.journal.record(self.sequence, {entry.sequence_idx: result})

    def _wait_while_paused(self, number: int, description: str = "") -> None:
        if not self.is_paused:
            return
        self.installation_paused.emit(number, description)
        self._wait_until(lambda: not self.is_paused)

    def _wait_until(self, condition: Callable[[], bool]) -> None:
        """Sleep until the interface makes the condition true or stops the worker."""
        while True:
            # Cleared before checking: a change made after the check sets it again.
            self._wake.clear()
            if condition() or self.is_stopped:
                return
            self._wake.wait()

    # ========================================
    # Decisions
    # ========================================

    def _batch_decision(self, results: dict[str, InstallResult]) -> UserDecision:
        """Ask the user when needed; failures always show the components they block."""
        issue = self._find_issue(results)
        if not issue:
            return UserDecision.SKIP

        reference, result, status = issue
        if status == ComponentStatus.WARNING:
            if not self.pause_on_warning:
                return UserDecision.SKIP
            warned = {
                ref: r.warnings
                for ref, r in results.items()
                if r.status == ComponentStatus.WARNING
            }
            return self._ask(
                self.warning_occurred, ", ".join(warned), self._by_component(warned)
            )

        partial = any(r.status.is_installed for r in results.values())
        affected = self._preview_blocked()
        if not (self.pause_on_error or partial or affected):
            return UserDecision.SKIP
        messages = list(result.errors)
        if affected:
            messages.append(
                tr("page.installation.blocked_preview", components="\n".join(affected))
            )
        return self._ask(self.error_occurred, reference, messages)

    @staticmethod
    def _by_component(messages: dict[str, list[str]]) -> list[str]:
        """Messages of one component as is, of several under the reference of each."""
        if len(messages) == 1:
            return next(iter(messages.values()))
        lines = []
        for reference, component_messages in messages.items():
            lines += [f"[{reference}]", *(f"  {line}" for line in component_messages), ""]
        return lines[:-1]

    def _ask(self, signal: Signal, reference: str, messages: list[str]) -> UserDecision:
        self.decision_ready = False
        self.user_decision = None
        signal.emit(reference, messages)
        self._wait_until(lambda: self.decision_ready)
        return self.user_decision or UserDecision.STOP

    def _retry(self, batch: list[ComponentInfo], results: dict[str, InstallResult]) -> None:
        """Retry the failed operations, or the warned ones when only warnings were raised."""

        def positions(status: ComponentStatus) -> list[int]:
            return [
                comp.sequence_idx
                for comp in batch
                if comp.comp_id in results and results[comp.comp_id].status == status
            ]

        retried = positions(ComponentStatus.ERROR) or positions(ComponentStatus.WARNING)
        self.journal.decide_many(
            JournalDecision(self.sequence, position, OperationDecision.RETRY)
            for position in retried
        )
        self.installation_retryed.emit(len(retried))

    def _accept_failures(self, batch: list[ComponentInfo]) -> None:
        """Continue without the failed operations and block what depended on them."""
        failed = [
            comp.sequence_idx
            for comp in batch
            if self._operations[comp.sequence_idx].status == ComponentStatus.ERROR
        ]
        self.journal.decide_many(
            JournalDecision(self.sequence, position, OperationDecision.ACCEPT_FAILURE)
            for position in failed
        )
        if failed or any(
            self._operations[comp.sequence_idx].status == ComponentStatus.SKIPPED
            for comp in batch
        ):
            self._update_blocked()

    def _preview_blocked(self) -> list[str]:
        """Remaining operations that a definitive failure would block."""
        return [
            f"{seq + 1} / {self.journal.sequences[seq].operations[pos].reference}"
            for seq, pos in sorted(self.journal.blocked_positions(self.rules, preview=True))
            if self.journal.sequences[seq].operations[pos].needs_work
        ]

    def _update_blocked(self) -> None:
        positions = {
            pos
            for seq, pos in self.journal.blocked_positions(self.rules)
            if seq == self.sequence
        }
        new = positions - self.blocked_positions
        self.blocked_positions = positions
        if new:
            self.dependents_blocked.emit(
                [self._operations[pos].reference for pos in sorted(new)]
            )

    @staticmethod
    def _find_issue(
        results: dict[str, InstallResult],
    ) -> tuple[str, InstallResult, ComponentStatus] | None:
        """Return (component_id, result, issue_type) or None; errors come first."""
        warning = None
        for comp_id, result in results.items():
            if result.status == ComponentStatus.ERROR:
                return comp_id, result, ComponentStatus.ERROR
            if result.status == ComponentStatus.WARNING and warning is None:
                warning = (comp_id, result, ComponentStatus.WARNING)
        return warning

    # ========================================
    # WeiDU process
    # ========================================

    def _install_batch(self, batch: list[ComponentInfo]) -> dict[str, InstallResult]:
        """Install a batch of components with real-time output."""
        # Read on every call: each process, retry or reconciliation may change the log.
        installed = self.engine.installed_identities()
        already_installed = {}
        to_install = []
        for comp in batch:
            operation = self._operations[comp.sequence_idx]
            reinstall = operation.decision == OperationDecision.RETRY
            if not reinstall and operation.weidu_identity in installed:
                logger.info("Component %s already installed", comp.comp_id)
                confirmed = self.journal.previously_confirmed(self.sequence, comp.sequence_idx)
                already_installed[comp.comp_id] = InstallResult.without_process(
                    ComponentStatus.ALREADY_INSTALLED if confirmed else ComponentStatus.UNKNOWN
                )
            else:
                to_install.append(comp)
        if not to_install:
            return already_installed

        first = to_install[0]
        self._announce(first)
        timer = BatchTimer(len(to_install))

        def reached(index: int) -> None:
            timer.start(index)
            # The first component is announced before launch.
            if 0 < index < len(to_install):
                self._announce(to_install[index])

        positions = [comp.sequence_idx for comp in to_install]
        command_line = ""

        def command_created(command: list[str]) -> None:
            nonlocal command_line
            command_line = subprocess.list2cmdline(command)
            self.command_created.emit(command_line)

        def before_launch() -> None:
            # Persist the intent only once nothing can fail before WeiDU starts.
            self.journal.begin(self.sequence, positions, command_line)
            timer.start(0)

        runners: list[ProcessRunner] = []

        def runner_created(runner: ProcessRunner) -> None:
            runners.append(runner)
            self._process.attach(runner)

        callbacks = ProcessCallbacks(
            before_launch=before_launch,
            output=self.output_received.emit,
            error=self.diagnostic.emit,
            component_reached=reached,
            runner_created=runner_created,
            runner_finished=self._process.detach,
            command_created=command_created,
        )
        if first.component.is_dwn():
            results = self.engine.install_no_weidu_components(
                first.mod.id, to_install, ProcessRunner, callbacks
            )
        else:
            results = self.engine.install_components(
                tp2=first.tp2_name,
                components=to_install,
                language=str(self._operations[first.sequence_idx].language),
                extra_args=first.extra_args,
                input_lines=first.subcomponent_answers if len(to_install) == 1 else [],
                runner_factory=ProcessRunner,
                callbacks=callbacks,
            )
        timer.stop()

        self._apply_durations(results, to_install, timer)
        if self.is_stopped:
            if runners and all(runner.process is None for runner in runners):
                # Stopped before WeiDU started: the game is untouched, nothing to decide later
                results = {
                    comp.comp_id: InstallResult.without_process(ComponentStatus.PENDING)
                    for comp in to_install
                }
            else:
                self._mark_interrupted(results)
        return results | already_installed

    @staticmethod
    def _apply_durations(
        results: dict[str, InstallResult], launched: list[ComponentInfo], timer: BatchTimer
    ) -> None:
        """Attach to each result the share of the process its component took."""
        for comp, duration in zip(launched, timer.durations(), strict=True):
            if comp.comp_id in results:
                results[comp.comp_id] = replace(results[comp.comp_id], duration=duration)

    def _announce(self, comp: ComponentInfo) -> None:
        """Tell the interface which component WeiDU is installing."""
        mod_name = comp.mod.local_name or comp.mod.id
        self.component_started.emit(
            comp.sequence_idx, comp.comp_id, mod_name, comp.component.get_name()
        )

    @staticmethod
    def _mark_interrupted(results: dict[str, InstallResult]) -> None:
        """An unproven result after a stop request is an interruption."""
        for comp_id, result in results.items():
            if result.status == ComponentStatus.UNKNOWN:
                results[comp_id] = replace(result, status=ComponentStatus.STOPPED)

    # ========================================
    # Control from the interface
    # ========================================

    def set_user_decision(self, decision: UserDecision) -> None:
        """Set user decision and resume."""
        self.user_decision = decision
        self.decision_ready = True
        self._wake.set()

    def pause(self) -> None:
        """Request pause after current component finishes."""
        self.is_paused = True
        logger.info("Pause requested")

    def resume(self) -> None:
        """Resume from paused state."""
        self.is_paused = False
        self._wake.set()
        logger.info("Resuming installation")

    def stop(self) -> None:
        """Stop after the current process, ending any pause or pending decision."""
        super().stop()
        self._wake.set()

    def send_input(self, text: str) -> bool:
        """Send a line to the running WeiDU process; False when none can receive it."""
        return self._process.send_input(text)

    def update_pause_settings(self, pause_on_error: bool, pause_on_warning: bool) -> None:
        """Update pause settings during execution."""
        self.pause_on_error = pause_on_error
        self.pause_on_warning = pause_on_warning
        logger.debug(
            f"Updated pause settings: error={pause_on_error}, warning={pause_on_warning}"
        )
