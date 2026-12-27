"""Components of each installation sequence: ordered ones, ones left to order, order issues."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
import logging

from constants import WEIDU_MOD_ID
from core.ComponentReference import ComponentReference
from core.GameModels import GameDefinition
from core.Mod import ModLookup
from core.models.PauseEntry import PauseEntry
from core.Rules import RuleSeverity, RuleViolation

# Mods of the WeiDU binary itself, never ordered with the selected components
WEIDU_MOD_IDS = (WEIDU_MOD_ID, "weidu")


logger = logging.getLogger(__name__)


class SequenceValidation:
    """Order issues of one sequence, indexed by component reference.

    Errors and warnings are kept apart: a component flagged with both still
    counts as a warning, so ignoring errors alone does not hide it.
    """

    def __init__(self) -> None:
        self._errors: set[ComponentReference] = set()
        self._warnings: set[ComponentReference] = set()
        self._violations: tuple[RuleViolation, ...] = ()

    @property
    def violations(self) -> tuple[RuleViolation, ...]:
        """Violations last recorded, each one listed once."""
        return self._violations

    def record(self, violations: Iterable[RuleViolation]) -> None:
        """Replace the issues with those of these violations."""
        self.clear()
        self._violations = tuple(violations)
        for violation in self._violations:
            for reference in violation.affected_components:
                if violation.is_error:
                    self.add_error(reference)
                elif violation.is_warning:
                    self.add_warning(reference)

    def add_warning(self, reference: ComponentReference) -> None:
        self._warnings.add(reference)

    def add_error(self, reference: ComponentReference) -> None:
        self._errors.add(reference)

    @property
    def has_errors(self) -> bool:
        return bool(self._errors)

    @property
    def has_warnings(self) -> bool:
        return bool(self._warnings)

    def severity(self, reference: ComponentReference) -> RuleSeverity | None:
        """Most severe issue of a component, None when it has none."""
        if reference in self._errors:
            return RuleSeverity.ERROR
        if reference in self._warnings:
            return RuleSeverity.WARNING
        return None

    def clear(self) -> None:
        self._errors.clear()
        self._warnings.clear()
        self._violations = ()


@dataclass
class SequenceData:
    """Components of one sequence: in installation order, and not ordered yet."""

    ordered: list[ComponentReference]
    unordered: list[ComponentReference]
    validation: SequenceValidation = field(default_factory=SequenceValidation)

    @property
    def total_count(self) -> int:
        return len(self.ordered) + len(self.unordered)

    @property
    def is_complete(self) -> bool:
        return not self.unordered

    def ordered_components(self) -> list[ComponentReference]:
        """Ordered components, pauses left out."""
        return [reference for reference in self.ordered if not reference.is_pause()]

    def apply_order(self, order: list[ComponentReference]) -> None:
        """Order the components listed by an order, with its pauses; the others are unordered.

        Entries of the order that are not components of the sequence are dropped.
        """
        PauseEntry.reset_counter()

        pool = {
            reference: reference
            for reference in self.ordered + self.unordered
            if not reference.is_pause()
        }
        ordered = []
        for reference in order:
            if reference.is_pause():
                ordered.append(reference)
            elif reference in pool:
                ordered.append(pool.pop(reference))

        self.ordered = ordered
        self.unordered = list(pool.values())

    def editorial_entries(
        self, editorial_order: list[ComponentReference]
    ) -> list[ComponentReference]:
        """Entries of an editorial order kept for this sequence: its components and the pauses."""
        components = {
            reference for reference in self.ordered + self.unordered if not reference.is_pause()
        }
        return [
            reference
            for reference in editorial_order
            if reference in components or reference.is_pause()
        ]


class InstallSequences(dict[int, SequenceData]):
    """Sequences of a game by index; a sequence sees the components ordered by the others."""

    @classmethod
    def distribute(
        cls, game: GameDefinition, selection: list[str], catalogue: ModLookup
    ) -> tuple[InstallSequences, list[str]]:
        """Leave every selected component unordered in each sequence allowing it.

        Returns:
            The sequences, and the selected entries that are unknown or allowed nowhere
        """
        sequences = cls({index: SequenceData([], []) for index in range(game.sequence_count)})
        missing = []
        for entry in selection:
            try:
                reference = ComponentReference.from_string(entry)
            except ValueError:
                missing.append(entry)
                continue

            if reference.mod_id in WEIDU_MOD_IDS or not reference.is_component():
                continue

            mod = catalogue.get_mod_by_id(reference.mod_id)
            if not mod or not mod.get_component(reference.comp_key):
                missing.append(entry)
            elif not sequences._place(game, reference):
                logger.warning(f"Component not allowed in any sequence: {reference}")
                missing.append(entry)

        return sequences, missing

    def _place(self, game: GameDefinition, reference: ComponentReference) -> bool:
        key = reference.get_base_component_key()
        placed = False
        for index, sequence in enumerate(game.sequences):
            if sequence.is_mod_allowed(reference.mod_id) and sequence.is_component_allowed(
                reference.mod_id, key
            ):
                self[index].unordered.append(reference)
                placed = True
        return placed

    # ========================================
    # Context of a sequence
    # ========================================

    def ordered_before(self, index: int) -> set[ComponentReference]:
        """Entries ordered by the sequences installed before this one."""
        return {
            reference
            for other, sequence in self.items()
            if other < index
            for reference in sequence.ordered
        }

    def ordered_after(self, index: int) -> set[ComponentReference]:
        """Entries ordered by the sequences installed after this one."""
        return {
            reference
            for other, sequence in self.items()
            if other > index
            for reference in sequence.ordered
        }

    # ========================================
    # Whole order
    # ========================================

    @property
    def has_ordered(self) -> bool:
        return any(sequence.ordered for sequence in self.values())

    @property
    def unordered_count(self) -> int:
        return sum(len(sequence.unordered) for sequence in self.values())

    @property
    def is_complete(self) -> bool:
        return all(sequence.is_complete for sequence in self.values())

    def unavailable(
        self, orders: dict[int, list[ComponentReference]]
    ) -> list[tuple[int, ComponentReference]]:
        """Entries of orders that their sequence cannot take: unknown, or listed twice.

        A pause is unavailable only for a sequence that does not exist.
        """
        unavailable = []
        for index, order in orders.items():
            sequence = self.get(index)
            pool = set(sequence.ordered + sequence.unordered) if sequence else set()
            for reference in order:
                if sequence and reference.is_pause():
                    continue
                if reference in pool:
                    pool.remove(reference)
                else:
                    unavailable.append((index, reference))
        return unavailable
