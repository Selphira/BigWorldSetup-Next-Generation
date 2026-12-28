"""Circular dependencies between the components of one mod."""

from __future__ import annotations

from collections.abc import Iterable


class ComponentCycles:
    """Tells which dependencies between the components of a mod close a cycle.

    No installation order satisfies every dependency of a cycle. A component
    depending on itself is the shortest one.
    """

    def __init__(self, dependencies: Iterable[tuple[str, str]]) -> None:
        """Index the dependencies, as (component, component it depends on) pairs."""
        self._targets: dict[str, set[str]] = {}
        for component, target in dependencies:
            self._targets.setdefault(component, set()).add(target)
        self._reachable: dict[str, set[str]] = {}

    def closes_cycle(self, component: str, target: str) -> bool:
        """Tell whether the target depends in turn on the component, directly or not."""
        return component == target or component in self._reachable_from(target)

    def _reachable_from(self, component: str) -> set[str]:
        """Return every component the given one depends on, directly or not."""
        reachable = self._reachable.get(component)
        if reachable is not None:
            return reachable

        reachable = set()
        to_visit = [component]
        while to_visit:
            for target in self._targets.get(to_visit.pop(), ()):
                if target not in reachable:
                    reachable.add(target)
                    to_visit.append(target)

        self._reachable[component] = reachable
        return reachable
