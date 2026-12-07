from __future__ import annotations

from core.ComponentReference import ComponentReference
from core.Rules import DependencyRule


class LossProjection:
    """Components expected in plan order so far, those still available, and the lost ones.

    Lost components (expected, no longer available) and the dependencies on them are
    kept up to date along the plan instead of being recomputed at each position.
    """

    __slots__ = ("_dependents_by_target", "_lost", "_relevant", "available", "expected")

    def __init__(self, dependents_by_target: dict[ComponentReference, set[DependencyRule]]):
        self.expected: set[ComponentReference] = set()
        self.available: set[ComponentReference] = set()
        self._dependents_by_target = dependents_by_target
        self._lost: set[ComponentReference] = set()
        # None once the lost components changed: recomputed on the next request
        self._relevant: set[DependencyRule] | None = set()

    def provide(self, identities: set[ComponentReference]) -> None:
        """Components installed at this position, available to the following ones."""
        self.expected.update(identities)
        self.available.update(identities)
        if not self._lost.isdisjoint(identities):
            self._lost -= identities
            self._relevant = None

    def lose(self, identities: set[ComponentReference]) -> None:
        """Components expected at this position that will not be installed."""
        self.expected.update(identities)
        lost = identities - self.available
        if not lost <= self._lost:
            self._lost |= lost
            self._relevant = None

    def dependents_of_lost(self) -> set[DependencyRule]:
        """Dependencies targeting a lost component or its whole mod."""
        if self._relevant is None:
            relevant: set[DependencyRule] = set()
            for lost in self._lost:
                relevant.update(self._dependents_by_target.get(lost, ()))
            for mod_id in {lost.mod_id for lost in self._lost}:
                relevant.update(
                    self._dependents_by_target.get(ComponentReference.for_mod(mod_id), ())
                )
            self._relevant = relevant
        return self._relevant
