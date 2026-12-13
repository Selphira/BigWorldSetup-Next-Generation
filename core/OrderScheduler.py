"""Incremental scheduling of a preferred install order.

What an entry waits for only grows as entries are placed: taking the first ready entry
in editorial order is a Kahn sort whose queue is ordered by editorial position.
Entries left unplaced are then searched for a cycle to report.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence, Set
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
import heapq

from core.ComponentReference import ComponentReference
from core.Rules import ComponentGroup, DependencyMode
from core.SelectionContext import SelectionContext


@dataclass(frozen=True, slots=True)
class ScheduledEntries:
    """Editorial entries split by the scheduling of a preferred order.

    Attributes:
        entries: Editorial entries without duplicates, in editorial order
        placed: Entries whose requirements were met, in installation order
        pending: Entries left waiting on a cycle or an absent target, in editorial order
        cycle: One cycle among the pending entries, empty when none waits on a cycle
    """

    entries: list[ComponentReference]
    placed: list[ComponentReference]
    pending: list[ComponentReference]
    cycle: tuple[ComponentReference, ...]

    def pending_at_editorial_positions(self) -> list[ComponentReference]:
        """Insert each pending entry right after the placed entry that precedes it editorially."""
        pending = set(self.pending)
        following: dict[ComponentReference | None, list[ComponentReference]] = defaultdict(list)
        anchor: ComponentReference | None = None
        for entry in self.entries:
            if entry in pending:
                following[anchor].append(entry)
            else:
                anchor = entry

        merged = list(following[None])
        for entry in self.placed:
            merged.append(entry)
            merged.extend(following[entry])
        return merged


class _GroupProgress:
    """Atoms a group of one entry still waits for.

    An ANY group is met by its first provided atom, an ALL group by its last distinct one.
    Atoms provided once met take the count below zero and are ignored.
    """

    __slots__ = ("entry", "remaining")

    def __init__(self, entry: int, remaining: int) -> None:
        self.entry = entry
        self.remaining = remaining


class OrderScheduler:
    """Places editorial entries once their predecessors and implicit requirements are met.

    An entry waits for its explicit predecessors and for every group of its implicit
    requirements. A group is made of atoms: exact references, or mod references met by
    any reference of the mod. A placed entry provides itself, its selected SUB answers
    and its mod; each atom is provided, and its waiting groups updated, only once.
    """

    def __init__(
        self,
        entries: Sequence[ComponentReference],
        predecessors: Mapping[ComponentReference, Set[ComponentReference]],
        requirements: Mapping[ComponentReference, Iterable[ComponentGroup]],
        choices: Mapping[ComponentReference, Set[ComponentReference]],
    ) -> None:
        """Index what each entry waits for; predecessors must be entries themselves."""
        self._entries = entries
        self._choices = choices
        self._waiting: list[int] = [0] * len(entries)
        self._successors: dict[ComponentReference, list[int]] = defaultdict(list)
        self._watchers: dict[ComponentReference, list[_GroupProgress]] = defaultdict(list)
        self._provided: set[ComponentReference] = set()
        self._ready: list[int] = []

        for entry_index, entry in enumerate(entries):
            for predecessor in predecessors.get(entry, ()):
                self._successors[predecessor].append(entry_index)
                self._waiting[entry_index] += 1
            for group in requirements.get(entry, ()):
                self._watch(entry_index, group)
            if not self._waiting[entry_index]:
                self._ready.append(entry_index)

    def schedule(self, earlier: Iterable[ComponentReference]) -> list[ComponentReference]:
        """Place every entry that becomes ready, earliest editorial position first.

        Args:
            earlier: References provided before the first placement, SUB answers included.

        Returns:
            The placed entries in order; the others wait on a cycle or an absent target.
        """
        for reference in earlier:
            self._provide(reference)

        heapq.heapify(self._ready)
        ordered = []
        while self._ready:
            entry = self._entries[heapq.heappop(self._ready)]
            ordered.append(entry)
            self._place(entry)
        return ordered

    # ========================================
    # Readiness
    # ========================================

    def _watch(self, entry_index: int, group: ComponentGroup) -> None:
        """Make the entry wait for a group, unless it is met without any atom."""
        atoms = dict.fromkeys(group.components)
        if group.operator == DependencyMode.ALL:
            if not atoms:
                return
            progress = _GroupProgress(entry_index, len(atoms))
        else:
            # An ANY group without atoms is never met: the entry waits for it forever
            progress = _GroupProgress(entry_index, 1)

        self._waiting[entry_index] += 1
        for atom in atoms:
            self._watchers[atom].append(progress)

    def _place(self, entry: ComponentReference) -> None:
        for successor in self._successors.get(entry, ()):
            self._release(successor)
        self._provide(entry)
        for option in self._choices.get(entry, ()):
            self._provide(option)

    def _provide(self, reference: ComponentReference) -> None:
        """Meet the atoms of a reference: itself and the mod it belongs to."""
        for atom in (reference, ComponentReference.for_mod(reference.mod_id)):
            if atom in self._provided:
                continue
            self._provided.add(atom)
            for progress in self._watchers.pop(atom, ()):
                progress.remaining -= 1
                if progress.remaining == 0:
                    self._release(progress.entry)

    def _release(self, entry_index: int) -> None:
        self._waiting[entry_index] -= 1
        if not self._waiting[entry_index]:
            heapq.heappush(self._ready, entry_index)


@dataclass(frozen=True, slots=True)
class PendingProviders:
    """Entries left unplaced, indexed by the references they would provide.

    Each list keeps the iteration order of the pending set it was built from, so that
    a cycle diagnostic adds candidates in the same order as a scan of that set.
    """

    by_reference: Mapping[ComponentReference, list[ComponentReference]]
    by_mod: Mapping[str, list[ComponentReference]]

    @classmethod
    def of(
        cls,
        pending: Iterable[ComponentReference],
        choices: Mapping[ComponentReference, Set[ComponentReference]],
    ) -> PendingProviders:
        """Index each pending entry under itself, its selected SUB answers and their mods."""
        by_reference: dict[ComponentReference, list[ComponentReference]] = defaultdict(list)
        by_mod: dict[str, list[ComponentReference]] = defaultdict(list)
        for candidate in pending:
            identities = {candidate} | choices.get(candidate, set())
            for identity in identities:
                by_reference[identity].append(candidate)
            for mod_id in {identity.mod_id for identity in identities}:
                by_mod[mod_id].append(candidate)
        return cls(by_reference, by_mod)

    def providing(self, reference: ComponentReference) -> list[ComponentReference]:
        """Pending entries that would satisfy a reference, a mod reference included."""
        if reference.is_mod():
            return self.by_mod.get(reference.mod_id, [])
        return self.by_reference.get(reference, [])


def schedule_editorial(
    entries: list[ComponentReference],
    before: dict[ComponentReference, set[ComponentReference]],
    requirements: Mapping[ComponentReference, list[ComponentGroup]],
    choices: Mapping[ComponentReference, Set[ComponentReference]],
    earlier: Set[ComponentReference],
    listed_only: bool,
) -> ScheduledEntries:
    """Place each editorial entry once ready, the earliest editorial position first.

    With ``listed_only``, requirement atoms that neither the entries nor the earlier
    components can provide are dropped instead of being waited for forever.

    Args:
        entries: Editorial entries without duplicates
        before: Explicit predecessors of each entry, completed in place by the cycle search
        requirements: Groups of implicit requirements of each entry
        choices: Selected SUB answers of each component
        earlier: Components installed by the previous sequences
        listed_only: Whether only the entries and the earlier components can provide
    """
    available = set(earlier) | {option for base in earlier for option in choices.get(base, ())}

    scheduled_requirements: Mapping[ComponentReference, list[ComponentGroup]] = requirements
    if listed_only:
        providable = _providable_atoms(entries, available, choices)
        scheduled_requirements = {
            ref: _restricted_groups(groups, providable) for ref, groups in requirements.items()
        }

    ordered = OrderScheduler(entries, before, scheduled_requirements, choices).schedule(
        available
    )

    placed = set(ordered)
    pending = [ref for ref in entries if ref not in placed]
    cycle: tuple[ComponentReference, ...] = ()
    if pending:
        available.update(placed)
        available.update(option for ref in ordered for option in choices.get(ref, ()))
        cycle = _find_order_cycle(
            pending, before, requirements, SelectionContext.of(available), choices
        )
    return ScheduledEntries(entries, ordered, pending, cycle)


def _providable_atoms(
    entries: list[ComponentReference],
    available: set[ComponentReference],
    choices: Mapping[ComponentReference, Set[ComponentReference]],
) -> set[ComponentReference]:
    """Atoms the scheduler can provide: entries, their SUB answers, earlier ones and mods."""
    provided = set(available)
    for entry in entries:
        provided.add(entry)
        provided.update(choices.get(entry, ()))
    provided.update({ComponentReference.for_mod(ref.mod_id) for ref in provided})
    return provided


def _restricted_groups(
    groups: list[ComponentGroup], providable: set[ComponentReference]
) -> list[ComponentGroup]:
    """Drop the atoms nothing can provide, and the groups left without any atom."""
    restricted = []
    for group in groups:
        atoms = tuple(atom for atom in group.components if atom in providable)
        if atoms:
            restricted.append(ComponentGroup(atoms, group.operator))
    return restricted


def _find_order_cycle(
    pending: list[ComponentReference],
    before: dict[ComponentReference, set[ComponentReference]],
    requirements: Mapping[ComponentReference, list[ComponentGroup]],
    available: SelectionContext,
    choices: Mapping[ComponentReference, Set[ComponentReference]],
) -> tuple[ComponentReference, ...]:
    """Add the pending providers of each missing target, then look for a cycle.

    A target that no pending entry provides adds no edge: it is absent, not a cycle.
    """
    providers = PendingProviders.of(set(pending), choices)
    for ref in pending:
        for group in requirements[ref]:
            if group.matches(available):
                continue
            for missing in group.get_missing_components(available):
                before[ref].update(providers.providing(missing))
    try:
        TopologicalSorter(before).prepare()
    except CycleError as error:
        return tuple(error.args[1])
    return ()
