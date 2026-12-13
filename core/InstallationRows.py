"""Rows of the installation page: the planned order and the state of each operation.

A run that has not started yet is shown from the current install order; once a
journal exists, it is the only source, so that a resume shows the frozen plan.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from core.GameModels import GameDefinition, GameSequence
from core.InstallationJournal import InstallationJournal, Operation
from core.models.PauseEntry import PauseEntry
from core.ModManager import ModManager
from core.weidu_types import ComponentStatus


class RowKind(Enum):
    """What a row of the installation table stands for."""

    SEQUENCE = "sequence"
    PAUSE = "pause"
    COMPONENT = "component"


class RowStatus(Enum):
    """Status shown to the user, coarser than the proven status of the journal."""

    QUEUED = "queued"
    INSTALLING = "installing"
    INSTALLED = "installed"
    WARNING = "warning"
    FAILED = "failed"
    SKIPPED = "skipped"
    BLOCKED = "blocked"
    ALREADY_INSTALLED = "already_installed"
    INTERRUPTED = "interrupted"
    UNINSTALLING = "uninstalling"
    PAUSE_PASSED = "pause_passed"


# Status shown for each journal status, when no WeiDU process is running
ROW_STATUS_BY_COMPONENT_STATUS: dict[ComponentStatus, RowStatus] = {
    ComponentStatus.PENDING: RowStatus.QUEUED,
    ComponentStatus.RUNNING: RowStatus.INTERRUPTED,
    ComponentStatus.UNKNOWN: RowStatus.INTERRUPTED,
    ComponentStatus.STOPPED: RowStatus.INTERRUPTED,
    ComponentStatus.BLOCKED: RowStatus.BLOCKED,
    ComponentStatus.SUCCESS: RowStatus.INSTALLED,
    ComponentStatus.WARNING: RowStatus.WARNING,
    ComponentStatus.ERROR: RowStatus.FAILED,
    ComponentStatus.SKIPPED: RowStatus.SKIPPED,
    ComponentStatus.ALREADY_INSTALLED: RowStatus.ALREADY_INSTALLED,
}


@dataclass(frozen=True)
class InstallationRow:
    """One line of the installation table.

    Attributes:
        kind: Sequence header, pause or component
        sequence: Index of the sequence in the journal (or in the planned orders)
        position: Index of the operation in its sequence, -1 for a sequence header
        title: Sequence name, pause description or mod name
        detail: Sequence folder or component name
        status: Status shown, None for a sequence header
        duration: Seconds taken by the last attempt, None when unknown
        attempts: Number of WeiDU attempts made for the operation
        messages: Warnings and errors recorded for the operation
    """

    kind: RowKind
    sequence: int
    position: int
    title: str
    detail: str = ""
    status: RowStatus | None = None
    duration: float | None = None
    attempts: int = 0
    messages: tuple[str, ...] = field(default_factory=tuple)

    @property
    def key(self) -> tuple[int, int]:
        """(sequence, position) identifying the operation of the row."""
        return self.sequence, self.position


class InstallationRows:
    """Build the rows of the installation table, in installation order."""

    def __init__(self, mods: ModManager):
        self._mods = mods

    def build(
        self,
        game: GameDefinition,
        orders: dict[int, list[str]],
        folders: dict[str, str],
        journal: InstallationJournal | None,
        running: bool = False,
    ) -> list[InstallationRow]:
        """Rows of every planned sequence: its header, then its operations.

        Args:
            game: Game definition giving the sequence names
            orders: Planned order of each game sequence
            folders: Game folders by game code
            journal: Journal of the open run, None before the run starts
            running: Whether a WeiDU process may be working on the running operations;
                otherwise they were interrupted
        """
        rows = []
        # The journal only holds the sequences that have an order, in game order.
        for number, (game_index, sequence) in enumerate(self._planned_sequences(game, orders)):
            rows.append(
                InstallationRow(
                    RowKind.SEQUENCE,
                    number,
                    -1,
                    sequence.name,
                    folders.get(sequence.game, ""),
                )
            )
            if journal is not None and number < len(journal.sequences):
                operations = journal.sequences[number].operations
                rows += [
                    self._operation_row(number, pos, op, running)
                    for pos, op in enumerate(operations)
                ]
            else:
                rows += [
                    self._planned_row(number, pos, reference)
                    for pos, reference in enumerate(orders[game_index])
                ]
        return rows

    @staticmethod
    def _planned_sequences(
        game: GameDefinition, orders: dict[int, list[str]]
    ) -> list[tuple[int, GameSequence]]:
        """(game index, sequence) of the sequences with something to install.

        Same selection as the capture of the journal sequences, so that their indexes match.
        """
        planned = []
        for index in range(game.sequence_count):
            sequence = game.get_sequence(index)
            if sequence and orders.get(index):
                planned.append((index, sequence))
        return planned

    def _planned_row(self, sequence: int, position: int, reference: str) -> InstallationRow:
        """Row of a component not yet captured in a journal."""
        if PauseEntry.is_pause(reference):
            return self._pause_row(sequence, position, reference, RowStatus.QUEUED)
        mod_name, component_name = self._names(reference)
        return InstallationRow(
            RowKind.COMPONENT, sequence, position, mod_name, component_name, RowStatus.QUEUED
        )

    def _operation_row(
        self, sequence: int, position: int, op: Operation, running: bool
    ) -> InstallationRow:
        if op.is_pause:
            status = (
                RowStatus.QUEUED
                if op.status == ComponentStatus.PENDING
                else RowStatus.PAUSE_PASSED
            )
            return self._pause_row(sequence, position, op.reference, status)

        status = ROW_STATUS_BY_COMPONENT_STATUS[op.status]
        if running and op.status == ComponentStatus.RUNNING:
            status = RowStatus.INSTALLING
        mod_name, component_name = self._names(op.reference)
        return InstallationRow(
            RowKind.COMPONENT,
            sequence,
            position,
            mod_name,
            component_name,
            status,
            op.duration,
            op.attempts,
            tuple(op.messages),
        )

    @staticmethod
    def _pause_row(
        sequence: int, position: int, reference: str, status: RowStatus
    ) -> InstallationRow:
        _, description = PauseEntry.parse(reference)
        return InstallationRow(RowKind.PAUSE, sequence, position, description, status=status)

    def _names(self, reference: str) -> tuple[str, str]:
        """Mod and component names; the reference stands in for what the catalogue lacks."""
        mod_id, _, key = reference.partition(":")
        mod = self._mods.get_mod_by_id(mod_id)
        if mod is None:
            return mod_id, reference
        component = mod.get_component(key)
        return mod.local_name or mod.id, component.get_name() if component else reference
