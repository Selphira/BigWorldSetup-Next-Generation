from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, ClassVar

from core.ComponentReference import ComponentReference
from core.SelectionContext import Selection
from core.TranslationManager import tr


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


@dataclass(frozen=True, slots=True)
class Rule:
    # Kind of the rule, naming it in the texts of the interface
    kind: ClassVar[str]

    severity: RuleSeverity
    sources: tuple[ComponentReference, ...]
    targets: tuple[ComponentReference, ...]
    description: str = ""
    source_url: str | None = None

    @staticmethod
    def _parse_component_refs(data: Any) -> tuple[ComponentReference, ...]:
        if not isinstance(data, list):
            data = [data]

        if not data:
            raise ValueError("Component reference list cannot be empty")

        return tuple(ComponentReference.from_string(item) for item in data)

    @classmethod
    def _parse_groups(cls, data: list) -> tuple[ComponentGroup, ...]:
        if not isinstance(data, list) or not data:
            raise ValueError("Component groups must be a non-empty list")

        groups: list[ComponentGroup] = []

        for idx, item in enumerate(data):
            if isinstance(item, dict):
                components = item.get("components", [])
                operator = DependencyMode(item.get("operator", "any"))
            elif isinstance(item, list):
                components = item
                operator = DependencyMode.ANY
            else:
                raise ValueError(f"Group {idx} must be list or dict")

            if not components:
                raise ValueError(f"Group {idx} must not be empty")

            groups.append(
                ComponentGroup(
                    components=cls._parse_component_refs(components),
                    operator=operator,
                )
            )

        return tuple(groups)

    @classmethod
    def _parse_side(
        cls, data: dict, name: str
    ) -> tuple[
        tuple[ComponentReference, ...],
        tuple[ComponentGroup, ...] | None,
    ]:
        std = data.get(name)
        groups = data.get(f"{name}_groups")

        if groups:
            parsed_groups = cls._parse_groups(groups)
            flat = tuple(c for g in parsed_groups for c in g.components)
            return flat, parsed_groups

        return cls._parse_component_refs(std), None


@dataclass(frozen=True, slots=True)
class DependencyRule(Rule):
    """Dependency of sources on targets.

    An optional dependency only states that the sources adapt to the targets when they
    are present: an absent target is normal, but a selected one must come first.
    """

    kind: ClassVar[str] = "dependency"

    dependency_mode: DependencyMode = DependencyMode.ANY
    implicit_order: bool = True
    optional: bool = False
    source_groups: tuple[ComponentGroup, ...] | None = None
    target_groups: tuple[ComponentGroup, ...] | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DependencyRule":
        sources, source_groups = cls._parse_side(data, "source")
        targets, target_groups = cls._parse_side(data, "target")

        return cls(
            severity=RuleSeverity(data.get("severity", "error")),
            sources=sources,
            targets=targets,
            dependency_mode=DependencyMode(data.get("mode", "any")),
            implicit_order=data.get("implicit_order", True),
            optional=data.get("optional", False),
            description=data.get("description", ""),
            source_url=data.get("source_url"),
            source_groups=source_groups,
            target_groups=target_groups,
        )

    def uses_groups(self) -> bool:
        return bool(self.source_groups or self.target_groups)

    def target_condition(self) -> Condition:
        """Groups of targets to satisfy, the targets forming one group of the rule's mode."""
        return self.target_groups or (ComponentGroup(self.targets, self.dependency_mode),)


@dataclass(frozen=True, slots=True)
class IncompatibilityRule(Rule):
    kind: ClassVar[str] = "incompatibility"

    source_groups: tuple[ComponentGroup, ...] | None = None
    target_groups: tuple[ComponentGroup, ...] | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "IncompatibilityRule":
        sources, source_groups = cls._parse_side(data, "source")
        targets, target_groups = cls._parse_side(data, "target")

        return cls(
            severity=RuleSeverity(data.get("severity", "error")),
            sources=sources,
            targets=targets,
            description=data.get("description", ""),
            source_url=data.get("source_url"),
            source_groups=source_groups,
            target_groups=target_groups,
        )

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

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OrderRule":
        """Create OrderRule from dictionary.

        Raises ValueError if required fields are missing or invalid.
        """
        sources, _ = cls._parse_side(data, "source")
        targets, _ = cls._parse_side(data, "target")

        return cls(
            severity=RuleSeverity(data.get("severity", "error")),
            sources=sources,
            targets=targets,
            order_direction=OrderDirection(data.get("direction", "before")),
            description=data.get("description", ""),
            source_url=data.get("source_url"),
        )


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
        self, for_reference: ComponentReference, selected_set: set[ComponentReference]
    ) -> str:
        """Get formatted message adapted to the given reference context.

        Args:
            for_reference: The reference from which we're viewing the violation
            selected_set: Current set of selected components (for accurate state)

        Returns:
            Formatted message string
        """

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
        expressions = []
        for group in self.rule.target_condition():
            terms = [str(ref) for ref in group.components if ref in missing]
            if not terms:
                continue
            operator = " ∨ " if group.operator == DependencyMode.ANY else " ∧ "
            expression = operator.join(terms)
            expressions.append(f"({expression})" if len(terms) > 1 else expression)
        return " ∧ ".join(expressions)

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
