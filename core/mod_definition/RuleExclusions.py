"""Installation orders the mods declare that the maintainer keeps out of the generated rules.

Mods sometimes ask for contradictory orders: each rule is right on its own,
but together they form a cycle no installation order satisfies. The maintainer
lists the ones to give up in a file read by mod_sync, so that a synchronization
does not bring them back.

File format::

    {"excluded_rules": [
        {"origin": "tp2", "source": "bst", "target": "bp-bgt-worldmap", "reason": "..."},
        {"origin": "ini", "source": "c#husam", "target": "c#brandock(40,41)", "reason": "..."}
    ]}

The source is the mod declaring the rule, the target the components it no longer
names. The origin tells which rule is given up, as a mod may ask for one order in
its INI file and for the opposite one in its TP2: "ini" for the Before and After
fields, which speak for the whole mod, so that their source has no component
number; "tp2" for the optional dependencies. A dependency the TP2 requires is
never excluded, as WeiDU checks it.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import logging
from pathlib import Path
from typing import Any

from constants import INI_RULE_ORIGIN, TP2_RULE_ORIGIN
from core.ComponentRequirement import ComponentTarget, normalize_tp2_name
from core.mod_definition.CatalogueComponents import CatalogueComponents
from core.mod_definition.MaintainerList import EntrySide, read_entries
from core.RuleExpression import ComponentSet, RuleExpression, SideExpression

logger = logging.getLogger(__name__)

ENTRIES_KEY = "excluded_rules"


@dataclass(frozen=True, slots=True)
class RuleExclusion:
    """Components of a target that the rules of a source no longer name.

    Attributes:
        origin: Origin of the rules concerned, INI_RULE_ORIGIN or TP2_RULE_ORIGIN
        source: Components declaring the rules
        target: Components no longer named
    """

    origin: str
    source: EntrySide
    target: EntrySide

    @classmethod
    def read(cls, raw_entry: object) -> RuleExclusion | None:
        """Read an entry of the file, None when a field is missing or invalid."""
        if not isinstance(raw_entry, dict) or not raw_entry.get("reason"):
            return None

        source = EntrySide.parse(raw_entry.get("source"))
        target = EntrySide.parse(raw_entry.get("target"))
        origin = raw_entry.get("origin")
        if source is None or target is None:
            return None
        if origin == TP2_RULE_ORIGIN or (origin == INI_RULE_ORIGIN and not source.components):
            return cls(origin, source, target)
        return None


class RuleExclusions:
    """The rules, or the parts of them, that are not generated."""

    def __init__(self, entries: tuple[RuleExclusion, ...] = ()) -> None:
        self._entries = entries

    @classmethod
    def load(cls, path: Path) -> RuleExclusions:
        """Read the maintainer file; a missing or unreadable file excludes nothing."""
        return cls(read_entries(path, ENTRIES_KEY, RuleExclusion.read))

    def excludes(self, mod: str, component: str, target: ComponentTarget) -> bool:
        """Tell whether an optional dependency of a component on a target is excluded.

        Args:
            mod: Normalized tp2 name of the mod declaring the dependency
            component: Number of the declaring component
            target: Component the dependency names
        """
        return any(
            entry.origin == TP2_RULE_ORIGIN
            and entry.source.covers(mod, component)
            and entry.target.covers(target.tp2, target.component or "")
            for entry in self._entries
        )

    # ========================================
    # Rules on whole mods
    # ========================================

    def filter_order_rules(
        self, mod: str, rules: list[dict[str, Any]], catalogue: CatalogueComponents
    ) -> list[dict[str, Any]]:
        """Return the order rules of an INI file without what is excluded.

        A mod excluded for some components only is replaced by the list of its
        other ones; a rule left without target is not returned.

        Args:
            mod: Mod declaring the rules
            rules: Rules in the format of a definition, each target being a whole mod
            catalogue: Catalogued mods, which give the components of a target
        """
        source = normalize_tp2_name(mod)
        targets = [
            entry.target
            for entry in self._entries
            if entry.origin == INI_RULE_ORIGIN and entry.source.mod == source
        ]
        if not targets:
            return rules

        filtered = []
        for rule in rules:
            expression = RuleExpression.parse(rule["rule"])
            source_side, target_side = expression.sides
            kept_sets = tuple(
                kept
                for component_set in target_side.component_sets
                if (kept := self._without_targets(component_set, targets, catalogue))
            )
            if kept_sets == target_side.component_sets:
                filtered.append(rule)
                continue

            logger.info(f"{mod}: order excluded by the maintainer from {rule['rule']}")
            if kept_sets:
                kept_side = SideExpression(kept_sets, target_side.operator)
                kept_expression = replace(expression, sides=(source_side, kept_side))
                filtered.append({**rule, "rule": kept_expression.to_notation()})
        return filtered

    @staticmethod
    def _without_targets(
        component_set: ComponentSet, targets: list[EntrySide], catalogue: CatalogueComponents
    ) -> ComponentSet | None:
        """Remove the excluded components of a whole mod, None when none is left."""
        mod = normalize_tp2_name(component_set.mod_id)
        excluded = [target for target in targets if target.mod == mod]
        if not excluded:
            return component_set
        if any(not target.components for target in excluded):
            return None

        kept = [
            component
            for component in catalogue.components_of(mod)
            if not any(target.covers(mod, component) for target in excluded)
        ]
        # The components of a mod not catalogued are unknown: nothing can be singled out
        return replace(component_set, component_keys=tuple(kept)) if kept else component_set
