"""Compact rule notation of the rule files and mod definitions.

A rule is written "ModA(1,2)&ModB(3):ModC(-)": each side lists the components
of one or several mods, "-" standing for the whole mod. A mod whose name holds
a character of the notation is written between double quotes:
'"Discard Armor & Book Casting"(0):EET(0)'. Expanding a rule turns its sides
into the source and target lists or groups of the cached rules.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from constants import DEPENDENCY_RULES, INCOMPATIBILITY_RULES, ORDER_RULES
from core.ComponentReference import ComponentReference
from core.Rules import DependencyMode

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

    def to_groups_format(
        self, set_operator: DependencyMode = DependencyMode.ANY
    ) -> list[dict[str, Any]]:
        """Convert to source_groups/target_groups format.

        Args:
            set_operator: How the components of each mod of an "&" side are
                required; an "|" side always needs any of its components
        """
        if self.operator == DependencyMode.ANY:
            all_refs = [
                ref for comp_set in self.component_sets for ref in comp_set.get_references()
            ]
            return [
                {
                    "components": [str(ref) for ref in all_refs],
                    "operator": DependencyMode.ANY.value,
                }
            ]

        return [
            {
                "components": [str(ref) for ref in comp_set.get_references()],
                "operator": set_operator.value,
            }
            for comp_set in self.component_sets
        ]

    def inject_into_rule(
        self,
        rule: dict[str, Any],
        key: str,
        set_operator: DependencyMode = DependencyMode.ANY,
    ) -> None:
        use_groups = self.operator == DependencyMode.ALL or len(self.component_sets) > 1

        if use_groups:
            rule[f"{key}_groups"] = self.to_groups_format(set_operator)
        else:
            rule[key] = [str(ref) for ref in self.get_all_references()]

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

    def expand(self, rule_type: str, rule: dict[str, Any]) -> list[dict[str, Any]]:
        """Expand a rule of a section of rules (DEPENDENCY_RULES, INCOMPATIBILITY_RULES, ORDER_RULES).

        A dependency or order rule is completed in place; an incompatibility
        gives one copy per ordered pair of sides. The mode of a dependency also
        applies to the components of each mod of an "&" target side:
        "a(1,2)&b(3)" in mode "all" needs a(1), a(2) and b(3).

        Raises:
            ValueError: A dependency or order rule has more than 2 sides
        """
        if rule_type == INCOMPATIBILITY_RULES:
            return self._incompatibility_rules(rule)
        if rule_type == DEPENDENCY_RULES:
            mode = DependencyMode(rule.get("mode", DependencyMode.ANY.value))
            return [self._directed_rule(rule, "Dependency", mode)]
        if rule_type == ORDER_RULES:
            return [self._directed_rule(rule, "Order", DependencyMode.ANY)]
        return []

    def _incompatibility_rules(self, base_rule: dict[str, Any]) -> list[dict[str, Any]]:
        rules = []

        for i in range(len(self.sides)):
            for j in range(i + 1, len(self.sides)):
                source_side = self.sides[i]
                target_side = self.sides[j]

                for source, target in ((source_side, target_side), (target_side, source_side)):
                    rule = base_rule.copy()

                    source.inject_into_rule(rule, "source")
                    target.inject_into_rule(rule, "target")

                    rules.append(rule)

        return rules

    def _directed_rule(
        self, rule: dict[str, Any], label: str, target_mode: DependencyMode
    ) -> dict[str, Any]:
        """Complete a rule going from its source side to its target side."""
        if len(self.sides) != 2:
            raise ValueError(f"{label} rules must have exactly 2 sides (source:target)")

        source_side, target_side = self.sides
        source_side.inject_into_rule(rule, "source")
        target_side.inject_into_rule(rule, "target", target_mode)

        return rule
