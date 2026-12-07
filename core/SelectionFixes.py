"""Selection changes offered to resolve the violations of the current selection."""

from __future__ import annotations

from collections.abc import Iterable

from core.ComponentReference import ComponentReference, ReferenceIndexes
from core.Mod import Component, Mod
from core.Rules import DependencyRule, IncompatibilityRule, Rule, RuleViolation

# A reference to select or unselect, with the catalogue object that names it
SelectionFix = tuple[ComponentReference, Mod | Component]


class SelectionFixes:
    """Components to select or unselect to resolve selection violations.

    Every list holds each reference once, in the order the violations give them;
    references missing from the catalogue are left out.
    """

    def __init__(self, indexes: ReferenceIndexes) -> None:
        self._indexes = indexes

    # ========================================
    # Violations of a row
    # ========================================

    def violations_of(self, reference: ComponentReference) -> list[RuleViolation]:
        """Violations of a component; for a MUC, those of its selected option."""
        if not reference.is_muc():
            return self._indexes.get_selection_violations(reference)

        for option in self._indexes.get_children(reference):
            if option in self._indexes.selection_index:
                return self._indexes.get_selection_violations(option)
        return []

    def selected_descendants(self, reference: ComponentReference) -> list[ComponentReference]:
        """Selected components and SUB answers under a reference, the reference included."""
        if reference in self._indexes.selection_index and (
            reference.is_component() or reference.is_sub_option()
        ):
            return [reference]

        return [
            descendant
            for child in self._indexes.get_children(reference)
            for descendant in self.selected_descendants(child)
        ]

    def violations_under(self, references: Iterable[ComponentReference]) -> list[RuleViolation]:
        return [
            violation
            for reference in references
            for violation in self._indexes.get_selection_violations(reference)
        ]

    # ========================================
    # Fixes
    # ========================================

    def missing_requirements(self, violations: Iterable[RuleViolation]) -> list[SelectionFix]:
        """Unselected requirements of the dependencies."""
        return self._resolved(
            reference
            for violation in self._of_type(violations, DependencyRule)
            for reference in violation.affected_components[1:]
            if reference not in self._indexes.selection_index
        )

    def dependents(
        self, violations: Iterable[RuleViolation]
    ) -> tuple[list[SelectionFix], list[SelectionFix]]:
        """Selected components, then mods, needing a requirement of the dependencies."""
        selected_mods = {reference.mod_id for reference in self._indexes.selection_index}
        sources = [
            reference
            for violation in self._of_type(violations, DependencyRule)
            for reference in violation.rule.sources
        ]
        components = [
            reference
            for reference in sources
            if not reference.is_mod() and reference in self._indexes.selection_index
        ]
        mods = [
            reference
            for reference in sources
            if reference.is_mod() and reference.mod_id in selected_mods
        ]
        return self._resolved(components), self._resolved(mods)

    def conflicts_of(
        self, reference: ComponentReference, violations: Iterable[RuleViolation]
    ) -> list[SelectionFix]:
        """Selected components on the other side of the incompatibilities of a reference."""
        return self._resolved(
            other
            for violation in self._of_type(violations, IncompatibilityRule)
            for other in (
                violation.rule.targets
                if reference in violation.rule.sources
                else violation.rule.sources
            )
            if other in self._indexes.selection_index
        )

    def mod_conflicts(
        self, components: list[ComponentReference], violations: Iterable[RuleViolation]
    ) -> list[SelectionFix]:
        """Selected components of the incompatibilities whose source is one of these components."""
        own = set(components)
        return self._resolved(
            reference
            for violation in self._of_type(violations, IncompatibilityRule)
            if any(source in own for source in violation.rule.sources)
            for reference in set(violation.rule.sources) | set(violation.rule.targets)
            if reference in self._indexes.selection_index
        )

    # ========================================
    # Helpers
    # ========================================

    @staticmethod
    def _of_type(
        violations: Iterable[RuleViolation], rule_class: type[Rule]
    ) -> Iterable[RuleViolation]:
        return (violation for violation in violations if isinstance(violation.rule, rule_class))

    def _resolved(self, references: Iterable[ComponentReference]) -> list[SelectionFix]:
        fixes: dict[ComponentReference, Mod | Component] = {}
        for reference in references:
            target = self._indexes.resolve(reference)
            if target:
                fixes[reference] = target
        return list(fixes.items())
