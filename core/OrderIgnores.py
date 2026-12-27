"""Order violations the user chose to ignore, per component of a sequence."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping

from core.ComponentReference import ComponentReference
from core.Rules import Rule, RuleViolation


class OrderIgnores:
    """Rules ignored per component, keyed by ``id(rule)`` as the violations are compared.

    The rules a component violated when its ignore was set are remembered: once it
    violates another rule, its ignore is cleared so that the new violation shows up.
    """

    def __init__(
        self, violations_of: Callable[[ComponentReference], Iterable[RuleViolation]]
    ) -> None:
        self._violations_of = violations_of
        self._ignored: dict[ComponentReference, set[int]] = {}
        self._baselines: dict[ComponentReference, set[int]] = {}

    @property
    def ignored(self) -> Mapping[ComponentReference, set[int]]:
        """Rule ids ignored per reference."""
        return self._ignored

    def is_ignored(self, reference: ComponentReference) -> bool:
        return reference in self._ignored

    def has_new_violations(
        self, reference: ComponentReference, violations: Iterable[RuleViolation]
    ) -> bool:
        """Whether some of these violations of the reference are not ignored."""
        ignored_rule_ids = self._ignored.get(reference, set())
        return bool({id(violation.rule) for violation in violations} - ignored_rule_ids)

    def pending(
        self, violations: Iterable[RuleViolation], ordered: Collection[ComponentReference]
    ) -> list[RuleViolation]:
        """Violations that at least one of the ordered components involved does not ignore."""
        return [
            violation
            for violation in violations
            if any(
                reference in ordered and self.has_new_violations(reference, (violation,))
                for reference in violation.affected_components
            )
        ]

    def ignore_all(self, reference: ComponentReference) -> bool:
        """Ignore every current violation of the reference; False if it has none."""
        rule_ids = self._violated_rule_ids(reference)
        if not rule_ids:
            return False
        self._ignored[reference] = set(rule_ids)
        self._baselines[reference] = rule_ids
        return True

    def set_rule_ignored(
        self, reference: ComponentReference, rule: Rule, ignored: bool
    ) -> None:
        """Ignore or restore the violations of one rule for the reference."""
        rule_ids = self._ignored.setdefault(reference, set())
        if ignored:
            rule_ids.add(id(rule))
        else:
            rule_ids.discard(id(rule))

        if rule_ids:
            self._baselines[reference] = self._violated_rule_ids(reference)
        else:
            self.clear(reference)

    def clear(self, reference: ComponentReference) -> None:
        self._ignored.pop(reference, None)
        self._baselines.pop(reference, None)

    def refresh(self) -> bool:
        """Clear the ignores of references violating a rule unknown when they were set.

        Returns:
            True if some ignore was cleared
        """
        outdated = [
            reference
            for reference in self._ignored
            if self._violated_rule_ids(reference) - self._baselines.get(reference, set())
        ]
        for reference in outdated:
            self.clear(reference)
        return bool(outdated)

    def _violated_rule_ids(self, reference: ComponentReference) -> set[int]:
        return {id(violation.rule) for violation in self._violations_of(reference)}
