"""Dependency, incompatibility and order rules generated from the requirements of a TP2.

Every rule names mods by their normalized tp2 name. The components of a mod
that have the same requirement, with the same message, share a rule; the
requirements alike of the same components are then merged into one rule. A
FORBID_COMPONENT is an incompatibility, unless the maintainer listed it as an
installation order (see OrderForbids). The orders a component declares on
whole mods in its METADATA are order rules too. An optional dependency closing
a cycle between the components of the mod is left out: no order satisfies it.
So is one the maintainer excluded (see RuleExclusions).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
import logging
import re
from typing import Any

from constants import DEPENDENCY_RULES, INCOMPATIBILITY_RULES, ORDER_RULES, TP2_RULE_ORIGIN
from core.ComponentRequirement import (
    ComponentOrder,
    ComponentRequirement,
    ComponentTarget,
    RequirementKind,
    normalize_tp2_name,
)
from core.mod_definition.CatalogueComponents import CatalogueComponents
from core.mod_definition.ComponentCycles import ComponentCycles
from core.mod_definition.OrderForbids import OrderForbids
from core.mod_definition.RuleExclusions import RuleExclusions
from core.RuleExpression import (
    AND_DELIMITER,
    OR_DELIMITER,
    SIDE_DELIMITER,
    TP2_NAME_PATTERN,
    WHOLE_MOD,
    mod_notation,
)
from core.Rules import DependencyMode, OrderDirection, RuleSeverity
from core.tp2.Tp2Models import WeiDUTp2

logger = logging.getLogger(__name__)

# Component numbers a rule notation accepts
COMPONENT_NUMBER_PATTERN = re.compile(r"^\d+$")

# Severity of a rule by the kind of the requirement it comes from; an optional
# dependency only warns about the order of installation
REQUIREMENT_SEVERITIES = {
    RequirementKind.REQUIRED: RuleSeverity.ERROR,
    RequirementKind.FORBIDDEN: RuleSeverity.ERROR,
    RequirementKind.OPTIONAL: RuleSeverity.WARNING,
}

# A METADATA order is a recommendation of the author, not a requirement checked
# by the TP2, so breaking it is a warning
METADATA_ORDER_SEVERITY = RuleSeverity.WARNING
# Kind of the omissions of a METADATA order, beside those of the requirement kinds
METADATA_ORDER_KIND = "metadata_order"


@dataclass(frozen=True, slots=True)
class GeneratedRule:
    """A rule generated from the requirements of a TP2.

    Attributes:
        rule: Rule notation, "source(components):target(components)|..."
        severity: Severity of a violation
        translations: Message of the mod in each language, as (language code, text) pairs
        optional: Whether the dependency only adapts the source to its targets
        direction: Place of the source relative to its targets, for an order rule
        mode: How a dependency needs its targets, written only when all of them
    """

    rule: str
    severity: RuleSeverity
    translations: tuple[tuple[str, str], ...] = ()
    optional: bool = False
    direction: OrderDirection | None = None
    mode: DependencyMode = DependencyMode.ANY

    def to_definition(self) -> dict[str, Any]:
        """Return the rule as written in the rules section of a definition."""
        entry: dict[str, Any] = {"rule": self.rule, "severity": self.severity.value}
        if self.direction is not None:
            entry["direction"] = self.direction.value
        if self.mode == DependencyMode.ALL:
            entry["mode"] = self.mode.value
        if self.optional:
            entry["optional"] = True
        if self.translations:
            entry["translations"] = dict(self.translations)
        entry["origin"] = TP2_RULE_ORIGIN
        return entry


@dataclass(frozen=True, slots=True)
class RuleOmission:
    """Reference discarded while generating one component's TP2 requirement."""

    source: str
    kind: str
    target_mod: str
    target_component: str | None
    target_label: str | None
    reason: str
    action: str


@dataclass(frozen=True, slots=True)
class Tp2Rules:
    """Rules generated from the requirements of a TP2, by section of a definition."""

    dependencies: tuple[GeneratedRule, ...] = ()
    incompatibilities: tuple[GeneratedRule, ...] = ()
    order: tuple[GeneratedRule, ...] = ()
    omissions: tuple[RuleOmission, ...] = ()

    def sections(self) -> dict[str, list[dict[str, Any]]]:
        """Return the rules as written in each section of a definition, empty ones included."""
        return {
            DEPENDENCY_RULES: [rule.to_definition() for rule in self.dependencies],
            INCOMPATIBILITY_RULES: [rule.to_definition() for rule in self.incompatibilities],
            ORDER_RULES: [rule.to_definition() for rule in self.order],
        }


@dataclass(frozen=True, slots=True)
class _ResolvedRequirement:
    """A requirement of one component, its alternatives resolved against the catalogue."""

    component: str
    requirement: ComponentRequirement
    alternatives: tuple[ComponentTarget, ...]


@dataclass(frozen=True, slots=True)
class _SharedRequirement:
    """What the components sharing a rule require, in the same terms.

    Attributes:
        section: Section of the definition the rule goes to
    """

    kind: RequirementKind
    alternatives: tuple[ComponentTarget, ...]
    translations: tuple[tuple[str, str], ...]
    section: str

    @property
    def mergeable(self) -> bool:
        """Whether the targets can join those of other requirements of the same components.

        A rule side cannot mix "&" and "|": a dependency on one of several
        alternatives keeps its own rule.
        """
        return self.kind != RequirementKind.REQUIRED or len(self.alternatives) == 1


@dataclass(slots=True)
class _MergedRequirement:
    """Requirements alike of the same components, written as one rule.

    Attributes:
        requirement: First of the requirements, which gives the terms of the rule
        components: Components of the mod the rule applies to
        targets: Targets of every merged requirement, in order of first appearance
        merged: Whether several requirements were merged
    """

    requirement: _SharedRequirement
    components: tuple[str, ...]
    targets: list[ComponentTarget] = field(default_factory=list)
    merged: bool = False

    @property
    def needs_all_targets(self) -> bool:
        """Whether the rule is a dependency on each of its targets.

        A merged dependency needs each target its requirements named; merged
        forbidden targets are each incompatible, or each installed after.
        """
        return (
            self.merged
            and self.requirement.kind != RequirementKind.FORBIDDEN
            and len(self.targets) > 1
        )


class Tp2RuleBuilder:
    """Turns the requirements of the components of a TP2 into rules."""

    def __init__(
        self,
        catalogue: CatalogueComponents,
        labels_language: str,
        excluded_languages: set[str],
        order_forbids: OrderForbids | None = None,
        exclusions: RuleExclusions | None = None,
    ) -> None:
        """Initialize the builder.

        Args:
            catalogue: Catalogued mods, which resolve the labels of other mods
            labels_language: Language of the literal messages of a TP2 declaring no LANGUAGE
            excluded_languages: Languages of the TP2 a definition cannot hold
            order_forbids: FORBID_COMPONENT declarations that mean an installation order
            exclusions: Optional dependencies that give no rule
        """
        self._catalogue = catalogue
        self._labels_language = labels_language
        self._excluded_languages = excluded_languages
        self._order_forbids = order_forbids if order_forbids is not None else OrderForbids()
        self._exclusions = exclusions if exclusions is not None else RuleExclusions()
        self._omissions: list[RuleOmission] = []

    def build(self, tp2: WeiDUTp2, tp2_name: str) -> Tp2Rules:
        """Generate the rules of a parsed TP2.

        Args:
            tp2: Parsed TP2 whose components carry their requirements
            tp2_name: Mod the TP2 belongs to

        Returns:
            Rules in order of first appearance of their first requirement
        """
        self._omissions = []
        mod = normalize_tp2_name(tp2_name)
        if not TP2_NAME_PATTERN.match(mod):
            logger.warning(f"{tp2_name}: TP2 rules skipped, {mod!r} is not a mod identifier")
            return Tp2Rules()

        shared = self._share_requirements(tp2, mod)

        sections: dict[str, list[GeneratedRule]] = {
            DEPENDENCY_RULES: [],
            INCOMPATIBILITY_RULES: [],
            ORDER_RULES: [],
        }
        for merged in self._merge_requirements(shared):
            sections[merged.requirement.section].append(self._rule(mod, merged))
        sections[ORDER_RULES].extend(self._declared_order_rules(tp2, mod))

        logger.debug(
            f"{tp2_name}: {len(sections[DEPENDENCY_RULES])} dependency, "
            f"{len(sections[INCOMPATIBILITY_RULES])} incompatibility and "
            f"{len(sections[ORDER_RULES])} order rules from the TP2"
        )
        return Tp2Rules(
            dependencies=tuple(sections[DEPENDENCY_RULES]),
            incompatibilities=tuple(sections[INCOMPATIBILITY_RULES]),
            order=tuple(sections[ORDER_RULES]),
            omissions=tuple(self._omissions),
        )

    # ========================================
    # Requirements
    # ========================================

    def _share_requirements(
        self, tp2: WeiDUTp2, mod: str
    ) -> dict[_SharedRequirement, list[str]]:
        """Group the components of the mod by requirement, in order of first appearance."""
        resolved = self._without_exclusions(self._resolve_requirements(tp2, mod), mod)

        shared: dict[_SharedRequirement, list[str]] = {}
        for entry in self._without_optional_cycles(resolved, mod):
            requirement = entry.requirement
            key = _SharedRequirement(
                requirement.kind,
                entry.alternatives,
                self._translations(requirement),
                self._section(requirement.kind, mod, entry.component, entry.alternatives),
            )
            components = shared.setdefault(key, [])
            if entry.component not in components:
                components.append(entry.component)

        return shared

    def _resolve_requirements(self, tp2: WeiDUTp2, mod: str) -> list[_ResolvedRequirement]:
        """Resolve the requirements of the numbered components that keep an alternative."""
        installable = tp2.installable_components()
        own_components = {component.designated for component in installable}

        resolved: list[_ResolvedRequirement] = []
        for component in installable:
            location = f"{mod}:{component.designated}"
            if not COMPONENT_NUMBER_PATTERN.match(component.designated):
                if component.requirements:
                    logger.warning(
                        f"{location}: Requirements of a component without number skipped"
                    )
                continue

            for requirement in component.requirements:
                alternatives = self._resolve_alternatives(
                    requirement, location, mod, own_components
                )
                if alternatives:
                    resolved.append(
                        _ResolvedRequirement(component.designated, requirement, alternatives)
                    )

        return resolved

    def _without_exclusions(
        self, resolved: list[_ResolvedRequirement], mod: str
    ) -> list[_ResolvedRequirement]:
        """Remove the optional targets the maintainer excluded."""
        return self._without_optional_targets(
            resolved,
            mod,
            "excluded_by_maintainer",
            lambda component, target: self._exclusions.excludes(mod, component, target),
        )

    def _without_optional_cycles(
        self, resolved: list[_ResolvedRequirement], mod: str
    ) -> list[_ResolvedRequirement]:
        """Remove the optional targets closing a cycle between the components of the mod.

        Components adapting to each other cannot all be installed after the others.
        Required dependencies are kept whatever the cycle: the TP2 checks them.
        """
        cycles = ComponentCycles(
            (entry.component, target.component)
            for entry in resolved
            if entry.requirement.kind != RequirementKind.FORBIDDEN
            for target in entry.alternatives
            if target.tp2 == mod and target.component is not None
        )

        return self._without_optional_targets(
            resolved,
            mod,
            "internal_cycle",
            lambda component, target: (
                target.tp2 == mod
                and target.component is not None
                and cycles.closes_cycle(component, target.component)
            ),
        )

    def _without_optional_targets(
        self,
        resolved: list[_ResolvedRequirement],
        mod: str,
        reason: str,
        is_removed: Callable[[str, ComponentTarget], bool],
    ) -> list[_ResolvedRequirement]:
        """Remove and report some targets of the optional requirements.

        Args:
            resolved: Requirements of the mod; the ones not optional are kept as they are
            mod: Mod the requirements belong to
            reason: Reason written in the report
            is_removed: Whether a component loses a target
        """
        kept: list[_ResolvedRequirement] = []
        for entry in resolved:
            if entry.requirement.kind != RequirementKind.OPTIONAL:
                kept.append(entry)
                continue

            removed = [
                target for target in entry.alternatives if is_removed(entry.component, target)
            ]
            alternatives = tuple(
                target for target in entry.alternatives if target not in removed
            )
            if alternatives:
                kept.append(replace(entry, alternatives=alternatives))

            action = "reference_removed" if alternatives else "rule_ignored"
            for target in removed:
                self._omit(
                    entry.requirement, f"{mod}:{entry.component}", target, reason, action
                )

        return kept

    def _declared_order_rules(self, tp2: WeiDUTp2, mod: str) -> list[GeneratedRule]:
        """Write the order rules of the METADATA orders, one per order shared by components."""
        shared: dict[tuple[OrderDirection, tuple[str, ...]], list[str]] = {}
        for component in tp2.installable_components():
            location = f"{mod}:{component.designated}"
            if not COMPONENT_NUMBER_PATTERN.match(component.designated):
                if component.orders:
                    logger.warning(
                        f"{location}: METADATA orders of a component without number skipped"
                    )
                continue

            for order in component.orders:
                mods = self._resolve_order_mods(order, location, mod)
                if not mods:
                    continue
                components = shared.setdefault((order.position, mods), [])
                if component.designated not in components:
                    components.append(component.designated)

        return [
            GeneratedRule(
                rule=f"{mod_notation(mod)}({','.join(components)}){SIDE_DELIMITER}"
                + OR_DELIMITER.join(f"{mod_notation(target)}({WHOLE_MOD})" for target in mods),
                severity=METADATA_ORDER_SEVERITY,
                direction=position,
            )
            for (position, mods), components in shared.items()
        ]

    def _resolve_order_mods(
        self, order: ComponentOrder, location: str, mod: str
    ) -> tuple[str, ...]:
        """Return the catalogued mods of an order, reporting the others.

        An order on a mod BWS-NG does not support constrains nothing
        installable; the mod itself is not a target.
        """
        mods: list[str] = []
        discarded: list[tuple[str, str]] = []
        for name in order.mods:
            target = normalize_tp2_name(name)
            if target == mod or target in mods:
                continue
            if not TP2_NAME_PATTERN.match(target):
                discarded.append((name, "invalid_reference"))
            elif not self._catalogue.has_mod(target):
                discarded.append((target, "mod_not_catalogued"))
            else:
                mods.append(target)

        action = "reference_removed" if mods else "rule_ignored"
        for target, reason in discarded:
            self._record(
                RuleOmission(location, METADATA_ORDER_KIND, target, None, None, reason, action)
            )

        return tuple(mods)

    @staticmethod
    def _merge_requirements(
        shared: dict[_SharedRequirement, list[str]],
    ) -> list[_MergedRequirement]:
        """Merge the requirements of the same components that have the same kind and message."""
        merged_requirements: dict[object, _MergedRequirement] = {}
        for requirement, components in shared.items():
            sources = tuple(components)
            key: object = (
                (sources, requirement.kind, requirement.section, requirement.translations)
                if requirement.mergeable
                else (sources, requirement)
            )

            merged = merged_requirements.get(key)
            if merged is None:
                merged_requirements[key] = _MergedRequirement(
                    requirement, sources, list(requirement.alternatives)
                )
                continue

            merged.merged = True
            merged.targets.extend(
                target for target in requirement.alternatives if target not in merged.targets
            )

        return list(merged_requirements.values())

    def _section(
        self,
        kind: RequirementKind,
        mod: str,
        component: str,
        alternatives: tuple[ComponentTarget, ...],
    ) -> str:
        """Return the section of the rule of a requirement.

        A forbidden target listed as an installation order only asks for the
        component to be installed before it.
        """
        if kind != RequirementKind.FORBIDDEN:
            return DEPENDENCY_RULES

        if all(
            self._order_forbids.means_order(mod, component, target) for target in alternatives
        ):
            return ORDER_RULES
        return INCOMPATIBILITY_RULES

    def _resolve_alternatives(
        self,
        requirement: ComponentRequirement,
        location: str,
        mod: str,
        own_components: set[str],
    ) -> tuple[ComponentTarget, ...]:
        """Resolve against the completed catalogue and remove obsolete references.

        A required mod that is not catalogued is kept: its dormant rule blocks
        the component until the mod is supported. Every other unresolved
        alternative is removed and reported; a requirement left without any is
        omitted, which the report marks for a fix of the mod itself.
        Standalone parsing can resolve its own numbered components without a catalogue.
        """
        alternatives: list[ComponentTarget] = []
        discarded: list[tuple[ComponentTarget, str]] = []
        for target in requirement.alternatives:
            if target.tp2 != mod and not self._catalogue.has_mod(target.tp2):
                resolved, reason = self._dormant_target(requirement.kind, target)
                if resolved is not None:
                    self._omit(requirement, location, target, reason, "kept_dormant")
            else:
                resolved, reason = self._catalogued_target(target, mod, own_components)

            if resolved is None:
                discarded.append((target, reason))
                continue
            alternatives.append(resolved)

        action = "reference_removed" if alternatives else "rule_ignored"
        for target, reason in discarded:
            self._omit(requirement, location, target, reason, action)

        return tuple(alternatives)

    @staticmethod
    def _dormant_target(
        kind: RequirementKind, target: ComponentTarget
    ) -> tuple[ComponentTarget | None, str]:
        """Return the target of a mod not catalogued that a required rule keeps.

        Its label cannot be resolved yet, so the whole mod is required until a
        synchronization of that mod gives the number. Incompatibilities, orders
        and optional dependencies on such a mod constrain nothing installable.
        """
        reason = "mod_not_catalogued"
        if kind != RequirementKind.REQUIRED:
            return None, reason

        component = target.component or WHOLE_MOD
        if not TP2_NAME_PATTERN.match(target.tp2) or not (
            component == WHOLE_MOD or COMPONENT_NUMBER_PATTERN.match(component)
        ):
            return None, "invalid_reference"
        return ComponentTarget(tp2=target.tp2, component=component), reason

    def _catalogued_target(
        self, target: ComponentTarget, mod: str, own_components: set[str]
    ) -> tuple[ComponentTarget | None, str]:
        """Return the target named by its number, None with the reason it does not exist."""
        component = target.component
        if component is None:
            component = self._catalogue.component_of_label(target.tp2, target.label or "")
            if component is None:
                return None, "label_not_catalogued"

        if not TP2_NAME_PATTERN.match(target.tp2) or not COMPONENT_NUMBER_PATTERN.match(
            component
        ):
            return None, "invalid_reference"

        exists = (
            component in own_components
            if target.tp2 == mod and not self._catalogue.has_mod(mod)
            else self._catalogue.has_component(target.tp2, component)
        )
        if not exists:
            return None, "component_not_catalogued"
        return ComponentTarget(tp2=target.tp2, component=component), ""

    def _omit(
        self,
        requirement: ComponentRequirement,
        location: str,
        target: ComponentTarget,
        reason: str,
        action: str = "reference_removed",
    ) -> None:
        """Record why a reference was kept dormant, or discarded with its requirement or not."""
        self._record(
            RuleOmission(
                location,
                requirement.kind.name.lower(),
                target.tp2,
                target.component,
                target.label,
                reason,
                action,
            )
        )

    def _record(self, omission: RuleOmission) -> None:
        """Keep an omission for the report and log it."""
        self._omissions.append(omission)
        target = omission.target_component or omission.target_label or WHOLE_MOD
        logger.warning(
            f"{omission.source}: {omission.action}: {omission.target_mod}({target}), "
            f"{omission.reason}"
        )

    def _translations(self, requirement: ComponentRequirement) -> tuple[tuple[str, str], ...]:
        """Return the message of a requirement in each language a definition can hold.

        A TP2 declaring no LANGUAGE gives no translated message: its literal
        message is taken in the language of its literal labels.
        """
        if not requirement.messages and requirement.text:
            return ((self._labels_language, requirement.text),)

        return tuple(
            (code, text)
            for code, text in requirement.messages
            if code not in self._excluded_languages
        )

    # ========================================
    # Rule notation
    # ========================================

    @staticmethod
    def _rule(mod: str, merged: _MergedRequirement) -> GeneratedRule:
        """Write the rule of merged requirements.

        A dependency on all its targets is written "a(1,2)&b(3)" in mode
        "all", which needs each component of each mod.
        """
        targets_by_mod: dict[str, list[str]] = {}
        for target in merged.targets:
            targets_by_mod.setdefault(target.tp2, []).append(target.component or "")

        needs_all = merged.needs_all_targets
        # A dependency on all its targets joins them with "&", the other rules with "|"
        separator = AND_DELIMITER if needs_all else OR_DELIMITER
        targets = separator.join(
            f"{mod_notation(target_mod)}({WHOLE_MOD if WHOLE_MOD in numbers else ','.join(numbers)})"
            for target_mod, numbers in targets_by_mod.items()
        )

        requirement = merged.requirement
        return GeneratedRule(
            rule=f"{mod_notation(mod)}({','.join(merged.components)}){SIDE_DELIMITER}{targets}",
            severity=REQUIREMENT_SEVERITIES[requirement.kind],
            translations=requirement.translations,
            optional=requirement.kind == RequirementKind.OPTIONAL,
            direction=OrderDirection.BEFORE if requirement.section == ORDER_RULES else None,
            mode=DependencyMode.ALL if needs_all else DependencyMode.ANY,
        )
