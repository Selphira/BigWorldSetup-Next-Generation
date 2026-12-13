from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum
from typing import ClassVar

from core.ComponentReference import ComponentReference
from core.SelectionContext import Selection
from core.TranslationManager import tr

# Marks of the targets of an optional dependency
SELECTED_TARGET_MARK = "✓"
ABSENT_TARGET_MARK = "○"
TARGET_LINE_SEPARATOR = "\n"


class RuleSeverity(Enum):
    """Severity level for rule violations."""

    ERROR = "error"
    WARNING = "warning"


class DependencyMode(Enum):
    """How multiple dependencies should be satisfied."""

    ANY = "any"  # At least one target must be present
    ALL = "all"  # All targets must be present


class OrderDirection(Enum):
    """Place of the sources of an order relative to its targets."""

    BEFORE = "before"  # Source must be installed BEFORE targets
    AFTER = "after"  # Source must be installed AFTER targets


@dataclass(frozen=True, slots=True)
class ComponentGroup:
    """Group of components with an operator."""

    components: tuple[ComponentReference, ...]
    operator: DependencyMode = DependencyMode.ANY

    def matches(self, selected_set: Selection) -> bool:
        """Check if this group is satisfied by the selection."""
        if self.operator == DependencyMode.ANY:
            # At least one component must be selected
            return any(comp.is_selected_in(selected_set) for comp in self.components)
        # All components must be selected
        return all(comp.is_selected_in(selected_set) for comp in self.components)

    def get_matched_components(self, selected_set: Selection) -> list[ComponentReference]:
        """Get components from this group that are selected."""
        return [comp for comp in self.components if comp.is_selected_in(selected_set)]

    def get_missing_components(self, selected_set: Selection) -> list[ComponentReference]:
        """Get components from this group that are NOT selected."""
        return [comp for comp in self.components if not comp.is_selected_in(selected_set)]


# A condition is an AND of component groups: no group is always met, an empty ANY group never.
Condition = tuple[ComponentGroup, ...]


def condition_matches(condition: Condition, selected_set: Selection) -> bool:
    """Check if every group of the condition is satisfied."""
    return all(group.matches(selected_set) for group in condition)


def condition_missing(
    condition: Condition, selected_set: Selection
) -> list[ComponentReference]:
    """Components missing from the unsatisfied groups."""
    return [
        comp
        for group in condition
        if not group.matches(selected_set)
        for comp in group.get_missing_components(selected_set)
    ]


def condition_matched(
    condition: Condition, selected_set: Selection
) -> list[ComponentReference]:
    """Components selected in the satisfied groups."""
    return [
        comp
        for group in condition
        if group.matches(selected_set)
        for comp in group.get_matched_components(selected_set)
    ]


@dataclass(frozen=True, slots=True, kw_only=True)
class Rule:
    # Kind of the rule, naming it in the texts of the interface
    kind: ClassVar[str]

    sources: tuple[ComponentReference, ...]
    targets: tuple[ComponentReference, ...]
    severity: RuleSeverity = RuleSeverity.ERROR
    description: str = ""
    source_url: str | None = None


@dataclass(frozen=True, slots=True)
class DependencyRule(Rule):
    """Dependency of sources on targets."""

    kind: ClassVar[str] = "dependency"

    dependency_mode: DependencyMode = DependencyMode.ANY
    implicit_order: bool = True
    source_groups: tuple[ComponentGroup, ...] | None = None
    target_groups: tuple[ComponentGroup, ...] | None = None

    def uses_groups(self) -> bool:
        return bool(self.source_groups or self.target_groups)

    def target_condition(self) -> Condition:
        """Groups of targets to satisfy, the targets forming one group of the rule's mode."""
        return self.target_groups or (ComponentGroup(self.targets, self.dependency_mode),)


@dataclass(frozen=True, slots=True)
class OptionalDependencyRule(DependencyRule):
    """Dependency stating only that the sources adapt to the targets when they are present.

    An absent target is normal, but a selected one must come first.
    """


@dataclass(frozen=True, slots=True)
class IncompatibilityRule(Rule):
    kind: ClassVar[str] = "incompatibility"

    source_groups: tuple[ComponentGroup, ...] | None = None
    target_groups: tuple[ComponentGroup, ...] | None = None

    def uses_groups(self) -> bool:
        return bool(self.source_groups or self.target_groups)

    def target_condition(self) -> Condition:
        """Groups of conflicting targets, the targets forming one ANY group."""
        return self.target_groups or (ComponentGroup(self.targets, DependencyMode.ANY),)


@dataclass(frozen=True, slots=True)
class OrderRule(Rule):
    """Explicit order rule with direction."""

    kind: ClassVar[str] = "order"

    order_direction: OrderDirection = OrderDirection.BEFORE


def without_self_targets(rule: Rule) -> list[Rule]:
    """Split a dependency or incompatibility so that no source is among its own targets.

    A component listed on both sides, such as a TP2 component testing itself with
    MOD_IS_INSTALLED, gets a rule of its own without itself; the other sources keep
    the rule. Whole-mod sources are left as they are.
    """
    if not isinstance(rule, DependencyRule | IncompatibilityRule):
        return [rule]
    named = [source for source in rule.sources if source in rule.targets]
    if not named:
        return [rule]

    others = tuple(source for source in rule.sources if source not in named)
    rules: list[Rule] = [replace(rule, sources=others)] if others else []
    for source in named:
        groups = _groups_held_to(rule, source)
        if groups:
            rules.append(_with_target_groups(rule, source, groups))
    return rules


def _groups_held_to(
    rule: DependencyRule | IncompatibilityRule, source: ComponentReference
) -> Condition:
    """Target groups of a rule for one of its sources, empty when nothing is left to check.

    A dependency is met by its source: an ANY group naming it is dropped, an ALL group
    loses it. An incompatibility never conflicts with its source: a group it empties
    can no longer be met, so the rule is dropped.
    """
    is_dependency = isinstance(rule, DependencyRule)
    groups = []
    for group in rule.target_condition():
        if (
            is_dependency
            and group.operator == DependencyMode.ANY
            and source in group.components
        ):
            continue
        targets = tuple(target for target in group.components if target != source)
        if targets:
            groups.append(ComponentGroup(targets, group.operator))
        elif not is_dependency:
            return ()
    return tuple(groups)


def _with_target_groups(
    rule: DependencyRule | IncompatibilityRule, source: ComponentReference, groups: Condition
) -> Rule:
    """Copy of a rule for one source, with its target groups replaced.

    A single group of a rule written without groups stays written without groups.
    """
    targets = tuple(dict.fromkeys(target for group in groups for target in group.components))
    if rule.target_groups is None and len(groups) == 1:
        return replace(rule, sources=(source,), targets=targets)
    return replace(rule, sources=(source,), targets=targets, target_groups=groups)


@dataclass(frozen=True, slots=True)
class RuleViolation:
    """Detected rule violation.

    Attributes:
        rule: The violated rule
        affected_components: Components involved in violation
    """

    rule: Rule
    affected_components: tuple[ComponentReference, ...]

    def get_message(
        self,
        for_reference: ComponentReference,
        selected_set: set[ComponentReference],
        multiline: bool = False,
    ) -> str:
        """Get formatted message adapted to the given reference context.

        Args:
            for_reference: The reference from which we're viewing the violation
            selected_set: Current set of selected components (for accurate state)
            multiline: List the target groups of an optional dependency one per line

        Returns:
            Formatted message string
        """

        if isinstance(self.rule, OptionalDependencyRule):
            return self._format_optional_dependency_message(selected_set, multiline)
        if isinstance(self.rule, DependencyRule):
            message = self._format_dependency_message(for_reference, selected_set)
        elif isinstance(self.rule, IncompatibilityRule):
            message = self._format_incompatibility_message(for_reference, selected_set)
        else:
            message = "Unknown violation"

        if self.rule.description:
            message += f"\n{self.rule.description}"

        return message

    def is_broad_rule(self) -> bool:
        """True if the rule targets a whole mod rather than specific components."""
        return any(ref.is_mod() for ref in (*self.rule.sources, *self.rule.targets))

    def _missing_expression(self) -> str:
        """Format the unsatisfied part of an AND of component groups."""
        missing = set(self.affected_components[1:])
        return self._targets_expression(lambda ref: str(ref) if ref in missing else None)

    def _targets_expression(
        self, term: Callable[[ComponentReference], str | None], separator: str = " ∧ "
    ) -> str:
        """Format the AND of the target groups, a target without term being left out."""
        expressions = []
        for group in self.rule.target_condition():
            terms = [text for ref in group.components if (text := term(ref)) is not None]
            if not terms:
                continue
            operator = " ∨ " if group.operator == DependencyMode.ANY else " ∧ "
            expression = operator.join(terms)
            expressions.append(f"({expression})" if len(terms) > 1 else expression)
        return separator.join(expressions)

    def _format_dependency_message(
        self, for_reference: ComponentReference, selected_set: set[ComponentReference]
    ) -> str:
        """Format dependency violation message with current selection state."""
        is_source = any(for_reference.matches(source) for source in self.rule.sources)
        missing: list[ComponentReference] = []

        if is_source:
            missing = list(self.affected_components[1:])
            if missing:
                missing_str = self._missing_expression()
                return tr("rule.message_dependency_missing", missing=missing_str)
            return tr("rule.message_dependency_all_satisfied")
        for source in self.rule.sources:
            if source.is_selected_in(selected_set):
                missing.append(source)
        sources_str = ", ".join(str(s) for s in missing)
        return tr("rule.message_dependency_required_by", sources=sources_str)

    def _format_optional_dependency_message(
        self, selected_set: set[ComponentReference], multiline: bool
    ) -> str:
        """Targets the source adapts to, each marked with its selection state.

        On several lines, each group starts its own line: the targets of a group stay
        together.
        """
        targets = self._targets_expression(
            lambda ref: (
                SELECTED_TARGET_MARK if ref.is_selected_in(selected_set) else ABSENT_TARGET_MARK
            )
            + f" {ref}",
            TARGET_LINE_SEPARATOR if multiline else " ∧ ",
        )
        if multiline:
            targets = TARGET_LINE_SEPARATOR + targets
        return tr("rule.message_optional_dependency", targets=targets)

    def _format_incompatibility_message(
        self, for_reference: ComponentReference, selected_set: set[ComponentReference]
    ) -> str:
        """Format incompatibility violation message with current selection state."""
        if any(for_reference.matches(source) for source in self.rule.sources):
            conflicts = [ref for ref in self.rule.targets if ref.is_selected_in(selected_set)]
        else:
            conflicts = [ref for ref in self.rule.sources if ref.is_selected_in(selected_set)]

        if not conflicts:
            return tr("rule.message_incompatibility_resolved")

        conflict_names = ", ".join(str(ref) for ref in conflicts)
        return tr("rule.message_incompatibility", conflict_names=conflict_names)

    @property
    def severity(self) -> RuleSeverity:
        """Get severity from rule."""
        return self.rule.severity

    @property
    def is_error(self) -> bool:
        """Check if this is an error-level violation."""
        return self.severity == RuleSeverity.ERROR

    @property
    def is_warning(self) -> bool:
        """Check if this is a warning-level violation."""
        return self.severity == RuleSeverity.WARNING


def distinct_violations(
    violations: list[RuleViolation], reference: ComponentReference
) -> list[RuleViolation]:
    """One violation per rule, then per pair of sides whatever their direction.

    Of two rules between the same sides, the one whose sources hold the reference is kept.
    """
    by_sides: dict[tuple, RuleViolation] = {}
    for violation in {violation.rule: violation for violation in violations}.values():
        sources = tuple(sorted(violation.rule.sources, key=str))
        targets = tuple(sorted(violation.rule.targets, key=str))
        key = tuple(sorted((sources, targets), key=str))

        kept = by_sides.get(key)
        if kept is None or (
            reference in violation.rule.sources and reference not in kept.rule.sources
        ):
            by_sides[key] = violation

    return list(by_sides.values())
