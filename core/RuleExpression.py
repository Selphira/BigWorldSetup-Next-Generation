"""Compact rule notation of the rule files and mod definitions.

A rule is written "ModA(1,2)&ModB(3):ModC(-)": each side lists the components
of one or several mods, "-" standing for the whole mod. A mod whose name holds
a character of the notation is written between double quotes:
'"Discard Armor & Book Casting"(0):EET(0)'. Expanding a rule turns its sides
into the sources and targets, with their groups, of the rules it creates.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from constants import DEPENDENCY_RULES, INCOMPATIBILITY_RULES, ORDER_RULES
from core.ComponentReference import ComponentReference
from core.Rules import (
    ComponentGroup,
    DependencyMode,
    DependencyRule,
    IncompatibilityRule,
    OptionalDependencyRule,
    OrderDirection,
    OrderRule,
    Rule,
    RuleSeverity,
)

# Name of a tp2 a rule can reference: a Windows file name, without "%" and "~"
# that WeiDU reads as a variable and a string delimiter, nor surrounding spaces
TP2_NAME_PATTERN = re.compile(r'^(?=\S)[^<>:"/\\|?*%~\x00-\x1f]+(?<=\S)$')

# Quote of a mod name holding a character of the notation
MOD_NAME_QUOTE = '"'
NOTATION_CHARACTERS = frozenset("&|:()")

AND_DELIMITER = "&"
OR_DELIMITER = "|"
SIDE_DELIMITER = ":"
WHOLE_MOD = "-"

# Components of a side of a rule, with their groups when they do not form a single group
RuleSide = tuple[tuple[ComponentReference, ...], tuple[ComponentGroup, ...] | None]


def mod_notation(mod_id: str) -> str:
    """Write a mod name in a rule, between quotes when it holds a character of the notation."""
    if NOTATION_CHARACTERS.isdisjoint(mod_id):
        return mod_id
    return f"{MOD_NAME_QUOTE}{mod_id}{MOD_NAME_QUOTE}"


def split_unquoted(text: str, delimiter: str) -> list[str]:
    """Split a notation on a delimiter, leaving the quoted mod names whole."""
    parts = [""]
    quoted = False
    for character in text:
        if character == MOD_NAME_QUOTE:
            quoted = not quoted
        if character == delimiter and not quoted:
            parts.append("")
        else:
            parts[-1] += character
    return parts


@dataclass(frozen=True, slots=True)
class ComponentSet:
    """A set of components from a single mod."""

    mod_id: str
    component_keys: tuple[str, ...] | None

    def to_notation(self) -> str:
        """Write the set as it is parsed."""
        components = WHOLE_MOD if self.component_keys is None else ",".join(self.component_keys)
        return f"{mod_notation(self.mod_id)}({components})"

    def get_references(self) -> tuple[ComponentReference, ...]:
        """Convert to ComponentReferences."""
        if self.component_keys is None:
            return (ComponentReference(self.mod_id, "*"),)
        return tuple(ComponentReference(self.mod_id, key) for key in self.component_keys)

    @classmethod
    def parse(cls, text: str) -> ComponentSet:
        """Parse 'ModID(1,2,...)', 'ModID(-)' or '"Mod ID"(1,2,...)'.

        Raises:
            ValueError: The text names no mod followed by its components
        """
        text = text.strip()

        if text.startswith(MOD_NAME_QUOTE):
            mod_id, _, components_str = text[1:].partition(MOD_NAME_QUOTE)
            components_str = components_str.strip()
            if not components_str.startswith("("):
                raise ValueError(f"Quoted mod without components: '{text}'")
            components_str = components_str[1:]
        else:
            mod_id, components_str = text.split("(", 1)
            mod_id = mod_id.strip()
        components_str = components_str.rstrip(")").strip()

        if components_str == WHOLE_MOD:
            return cls(mod_id=mod_id, component_keys=None)

        comp_keys = tuple(c.strip() for c in components_str.split(",") if c.strip())

        return cls(mod_id=mod_id, component_keys=comp_keys)


@dataclass(frozen=True, slots=True)
class SideExpression:
    """A side expression like 'ModA(1,2)&ModB(3)' or 'ModC(-)|ModD(5,6)'.

    Attributes:
        component_sets: Components of each mod of the side
        operator: How the side needs its mods: all of them for "&", any for "|"
    """

    component_sets: tuple[ComponentSet, ...]
    operator: DependencyMode

    def to_notation(self) -> str:
        """Write the side as it is parsed."""
        delimiter = AND_DELIMITER if self.operator == DependencyMode.ALL else OR_DELIMITER
        return delimiter.join(
            component_set.to_notation() for component_set in self.component_sets
        )

    def to_rule_side(self, set_operator: DependencyMode = DependencyMode.ANY) -> RuleSide:
        """Return the components of the side, with their groups when it needs some.

        An "&" side has one group per mod, whose components are required as
        `set_operator` says; an "|" side of several mods has a single ANY group.

        Args:
            set_operator: How the components of each mod of an "&" side are required

        Raises:
            ValueError: The side names no mod, or a mod without components
        """
        references = self.get_all_references()
        if not references or any(
            not component_set.mod_id or component_set.component_keys == ()
            for component_set in self.component_sets
        ):
            raise ValueError("Rule side without components")

        if self.operator == DependencyMode.ALL:
            groups = tuple(
                ComponentGroup(component_set.get_references(), set_operator)
                for component_set in self.component_sets
            )
            return references, groups

        if len(self.component_sets) > 1:
            return references, (ComponentGroup(references, DependencyMode.ANY),)

        return references, None

    def get_all_references(self) -> tuple[ComponentReference, ...]:
        """Get all component references in this expression."""
        all_refs = []
        for comp_set in self.component_sets:
            all_refs.extend(comp_set.get_references())
        return tuple(all_refs)

    @classmethod
    def parse(cls, text: str) -> SideExpression:
        """Parse a side expression like 'ModA(1,2)&ModB(3)' or 'ModC(-)|ModD(5,6)'."""
        text = text.strip()

        and_parts = split_unquoted(text, AND_DELIMITER)
        or_parts = split_unquoted(text, OR_DELIMITER)

        if len(and_parts) > 1 and len(or_parts) > 1:
            raise ValueError(f"Cannot mix & and | in same side: '{text}'")

        if len(and_parts) > 1:
            operator, parts = DependencyMode.ALL, and_parts
        else:
            operator, parts = DependencyMode.ANY, or_parts

        component_sets = []
        for part in parts:
            part = part.strip()
            if part:
                component_sets.append(ComponentSet.parse(part))

        return cls(component_sets=tuple(component_sets), operator=operator)


@dataclass(frozen=True, slots=True)
class RuleExpression:
    """Parsed compact rule notation."""

    sides: tuple[SideExpression, ...]

    @classmethod
    def parse(cls, compact_str: str) -> RuleExpression:
        """Parse rule expression."""
        sides = tuple(
            SideExpression.parse(side.strip())
            for side in split_unquoted(compact_str, SIDE_DELIMITER)
            if side.strip()
        )

        if len(sides) < 2:
            raise ValueError("Need at least 2 sides (source:target)")

        return cls(sides=sides)

    def to_notation(self) -> str:
        """Write the rule as it is parsed."""
        return SIDE_DELIMITER.join(side.to_notation() for side in self.sides)

    def to_rules(self, rule_type: str, fields: dict[str, Any], description: str) -> list[Rule]:
        """Create the rules of a section of rules (DEPENDENCY_RULES, INCOMPATIBILITY_RULES, ORDER_RULES).

        A dependency or order gives one rule; an incompatibility gives one rule
        per ordered pair of sides. The mode of a dependency also applies to the
        components of each mod of an "&" target side: "a(1,2)&b(3)" in mode
        "all" needs a(1), a(2) and b(3).

        Args:
            rule_type: Section of rules the entry belongs to
            fields: Entry of the rule, besides its notation
            description: Description of the rule in the current language

        Raises:
            ValueError: A dependency or order rule has more than 2 sides, or a field is invalid
        """
        severity = RuleSeverity(fields.get("severity", RuleSeverity.ERROR.value))
        source_url = fields.get("source_url")

        if rule_type == INCOMPATIBILITY_RULES:
            return [
                IncompatibilityRule(
                    sources=sources,
                    targets=targets,
                    source_groups=source_groups,
                    target_groups=target_groups,
                    severity=severity,
                    description=description,
                    source_url=source_url,
                )
                for (sources, source_groups), (targets, target_groups) in self._side_pairs()
            ]

        if rule_type == DEPENDENCY_RULES:
            mode = DependencyMode(fields.get("mode", DependencyMode.ANY.value))
            source_side, target_side = self._directed_sides("Dependency")
            sources, source_groups = source_side.to_rule_side()
            targets, target_groups = target_side.to_rule_side(mode)
            rule_class = OptionalDependencyRule if fields.get("optional") else DependencyRule
            return [
                rule_class(
                    sources=sources,
                    targets=targets,
                    source_groups=source_groups,
                    target_groups=target_groups,
                    dependency_mode=mode,
                    implicit_order=fields.get("implicit_order", True),
                    severity=severity,
                    description=description,
                    source_url=source_url,
                )
            ]

        if rule_type == ORDER_RULES:
            # An order needs no groups: each of its components is placed
            source_side, target_side = self._directed_sides("Order")
            sources, _ = source_side.to_rule_side()
            targets, _ = target_side.to_rule_side()
            return [
                OrderRule(
                    sources=sources,
                    targets=targets,
                    order_direction=OrderDirection(
                        fields.get("direction", OrderDirection.BEFORE.value)
                    ),
                    severity=severity,
                    description=description,
                    source_url=source_url,
                )
            ]

        return []

    def _side_pairs(self) -> list[tuple[RuleSide, RuleSide]]:
        """Each ordered pair of distinct sides, both directions of a pair next to each other."""
        rule_sides = [side.to_rule_side() for side in self.sides]
        pairs = []
        for i in range(len(rule_sides)):
            for j in range(i + 1, len(rule_sides)):
                pairs.append((rule_sides[i], rule_sides[j]))
                pairs.append((rule_sides[j], rule_sides[i]))
        return pairs

    def _directed_sides(self, label: str) -> tuple[SideExpression, SideExpression]:
        """Return the source and target sides of a rule going from one to the other."""
        if len(self.sides) != 2:
            raise ValueError(f"{label} rules must have exactly 2 sides (source:target)")

        source_side, target_side = self.sides
        return source_side, target_side
