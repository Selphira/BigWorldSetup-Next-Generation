"""Selection changes offered to resolve the violations of the current selection."""

from __future__ import annotations

from collections.abc import Iterable

from core.ComponentReference import ComponentReference, ReferenceIndexes
from core.Mod import Component, Mod
from core.Rules import (
    ComponentGroup,
    DependencyMode,
    DependencyRule,
    IncompatibilityRule,
    Rule,
    RuleViolation,
)

# A reference to select or unselect, with the catalogue object that names it
SelectionFix = tuple[ComponentReference, Mod | Component]

# The selected answer of a SUB prompt, and the one to select in its place
AnswerChange = tuple[ComponentReference, ComponentReference]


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
        is_selected = reference in self._indexes.selection_index and (
            reference.is_component() or reference.is_sub_option()
        )
        descendants = [
            descendant
            for child in self._indexes.get_children(reference)
            for descendant in self.selected_descendants(child)
        ]
        return [reference, *descendants] if is_selected else descendants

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
                if any(source.covers(reference) for source in violation.rule.sources)
                else violation.rule.sources
            )
            if other in self._indexes.selection_index
        )

    def mod_conflicts(
        self, components: list[ComponentReference], violations: Iterable[RuleViolation]
    ) -> list[SelectionFix]:
        """Selected references of the incompatibilities whose sources cover these components.

        The mod itself is left out: its row already offers to unselect it.
        """
        return self._resolved(
            reference
            for violation in self._of_type(violations, IncompatibilityRule)
            if (sources := self._own_sources(violation.rule, components))
            for reference in (*sources, *violation.rule.targets)
            if reference in self._indexes.selection_index
            and not (reference.is_mod() and reference.covers(components[0]))
        )

    def answer_changes(
        self, fixes: Iterable[SelectionFix], violations: Iterable[RuleViolation]
    ) -> list[AnswerChange]:
        """Other answers to the prompts whose selected answer is to unselect.

        Answers named by one of the violated rules are left out.
        """
        named = {
            reference
            for violation in violations
            for reference in (*violation.rule.sources, *violation.rule.targets)
        }
        return [
            (reference, sibling)
            for reference, _ in fixes
            if reference.is_sub_option()
            for sibling in self._indexes.get_siblings(reference)
            if sibling not in named
        ]

    def whole_components(self, fixes: Iterable[SelectionFix]) -> list[SelectionFix]:
        """Fixes with each SUB answer replaced by its component.

        A prompt always keeps an answer: only the component can be unselected.
        """
        return self._resolved(
            reference.get_base_component_reference() if reference.is_sub_option() else reference
            for reference, _ in fixes
        )

    # ========================================
    # Helpers
    # ========================================

    @staticmethod
    def _own_sources(
        rule: IncompatibilityRule, components: list[ComponentReference]
    ) -> list[ComponentReference]:
        """Sources putting these components in conflict, empty when none covers them.

        The alternatives to a component in its group are not part of its conflict,
        unlike the other groups, which the conflict needs.
        """
        groups = rule.source_groups or (ComponentGroup(rule.sources, DependencyMode.ANY),)
        own_by_group = [
            [
                source
                for source in group.components
                if any(source.covers(component) for component in components)
            ]
            for group in groups
        ]
        if not any(own_by_group):
            return []
        return [
            source
            for group, own in zip(groups, own_by_group, strict=True)
            for source in own or group.components
        ]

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
