"""Removal of an installed component, with everything WeiDU installed after it.

WeiDU only removes the last entries of WeiDU.log without side effects: removing
an older entry makes it uninstall, then reinstall by itself, every later entry.
The uninstaller therefore removes the log from its end down to the component,
one WeiDU process per run of consecutive entries of the same TP2. The removed
operations of the run are put back in the queue, except the chosen component,
which is skipped for the rest of the run.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
from pathlib import Path
import threading

from PySide6.QtCore import Qt, QThread, Signal

from core.InstallationJournal import InstallationJournal, RunDivergenceError
from core.InstallationWorker import ProcessRunner
from core.RuleManager import RuleManager
from core.TranslationManager import tr
from core.WeiDUInstallerEngine import WeiDUInstallerEngine
from core.WeiDULogParser import WeiDULogEntry, WeiDULogParser

logger = logging.getLogger(__name__)

# (TP2, component, language) as recorded by WeiDU.log
Identity = tuple[str, str, str]


class UninstallRefused(Exception):
    """The component cannot be uninstalled; the message is meant for the user."""


# ============================================================================
# Plan
# ============================================================================


@dataclass(frozen=True)
class UninstallStep:
    """Components of one TP2 removed by a single WeiDU process.

    Attributes:
        tp2_path: TP2 path as written in WeiDU.log
        language: Language recorded in WeiDU.log
        numbers: Component numbers, in reverse log order
        identities: WeiDU.log identities removed by the step
        operations: (sequence, position) of the run operations removed by the step
    """

    tp2_path: str
    language: str
    numbers: tuple[str, ...]
    identities: frozenset[Identity]
    operations: tuple[tuple[int, int], ...]


@dataclass
class UninstallPlan:
    """What uninstalling a component removes, reinstalls and blocks.

    Attributes:
        target: (sequence, position) of the component the user chose to remove
        target_reference: Reference of that component
        steps: WeiDU processes to launch, in execution order
        reinstalled: References put back in the queue
        outside_run: WeiDU.log entries that no operation of the run explains;
            they are removed and never reinstalled
        blocked: References that will be blocked once the component is skipped
    """

    target: tuple[int, int]
    target_reference: str
    steps: list[UninstallStep]
    reinstalled: list[str] = field(default_factory=list)
    outside_run: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)

    @property
    def operations(self) -> list[tuple[int, int]]:
        """(sequence, position) of every run operation the plan removes."""
        return [key for step in self.steps for key in step.operations]


class InstallationUninstaller:
    """Decide what an uninstallation removes; the game itself is changed by UninstallWorker."""

    def __init__(self, log_parser: WeiDULogParser):
        self._log_parser = log_parser

    @staticmethod
    def uninstallable_sequence(journal: InstallationJournal) -> int | None:
        """Last sequence holding an installed component.

        Earlier sequences are closed: a later one may already have imported them (EET).
        """
        last = None
        for number, sequence in enumerate(journal.sequences):
            if any(op.installed for op in sequence.operations if not op.is_pause):
                last = number
        return last

    @classmethod
    def can_uninstall(cls, journal: InstallationJournal, sequence: int, position: int) -> bool:
        """Whether the operation is an installed component that WeiDU can remove."""
        operation = journal.sequences[sequence].operations[position]
        return (
            not operation.is_pause
            and operation.installed
            and not operation.confirmed_without_log
            and sequence == cls.uninstallable_sequence(journal)
        )

    def plan(
        self, journal: InstallationJournal, rules: RuleManager, sequence: int, position: int
    ) -> UninstallPlan:
        """Plan the removal of a component and of every WeiDU.log entry after it.

        Raises:
            UninstallRefused: The component is not removable or WeiDU.log cannot be read
        """
        target = journal.sequences[sequence].operations[position]
        if not self.can_uninstall(journal, sequence, position):
            raise UninstallRefused(
                tr("page.installation.uninstall.refused", component=target.reference)
            )

        folder = journal.sequences[sequence].folder
        entries = self._read_log(Path(folder))
        start = self._last_index_of(entries, target.weidu_identity)
        if start is None:
            raise UninstallRefused(
                tr("page.installation.uninstall.not_logged", component=target.reference)
            )

        owners = self._installed_operations(journal, folder)
        tail = entries[start:]
        plan = UninstallPlan((sequence, position), target.reference, self._steps(tail, owners))

        removed = set(plan.operations)
        plan.reinstalled = [
            journal.sequences[s].operations[p].reference
            for s, p in sorted(removed - {plan.target})
        ]
        plan.outside_run = [
            entry.full_line for entry in tail if entry.weidu_identity not in owners
        ]
        newly_blocked = journal.blocked_positions(
            rules, assume_skipped={plan.target}
        ) - journal.blocked_positions(rules)
        plan.blocked = [
            journal.sequences[s].operations[p].reference
            for s, p in sorted(newly_blocked - {plan.target})
        ]
        return plan

    def _read_log(self, folder: Path) -> list[WeiDULogEntry]:
        try:
            return list(self._log_parser.iter_entries(folder / "WeiDU.log"))
        except (OSError, ValueError) as error:
            raise UninstallRefused(str(error)) from error

    @staticmethod
    def _last_index_of(entries: list[WeiDULogEntry], identity: Identity) -> int | None:
        for index in range(len(entries) - 1, -1, -1):
            if entries[index].weidu_identity == identity:
                return index
        return None

    @staticmethod
    def _installed_operations(
        journal: InstallationJournal, folder: str
    ) -> dict[Identity, list[tuple[int, int]]]:
        """Installed operations of a game folder, by WeiDU.log identity."""
        owners: dict[Identity, list[tuple[int, int]]] = {}
        for number, sequence in enumerate(journal.sequences):
            if sequence.folder != folder:
                continue
            for position, op in enumerate(sequence.operations):
                if not op.is_pause and op.installed:
                    owners.setdefault(op.weidu_identity, []).append((number, position))
        return owners

    @staticmethod
    def _steps(
        tail: list[WeiDULogEntry], owners: dict[Identity, list[tuple[int, int]]]
    ) -> list[UninstallStep]:
        """Group the entries from the end of the log by consecutive TP2 and language."""
        groups: list[list[WeiDULogEntry]] = []
        for entry in reversed(tail):
            if groups and _same_process(groups[-1][-1], entry):
                groups[-1].append(entry)
            else:
                groups.append([entry])

        return [
            UninstallStep(
                group[0].tp2_path,
                group[0].language,
                tuple(entry.component_number for entry in group),
                frozenset(entry.weidu_identity for entry in group),
                tuple(key for entry in group for key in owners.get(entry.weidu_identity, [])),
            )
            for group in groups
        ]


def _same_process(previous: WeiDULogEntry, entry: WeiDULogEntry) -> bool:
    return (
        previous.tp2_path.lower() == entry.tp2_path.lower()
        and previous.language == entry.language
    )


# ============================================================================
# Execution
# ============================================================================


class UninstallWorker(QThread):
    """Run the WeiDU processes of an uninstall plan and record each step.

    Each step is recorded in the journal once WeiDU.log proves it: an
    interruption in between is detected by the reconciliation on resume.

    Signals:
        step_started: (step number, step count, operations of the step)
        step_finished: (step number) once recorded in the journal
        output_received: (text, stream type) of the WeiDU process
        command_created: WeiDU command line
        failed: message explaining why the uninstallation stopped
    """

    step_started = Signal(int, int, list)
    step_finished = Signal(int)
    output_received = Signal(str, str)
    command_created = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        engine: WeiDUInstallerEngine,
        plan: UninstallPlan,
        journal: InstallationJournal,
        log_parser: WeiDULogParser,
    ):
        super().__init__()
        self.engine = engine
        self.plan = plan
        self.journal = journal
        self._log_parser = log_parser
        self.is_stopped = False
        self._runner: ProcessRunner | None = None
        self._runner_lock = threading.Lock()

    def run(self) -> None:
        """Remove the steps one by one; any divergence stops the uninstallation."""
        try:
            self.journal.sequences[self.plan.target[0]].verify_base()
            for number, step in enumerate(self.plan.steps, start=1):
                if self.is_stopped:
                    return
                self.step_started.emit(number, len(self.plan.steps), list(step.operations))
                self._verify_tail(step)
                self._run_step(step)

                # Record what WeiDU.log proves removed, even after a stop request.
                remaining = step.identities & self._logged()
                self.journal.record_uninstalled(
                    [key for key in step.operations if self._identity(key) not in remaining],
                    self.plan.target,
                )
                self.step_finished.emit(number)
                if remaining:
                    if not self.is_stopped:
                        self.failed.emit(self._incomplete_message(remaining))
                    return
                logger.info("Uninstalled %s %s", step.tp2_path, " ".join(step.numbers))
        except (RunDivergenceError, OSError, ValueError) as error:
            logger.exception("Uninstallation stopped")
            self.failed.emit(str(error))

    def _verify_tail(self, step: UninstallStep) -> None:
        """Refuse to go on when the step is no longer at the end of WeiDU.log."""
        identities = self._log_parser.installed_identities(self.engine.weidu_log)
        if set(identities[-len(step.numbers) :]) != step.identities:
            raise ValueError(tr("page.installation.uninstall.log_changed"))

    def _run_step(self, step: UninstallStep) -> None:
        command = self.engine.uninstall_command(
            step.tp2_path, step.language, list(step.numbers)
        )
        self.command_created.emit(" ".join(command))

        runner = ProcessRunner(command, self.engine.game_dir)
        runner.output_received.connect(self.output_received, Qt.ConnectionType.DirectConnection)
        with self._runner_lock:
            self._runner = runner
        try:
            runner.start()
            runner.wait()
        finally:
            with self._runner_lock:
                self._runner = None

    def _logged(self) -> set[Identity]:
        return set(self._log_parser.installed_identities(self.engine.weidu_log))

    def _identity(self, key: tuple[int, int]) -> Identity:
        sequence, position = key
        return self.journal.sequences[sequence].operations[position].weidu_identity

    @staticmethod
    def _incomplete_message(remaining: set[Identity]) -> str:
        entries = ", ".join(f"{tp2} #{number}" for tp2, number, _ in sorted(remaining))
        return tr("page.installation.uninstall.incomplete", entries=entries)

    # ========================================
    # Control from the interface
    # ========================================

    def stop(self) -> None:
        """Stop after the current process; its stdin is closed to end any prompt."""
        self.is_stopped = True
        with self._runner_lock:
            if self._runner:
                self._runner.stop()

    def force_stop(self) -> None:
        """Terminate the WeiDU process tree after an explicit confirmation."""
        with self._runner_lock:
            if self._runner:
                self._runner.force_stop()

    def has_live_process(self) -> bool:
        """Whether a WeiDU process is still running."""
        with self._runner_lock:
            runner = self._runner
            return bool(runner and runner.process and runner.process.poll() is None)
