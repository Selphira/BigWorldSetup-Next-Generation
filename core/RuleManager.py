from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import Enum
from graphlib import CycleError, TopologicalSorter
import json
import logging
from pathlib import Path
from typing import Any, Protocol, TypeGuard

from constants import (
    CACHE_DIR,
    CUSTOM_MODS_DIR,
    OPTIONAL_DEPENDENCY_DESCRIPTION,
    RULE_CACHE_LOCALIZATION_PROGRESS,
    RULE_CACHE_PREFIX,
    RULE_ORIGIN_DESCRIPTION_KEYS,
)
from core.atomic_io import read_json
from core.ComponentReference import ComponentReference, IndexManager
from core.LocalizedCache import (
    CacheGroups,
    LocalizedCacheBuilder,
    LocalizedCacheManager,
    fallback_translations,
    first_text,
    source_fingerprint,
)
from core.ModManager import ModManager, select_mod_files
from core.OrderPositions import OrderPositions
from core.OrderScheduler import OrderScheduler, PendingProviders
from core.Rules import (
    ComponentGroup,
    DependencyMode,
    DependencyRule,
    IncompatibilityRule,
    OrderDirection,
    OrderRule,
    Rule,
    RuleViolation,
)
from core.SelectionContext import Selection, SelectionContext
from core.TranslationManager import get_translator, tr

logger = logging.getLogger(__name__)

# Rule types, each read from "<rule type>.json" in the rules directory and
# from the matching list of the "rules" section of mod definitions
RULE_TYPES = ("dependencies", "incompatibilities", "order")


def rule_source_file(rules_dir: Path, rule_type: str) -> Path:
    """Return the source file of a rule type."""
    return rules_dir / f"{rule_type}.json"


@dataclass(frozen=True, slots=True)
class RuleSources:
    """Locations of the rules: rule files and mod definitions."""

    rules_dir: Path
    mods_dir: Path
    custom_mods_dir: Path

    def rule_files(self) -> list[Path]:
        """Return the existing rule files."""
        return [
            source_file
            for rule_type in RULE_TYPES
            if (source_file := rule_source_file(self.rules_dir, rule_type)).exists()
        ]

    def mod_files(self) -> list[Path]:
        """Return the mod definition files read by the application."""
        return [path for path, _ in select_mod_files(self.mods_dir, self.custom_mods_dir)]


class GroupOperator(Enum):
    """Operator within a side expression."""

    AND = "and"
    OR = "or"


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
        """Parse 'ModID(1,2,...)' or 'ModID(-)'."""
        text = text.strip()

        mod_id, components_str = text.split("(", 1)
        mod_id = mod_id.strip()
        components_str = components_str.rstrip(")").strip()

        if components_str == "-":
            return cls(mod_id=mod_id, component_keys=None)

        comp_keys = tuple(c.strip() for c in components_str.split(",") if c.strip())

        return cls(mod_id=mod_id, component_keys=comp_keys)


@dataclass(frozen=True, slots=True)
class SideExpression:
    """A side expression like 'ModA(1,2)&ModB(3)' or 'ModC(-)|ModD(5,6)'."""

    component_sets: tuple[ComponentSet, ...]
    operator: GroupOperator

    def to_groups_format(
        self, set_operator: DependencyMode = DependencyMode.ANY
    ) -> list[dict[str, Any]]:
        """Convert to source_groups/target_groups format.

        Args:
            set_operator: How the components of each mod of an "&" side are
                required; an "|" side always needs any of its components
        """
        if self.operator == GroupOperator.OR:
            all_refs = [
                ref for comp_set in self.component_sets for ref in comp_set.get_references()
            ]
            return [{"components": [str(ref) for ref in all_refs], "operator": "any"}]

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
        use_groups = self.operator == GroupOperator.AND or len(self.component_sets) > 1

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

        has_and = "&" in text
        has_or = "|" in text

        if has_and and has_or:
            raise ValueError(f"Cannot mix & and | in same side: '{text}'")

        if has_and:
            operator, delimiter = GroupOperator.AND, "&"
        elif has_or:
            operator, delimiter = GroupOperator.OR, "|"
        else:
            operator, delimiter = GroupOperator.OR, None

        parts = text.split(delimiter) if delimiter else [text]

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
            for side in compact_str.split(":")
            if side.strip()
        )

        if len(sides) < 2:
            raise ValueError("Need at least 2 sides (source:target)")

        return cls(sides=sides)

    def to_incompatibility_rules(
        self,
        base_rule: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Expand to incompatibility rules."""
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

    def to_dependency_rule(
        self,
        rule: dict[str, Any],
    ) -> dict[str, Any]:
        """Expand to dependency rule.

        The mode of the rule also applies to the components of each mod of an
        "&" target side: "a(1,2)&b(3)" in mode "all" needs a(1), a(2) and b(3).
        """
        if len(self.sides) != 2:
            raise ValueError("Dependency rules must have exactly 2 sides (source:target)")

        source_side = self.sides[0]
        target_side = self.sides[1]

        source_side.inject_into_rule(rule, "source")
        target_side.inject_into_rule(
            rule, "target", DependencyMode(rule.get("mode", DependencyMode.ANY.value))
        )

        return rule

    def to_order_rule(
        self,
        rule: dict[str, Any],
    ) -> dict[str, Any]:
        """Expand to order rule."""
        if len(self.sides) != 2:
            raise ValueError("Order rules must have exactly 2 sides (source:target)")

        source_side = self.sides[0]
        target_side = self.sides[1]

        source_side.inject_into_rule(rule, "source")
        target_side.inject_into_rule(rule, "target")

        return rule


@dataclass
class SuggestedOrder:
    components: list[ComponentReference]
    cycle: tuple[ComponentReference, ...] = ()


@dataclass(frozen=True, slots=True)
class ScheduledEntries:
    """Editorial entries split by the scheduling of a preferred order.

    Attributes:
        entries: Editorial entries without duplicates, in editorial order
        placed: Entries whose requirements were met, in installation order
        pending: Entries left waiting on a cycle or an absent target, in editorial order
        cycle: One cycle among the pending entries, empty when none waits on a cycle
    """

    entries: list[ComponentReference]
    placed: list[ComponentReference]
    pending: list[ComponentReference]
    cycle: tuple[ComponentReference, ...]

    def pending_at_editorial_positions(self) -> list[ComponentReference]:
        """Insert each pending entry right after the placed entry that precedes it editorially."""
        pending = set(self.pending)
        following: dict[ComponentReference | None, list[ComponentReference]] = defaultdict(list)
        anchor: ComponentReference | None = None
        for entry in self.entries:
            if entry in pending:
                following[anchor].append(entry)
            else:
                anchor = entry

        merged = list(following[None])
        for entry in self.placed:
            merged.append(entry)
            merged.extend(following[entry])
        return merged


@dataclass(frozen=True, slots=True)
class RuleIndexes:
    """Lookups derived from the rules and the catalogue, built aside then published together."""

    # Each list is in catalogue order, sorted once per revision
    rules_by_component: dict[ComponentReference, list[Rule]]
    resolved_wildcards: dict[
        int, tuple[frozenset[ComponentReference], frozenset[ComponentReference]]
    ]
    dependents_by_target: dict[ComponentReference, set[DependencyRule]]
    dependencies_by_source: dict[ComponentReference, list[DependencyRule]]
    # Keyed by id(rule): equal rules keep their own entry, as for resolved_wildcards
    prepared_rules: dict[int, PreparedRule]


@dataclass(frozen=True, slots=True)
class OrderContext:
    """What an order validation depends on besides the sequence itself."""

    revision: int
    earlier: frozenset[ComponentReference]
    later: frozenset[ComponentReference]
    # The whole selection, SUB answers included: ordering requirements are conditioned on it
    selection: frozenset[ComponentReference]


@dataclass(frozen=True, slots=True)
class OrderPass:
    """What the rules of one order validation are checked against, fixed during the call."""

    selection: set[ComponentReference]
    context: SelectionContext
    choices: dict[ComponentReference, set[ComponentReference]]
    positions: OrderPositions
    # Earlier components include their selected SUB answers
    earlier: set[ComponentReference]
    later: set[ComponentReference]
    # Ordering requirements of each source, evaluated once per validation
    requirements: dict[ComponentReference, set[DependencyRule]] = field(default_factory=dict)


@dataclass
class ValidationState:
    """Order findings of one sequence, valid for the context they were computed in."""

    context: OrderContext | None = None

    positions: dict[ComponentReference, int] = field(default_factory=dict)

    violations_by_rule: dict[int, list[RuleViolation]] = field(
        default_factory=lambda: defaultdict(list)
    )

    active_components: set[ComponentReference] = field(default_factory=set)

    def update_positions(self, order: list[ComponentReference]) -> None:
        """Update positions AND active components set."""
        self.positions = {ref: idx for idx, ref in enumerate(order)}
        self.active_components = set(order)


class LossProjection:
    """Components expected in plan order so far, those still available, and the lost ones.

    Lost components (expected, no longer available) and the dependencies on them are
    kept up to date along the plan instead of being recomputed at each position.
    """

    __slots__ = ("_dependents_by_target", "_lost", "_relevant", "available", "expected")

    def __init__(self, dependents_by_target: dict[ComponentReference, set[DependencyRule]]):
        self.expected: set[ComponentReference] = set()
        self.available: set[ComponentReference] = set()
        self._dependents_by_target = dependents_by_target
        self._lost: set[ComponentReference] = set()
        # None once the lost components changed: recomputed on the next request
        self._relevant: set[DependencyRule] | None = set()

    def provide(self, identities: set[ComponentReference]) -> None:
        """Components installed at this position, available to the following ones."""
        self.expected.update(identities)
        self.available.update(identities)
        if not self._lost.isdisjoint(identities):
            self._lost -= identities
            self._relevant = None

    def lose(self, identities: set[ComponentReference]) -> None:
        """Components expected at this position that will not be installed."""
        self.expected.update(identities)
        lost = identities - self.available
        if not lost <= self._lost:
            self._lost |= lost
            self._relevant = None

    def dependents_of_lost(self) -> set[DependencyRule]:
        """Dependencies targeting a lost component or its whole mod."""
        if self._relevant is None:
            relevant: set[DependencyRule] = set()
            for lost in self._lost:
                relevant.update(self._dependents_by_target.get(lost, ()))
            for mod_id in {lost.mod_id for lost in self._lost}:
                relevant.update(
                    self._dependents_by_target.get(ComponentReference.for_mod(mod_id), ())
                )
            self._relevant = relevant
        return self._relevant


class RuleCacheBuilderThread(LocalizedCacheBuilder):
    """Thread for building rule cache without blocking UI."""

    cache_prefix = RULE_CACHE_PREFIX
    cache_label = "rule cache"
    localization_progress_start = RULE_CACHE_LOCALIZATION_PROGRESS

    def __init__(self, sources: RuleSources, cache_dir: Path, languages: list[str]) -> None:
        """
        Initialize rule cache builder thread.

        Args:
            sources: Rule files and mod definitions to read rules from
            cache_dir: Directory for cache output
            languages: Languages to build cache for
        """
        super().__init__(cache_dir, languages)
        self.sources = sources

    def _load_sources(self) -> CacheGroups:
        """Load and expand the rules of each type; a missing or invalid file gives no rules."""
        self.status_changed.emit(tr("app.loading_rules"))
        raw_rules = {
            rule_type: self._read_rule_file(rule_source_file(self.sources.rules_dir, rule_type))
            for rule_type in RULE_TYPES
        }
        for mod_file in self.sources.mod_files():
            for rule_type, mod_rules in self._read_mod_rules(mod_file).items():
                raw_rules[rule_type].extend(mod_rules)

        self.status_changed.emit(tr("app.parsing_rules"))
        source_data = {
            rule_type: self._expand_rules(rule_type, rules)
            for rule_type, rules in raw_rules.items()
        }

        if not any(source_data.values()):
            logger.warning("No rules found in source files")

        return source_data

    def _localize_entry(self, entry: dict[str, Any], language: str) -> dict[str, Any]:
        return self._localize_rule(entry, language)

    def _read_rule_file(self, file_path: Path) -> list[dict[str, Any]]:
        """Read the rules of a rule file."""
        try:
            return list(read_json(file_path).get("rules", []))
        except FileNotFoundError:
            logger.warning(f"Rule file not found: {file_path}")
            return []
        except Exception as e:
            self._report_skipped_source(f"Error loading {file_path.name}: {e}")
            return []

    def _read_mod_rules(self, mod_file: Path) -> dict[str, list[dict[str, Any]]]:
        """Read the "rules" section of a mod definition, by rule type."""
        try:
            definition = read_json(mod_file)
            section = definition.get("rules") or {}
            mod_name = definition.get("name") or mod_file.stem
            return {
                rule_type: [
                    self._describe_generated_rule(rule, rule_type, mod_name)
                    for rule in section.get(rule_type) or []
                ]
                for rule_type in RULE_TYPES
            }
        except Exception as e:
            self._report_skipped_source(f"Error loading rules of {mod_file.name}: {e}")
            return {}

    @staticmethod
    def _describe_generated_rule(rule: Any, rule_type: str, mod_name: str) -> Any:
        """
        Give a rule generated by a tool the description of its origin.

        The texts the rule carries are kept: the description of its origin only
        fills the languages it has no text in.
        """
        if not isinstance(rule, dict):
            return rule

        description_keys = RULE_ORIGIN_DESCRIPTION_KEYS.get(rule.get("origin"), {})
        is_optional = rule_type == "dependencies" and rule.get("optional")
        description_key = description_keys.get(
            OPTIONAL_DEPENDENCY_DESCRIPTION if is_optional else rule_type
        )
        if description_key is None:
            return rule

        stored_texts = {
            code: text for code, text in (rule.get("translations") or {}).items() if text
        }
        origin_texts = get_translator().get_all_languages(description_key, mod=mod_name)
        return {**rule, "translations": {**origin_texts, **stored_texts}}

    @staticmethod
    def _expand_rules(rule_type: str, raw_rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Expand each rule expression into cacheable rules."""
        expanded_rules = []
        for rule in raw_rules:
            try:
                expression = RuleExpression.parse(rule["rule"])

                if rule_type == "incompatibilities":
                    expanded_rules.extend(expression.to_incompatibility_rules(rule))

                elif rule_type == "dependencies":
                    expanded_rules.append(expression.to_dependency_rule(rule))

                elif rule_type == "order":
                    expanded_rules.append(expression.to_order_rule(rule))

            except Exception as e:
                logger.error(f"Error expanding rule '{rule.get('rule')}': {e}")

        return expanded_rules

    @staticmethod
    def _localize_rule(rule: dict[str, Any], target_lang: str) -> dict[str, Any]:
        """
        Create localized version of rule for target language.

        Applies fallback system:
        target_language → other languages → empty string

        Args:
            rule: Rule data dictionary
            target_lang: Target language code

        Returns:
            Localized rule dictionary
        """
        result = rule.copy()
        translations = rule.get("translations", {})

        # Remove translations from final output
        result.pop("translations", None)

        if not translations:
            # No translations available, keep existing description or empty
            if "description" not in result:
                result["description"] = ""
            return result

        result["description"] = first_text(fallback_translations(translations, target_lang))
        return result


class ConditionEvaluator(Protocol):
    """Protocol for evaluating source/target conditions."""

    def is_satisfied(self, selected_set: Selection) -> bool:
        """Check if condition is satisfied."""
        ...

    def get_missing(self, selected_set: Selection) -> list[ComponentReference]:
        """Get missing components."""
        ...

    def get_matching(self, selected_set: Selection) -> list[ComponentReference]:
        """Get matching components."""
        ...

    def as_groups(self) -> tuple[ComponentGroup, ...]:
        """Groups that must all be matched, for the condition to be satisfied."""
        ...


class StandardCondition:
    """Evaluates standard source/target."""

    __slots__ = ("components", "mode")

    def __init__(self, components: tuple[ComponentReference, ...], mode: DependencyMode):
        self.components = components
        self.mode = mode

    def is_satisfied(self, selected_set: Selection) -> bool:
        """Check if condition is met."""
        matches = (comp.is_selected_in(selected_set) for comp in self.components)

        if self.mode == DependencyMode.ALL:
            return all(matches)
        return any(matches)

    def get_missing(self, selected_set: Selection) -> list[ComponentReference]:
        """Get components that don't match."""
        return [comp for comp in self.components if not comp.is_selected_in(selected_set)]

    def get_matching(self, selected_set: Selection) -> list[ComponentReference]:
        """Get components that match."""
        return [comp for comp in self.components if comp.is_selected_in(selected_set)]

    def as_groups(self) -> tuple[ComponentGroup, ...]:
        """The components form a single group of the same mode."""
        return (ComponentGroup(self.components, self.mode),)


class GroupCondition:
    """Evaluates component groups (all groups must be satisfied)."""

    __slots__ = ("groups",)

    def __init__(self, groups: tuple[ComponentGroup, ...]):
        self.groups = groups

    def is_satisfied(self, selected_set: Selection) -> bool:
        """All groups must be satisfied."""
        return all(group.matches(selected_set) for group in self.groups)

    def get_missing(self, selected_set: Selection) -> list[ComponentReference]:
        """Get missing components from unsatisfied groups."""
        missing = []
        for group in self.groups:
            if not group.matches(selected_set):
                missing.extend(group.get_missing_components(selected_set))
        return missing

    def get_matching(self, selected_set: Selection) -> list[ComponentReference]:
        """Get components that match."""
        matching = []
        for group in self.groups:
            if group.matches(selected_set):
                matching.extend(group.get_matched_components(selected_set))
        return matching

    def as_groups(self) -> tuple[ComponentGroup, ...]:
        return self.groups


class TrivialCondition:
    """Trivial condition evaluator (for optimization)."""

    __slots__ = ("_result",)

    def __init__(self, result: bool):
        self._result = result

    def is_satisfied(self, selected_set: Selection) -> bool:
        return self._result

    @staticmethod
    def get_missing(selected_set: Selection) -> list[ComponentReference]:
        return []

    @staticmethod
    def get_matching(selected_set: Selection) -> list[ComponentReference]:
        return []

    def as_groups(self) -> tuple[ComponentGroup, ...]:
        """No group when always satisfied, an ANY group without component when never."""
        return () if self._result else (ComponentGroup((), DependencyMode.ANY),)


@dataclass(frozen=True, slots=True)
class PreparedRule:
    """Part of a dependency or incompatibility check that does not depend on the selection.

    Prepared once per revision. A dependency is violated by unsatisfied targets,
    an incompatibility by satisfied ones.
    """

    rule: DependencyRule | IncompatibilityRule
    explicit_sources: frozenset[ComponentReference]
    source_mods: frozenset[str]
    source_condition: ConditionEvaluator
    target_condition: ConditionEvaluator
    targets_required: bool

    @classmethod
    def of(
        cls, rule: DependencyRule | IncompatibilityRule, target_condition: ConditionEvaluator
    ) -> PreparedRule:
        """Prepare a rule with the evaluator of its targets."""
        source_condition: ConditionEvaluator = (
            GroupCondition(rule.source_groups) if rule.source_groups else TrivialCondition(True)
        )
        return cls(
            rule=rule,
            explicit_sources=frozenset(
                source for source in rule.sources if not source.is_mod()
            ),
            source_mods=frozenset(source.mod_id for source in rule.sources if source.is_mod()),
            source_condition=source_condition,
            target_condition=target_condition,
            targets_required=isinstance(rule, DependencyRule),
        )

    def has_source(self, reference: ComponentReference) -> bool:
        """Check if a source of the rule covers the reference, in two lookups."""
        return reference in self.explicit_sources or reference.mod_id in self.source_mods

    def target_findings(self, selection: Selection) -> tuple[ComponentReference, ...] | None:
        """Targets that violate the rule, or None when they do not.

        Missing targets violate a dependency, selected ones an incompatibility.
        """
        satisfied = self.target_condition.is_satisfied(selection)
        if self.targets_required:
            return None if satisfied else tuple(self.target_condition.get_missing(selection))
        return tuple(self.target_condition.get_matching(selection)) if satisfied else None


class SelectionCheck:
    """Rule checks of one selection context.

    Source groups and targets depend on the selection only: each is evaluated once
    per rule, while every active source still gets its own violation.
    """

    __slots__ = ("_context", "_prepared_rules", "_sources_met", "_target_findings")

    def __init__(
        self, context: SelectionContext, prepared_rules: dict[int, PreparedRule]
    ) -> None:
        self._context = context
        self._prepared_rules = prepared_rules
        self._sources_met: dict[int, bool] = {}
        self._target_findings: dict[int, tuple[ComponentReference, ...] | None] = {}

    def violation(self, rule: Rule, source_ref: ComponentReference) -> RuleViolation | None:
        """Violation of a rule by one selected source.

        Order rules and optional dependencies are not prepared: they never have one.
        """
        prepared = self._prepared_rules.get(id(rule))
        if prepared is None or not prepared.has_source(source_ref):
            return None
        if not self._are_sources_met(prepared):
            return None

        findings = self._findings(prepared)
        if findings is None:
            return None
        return RuleViolation(rule=rule, affected_components=(source_ref, *findings))

    def _are_sources_met(self, prepared: PreparedRule) -> bool:
        key = id(prepared)
        if key not in self._sources_met:
            self._sources_met[key] = prepared.source_condition.is_satisfied(self._context)
        return self._sources_met[key]

    def _findings(self, prepared: PreparedRule) -> tuple[ComponentReference, ...] | None:
        key = id(prepared)
        if key not in self._target_findings:
            self._target_findings[key] = prepared.target_findings(self._context)
        return self._target_findings[key]


# ===================================================================
# Rule Manager
# ===================================================================


class RuleManager(LocalizedCacheManager):
    """Manages rules."""

    cache_prefix = RULE_CACHE_PREFIX
    cache_label = "rule cache"

    def __init__(
        self,
        mod_manager: ModManager,
        rules_dir: Path,
        *,
        mods_dir: Path,
        cache_dir: Path = CACHE_DIR,
        custom_mods_dir: Path = CUSTOM_MODS_DIR,
    ) -> None:
        """Initialize rule manager."""
        super().__init__(cache_dir)

        self.sources = RuleSources(rules_dir, mods_dir, custom_mods_dir)

        self._mod_manager = mod_manager
        self._current_game_id: str | None = None
        self._validation_states: dict[tuple[str, int], ValidationState] = {}
        # In-memory counter, incremented each time rules or their indexes are published
        self.revision: int = 0

        # Rule storage
        self._all_rules: list[Rule] = []
        self._dependency_rules: list[DependencyRule] = []
        self._incompatibility_rules: list[IncompatibilityRule] = []
        self._order_rules: list[OrderRule] = []

        # Indexes
        self._indexes = IndexManager.get_indexes()
        self._rules_by_component: dict[ComponentReference, list[Rule]] = {}
        self._resolved_wildcards_cache: dict[
            int, tuple[frozenset[ComponentReference], frozenset[ComponentReference]]
        ] = {}

        self._dependents_by_target: dict[ComponentReference, set[DependencyRule]] = defaultdict(
            set
        )
        self._dependencies_by_source: dict[ComponentReference, list[DependencyRule]] = (
            defaultdict(list)
        )
        self._prepared_rules: dict[int, PreparedRule] = {}
        self._last_selection_key: tuple[int, frozenset[ComponentReference]] | None = None

    # ========================================
    # CACHE MANAGEMENT
    # ========================================

    def _needs_rebuild(self, fingerprint: str | None) -> bool:
        """Without any source file the cache is kept."""
        if self._is_cache_stale(fingerprint):
            return True

        if not self.sources.rule_files():
            logger.warning("No source rule files found")

        return False

    def _create_cache_builder(self, languages: list[str]) -> RuleCacheBuilderThread:
        return RuleCacheBuilderThread(self.sources, self.cache_dir, languages)

    def _source_fingerprint(self) -> str | None:
        """Fingerprint the rule files and, through the mod cache, the mod definitions.

        Mod definitions are sources too: their "rules" section feeds the cache.
        The mod cache is prepared first and its fingerprint covers them without
        reading them again; once they change, the rule cache is rebuilt after
        the mod cache.
        """
        mods_fingerprint = self._mod_manager.stored_fingerprint()
        if mods_fingerprint is None:
            logger.info("Mod cache has no source fingerprint")
            return None

        return source_fingerprint(self.sources.rule_files(), mods_fingerprint)

    def rebuild_indexes(self) -> None:
        """Index the loaded rules again against the current catalogue.

        Needed once the catalogue changed without a rule reload, so that the
        wildcards cover an added mod. Published validations are withdrawn.
        """
        self._publish_indexes(self._index_rules(self._all_rules))

    def _load_language(self, language: str) -> bool:
        """Load and publish the rules of a language; a failure keeps the loaded ones.

        An invalid rule is skipped with a diagnostic and does not fail the load.
        """
        cache_file = self._cache_file(language)

        try:
            data = read_json(cache_file)
            dependency_rules = self._load_rules_from_cache(
                data.get("dependencies", []), DependencyRule
            )
            incompatibility_rules = self._load_rules_from_cache(
                data.get("incompatibilities", []), IncompatibilityRule
            )
            order_rules = self._load_rules_from_cache(data.get("order", []), OrderRule)
            all_rules: list[Rule] = [*dependency_rules, *incompatibility_rules, *order_rules]

            indexes = self._index_rules(all_rules)

        except FileNotFoundError:
            logger.error(f"Rule cache file not found: {cache_file}")
            return False
        except json.JSONDecodeError as e:
            logger.error(f"Invalid JSON in rule cache: {e}")
            return False
        except Exception as e:
            logger.exception(f"Error loading rule cache: {e}")
            return False

        self._dependency_rules = dependency_rules
        self._incompatibility_rules = incompatibility_rules
        self._order_rules = order_rules
        self._all_rules = all_rules
        self._publish_indexes(indexes)

        logger.info(
            "Loaded rules for %s: %d dependencies (%d with groups), %d incompatibilities, %d order rules",
            language,
            len(dependency_rules),
            sum(1 for rule in dependency_rules if rule.uses_groups()),
            len(incompatibility_rules),
            len(order_rules),
        )
        return True

    @staticmethod
    def _load_rules_from_cache[RuleT: Rule](
        rules_data: list[dict[str, Any]], cls: type[RuleT]
    ) -> list[RuleT]:
        """Read the rules of one type; an invalid rule is skipped."""
        rules: list[RuleT] = []
        error_count = 0

        for rule_data in rules_data:
            try:
                rules.append(cls.from_dict(rule_data))
            except (ValueError, KeyError, TypeError) as e:
                error_count += 1
                logger.error(f"Failed to load rule '{rule_data}': {e}. Rule skipped.")
            except Exception as e:
                error_count += 1
                logger.error(
                    f"Unexpected error loading rule '{rule_data}': {e}. Rule skipped.",
                    exc_info=True,
                )

        logger.debug(f"{len(rules)} rules loaded from cache")
        if error_count > 0:
            logger.warning(f"Skipped {error_count} invalid {cls.__name__}(s)")

        return rules

    def _get_known_components_by_mod(self) -> dict[str, set[ComponentReference]]:
        """Index the components of all known mods by mod identifier."""
        return {
            mod.id: {
                ComponentReference.for_component(mod.id, key)
                for key in mod.get_selectable_keys()
            }
            for mod in self._mod_manager.get_all_mods().values()
        }

    @staticmethod
    def _resolve_refs_globally(
        refs: tuple[ComponentReference, ...],
        by_mod: dict[str, set[ComponentReference]],
    ) -> set[ComponentReference]:
        """Resolve references with all known components."""
        result = set()

        for ref in refs:
            if ref.is_mod():
                result.update(by_mod.get(ref.mod_id, set()))
            else:
                result.add(ref)

        return result

    def _index_rules(self, rules: list[Rule]) -> RuleIndexes:
        """Build the lookups of rules against the current catalogue, without publishing them."""
        components_by_mod = self._get_known_components_by_mod()

        rule_sets_by_component: dict[ComponentReference, set[Rule]] = defaultdict(set)
        resolved_wildcards: dict[
            int, tuple[frozenset[ComponentReference], frozenset[ComponentReference]]
        ] = {}
        dependents_by_target: dict[ComponentReference, set[DependencyRule]] = defaultdict(set)
        dependencies_by_source: dict[ComponentReference, list[DependencyRule]] = defaultdict(
            list
        )
        prepared_rules: dict[int, PreparedRule] = {}

        for rule in rules:
            if self._is_selection_rule(rule):
                prepared_rules[id(rule)] = PreparedRule.of(
                    rule, self._create_target_evaluator(rule)
                )

            if isinstance(rule, DependencyRule):
                for target in rule.targets:
                    dependents_by_target[target].add(rule)
                for source in dict.fromkeys(rule.sources):
                    dependencies_by_source[source].append(rule)

            sources = self._resolve_refs_globally(rule.sources, components_by_mod)
            targets = self._resolve_refs_globally(rule.targets, components_by_mod)
            resolved_wildcards[id(rule)] = (frozenset(sources), frozenset(targets))

            for ref in (*rule.sources, *rule.targets, *sources, *targets):
                rule_sets_by_component[ref].add(rule)

        # Equal rules share one entry, positioned at their last occurrence
        rule_positions = {rule: idx for idx, rule in enumerate(rules)}
        rules_by_component = {
            ref: sorted(rule_set, key=rule_positions.__getitem__)
            for ref, rule_set in rule_sets_by_component.items()
        }

        return RuleIndexes(
            rules_by_component=rules_by_component,
            resolved_wildcards=resolved_wildcards,
            dependents_by_target=dependents_by_target,
            dependencies_by_source=dependencies_by_source,
            prepared_rules=prepared_rules,
        )

    @staticmethod
    def _is_selection_rule(rule: Rule) -> TypeGuard[DependencyRule | IncompatibilityRule]:
        """Rules a selection can violate: an absent optional target is normal."""
        if isinstance(rule, DependencyRule):
            return not rule.optional
        return isinstance(rule, IncompatibilityRule)

    def _publish_indexes(self, indexes: RuleIndexes) -> None:
        """Publish lookups and withdraw validations computed with the previous ones."""
        self._rules_by_component = indexes.rules_by_component
        self._resolved_wildcards_cache = indexes.resolved_wildcards
        self._dependents_by_target = indexes.dependents_by_target
        self._dependencies_by_source = indexes.dependencies_by_source
        self._prepared_rules = indexes.prepared_rules
        self.revision += 1

        self._validation_states.clear()
        self._last_selection_key = None
        self._indexes.clear_selection_violations()
        self._indexes.clear_order_violations()

    # ========================================
    # SELECTION VALIDATION
    # ========================================

    def validate_selection(
        self, selected_components: list[ComponentReference]
    ) -> list[RuleViolation]:
        """Validate component selection against dependency and incompatibility rules."""
        references = [reference for reference in selected_components if not reference.is_mod()]
        selection_key = (self.revision, frozenset(references))
        if self._last_selection_key == selection_key:
            return self._get_all_cached_selection_violations()

        self._indexes.clear_selection_violations()
        self._last_selection_key = selection_key

        violations = self.selection_violations(set(references))
        for violation in violations:
            self._indexes.add_selection_violation(violation)
        return violations

    def selection_violations(self, selection: set[ComponentReference]) -> list[RuleViolation]:
        """Evaluate a candidate selection without publishing it to the UI."""
        selected = {ref for ref in selection if ref.is_component() or ref.is_sub_option()}
        check = SelectionCheck(SelectionContext.of(selected), self._prepared_rules)

        violations = []
        for ref in sorted(selected, key=str):
            for rule in self._rules_by_component.get(ref, ()):
                violation = check.violation(rule, ref)
                if violation:
                    violations.append(violation)
        return violations

    def _get_all_cached_selection_violations(self) -> list[RuleViolation]:
        """Extract all violations from cache as flat list."""
        all_violations = []
        seen_violations = set()

        for violations in self._indexes.selection_violation_index.values():
            for violation in violations:
                # Use id() to avoid duplicates (same violation object)
                if id(violation) not in seen_violations:
                    all_violations.append(violation)
                    seen_violations.add(id(violation))

        return all_violations

    def _create_source_evaluator(
        self, rule: DependencyRule | IncompatibilityRule, source_ref: ComponentReference
    ) -> ConditionEvaluator:
        """Factory method: create appropriate source evaluator."""
        if not any(source.covers(source_ref) for source in rule.sources):
            return TrivialCondition(False)
        if rule.source_groups:
            return GroupCondition(rule.source_groups)

        return TrivialCondition(True)

    def _create_target_evaluator(
        self, rule: DependencyRule | IncompatibilityRule
    ) -> ConditionEvaluator:
        """Factory method: create appropriate target evaluator."""
        if rule.target_groups:
            return GroupCondition(rule.target_groups)

        return StandardCondition(
            components=rule.targets,
            mode=rule.dependency_mode
            if isinstance(rule, DependencyRule)
            else DependencyMode.ANY,
        )

    def _create_order_evaluator(
        self, rule: DependencyRule, selection: Selection
    ) -> ConditionEvaluator:
        """Evaluate the targets that must precede the sources of a dependency.

        An optional dependency is reduced to its selected targets: with none selected,
        nothing has to come first.
        """
        if not rule.optional:
            return self._create_target_evaluator(rule)

        groups = rule.target_groups or (ComponentGroup(rule.targets, rule.dependency_mode),)
        selected_groups = tuple(
            ComponentGroup(selected, group.operator)
            for group in groups
            if (selected := tuple(group.get_matched_components(selection)))
        )
        if not selected_groups:
            return TrivialCondition(True)
        return GroupCondition(selected_groups)

    # ========================================
    # ORDER VALIDATION
    # ========================================

    def validate_order(
        self,
        game_id: str,
        seq_idx: int,
        install_order: list[ComponentReference],
        moved_components: set[ComponentReference] | None = None,
        earlier: set[ComponentReference] | None = None,
        later: set[ComponentReference] | None = None,
        selection: set[ComponentReference] | None = None,
    ) -> list[RuleViolation]:
        """Validate an order, only the rules of the moved components when nothing else changed."""
        if self._current_game_id != game_id:
            self._clear_game_states(self._current_game_id)
            self._current_game_id = game_id

        earlier = earlier or set()
        later = later or set()
        selection = selection if selection is not None else earlier | set(install_order)
        choices = self._selected_options(selection)
        earlier = earlier | {option for base in earlier for option in choices.get(base, ())}
        context = OrderContext(
            self.revision, frozenset(earlier), frozenset(later), frozenset(selection)
        )

        # Only moves are incremental: any other change of context needs a full validation.
        state_key = (game_id, seq_idx)
        state = self._validation_states.get(state_key)
        full_validation = state is None or not moved_components or state.context != context
        if state is None:
            state = ValidationState()
            self._validation_states[state_key] = state
        state.context = context
        state.update_positions(install_order)

        changed = install_order if full_validation else moved_components
        affected_rules = self._affected_rules(changed, choices)

        # Withdraw this sequence's previous findings before publishing replacements.
        obsolete = (
            list(state.violations_by_rule) if full_validation else map(id, affected_rules)
        )
        self._withdraw_order_violations(state, obsolete)

        order_pass = OrderPass(
            selection,
            SelectionContext.of(selection),
            choices,
            OrderPositions.of(install_order, earlier, choices),
            earlier,
            later,
        )
        for rule in affected_rules:
            resolved = self._resolved_wildcards_cache.get(id(rule))
            if resolved is None:
                continue
            if isinstance(rule, DependencyRule) and rule.implicit_order:
                violations = self._dependency_order_violations(
                    rule, resolved[0], state, order_pass
                )
            elif isinstance(rule, OrderRule):
                violations = self._order_rule_violations(rule, resolved, state, order_pass)
            else:
                continue
            self._publish_order_violations(state, rule, violations)

        return [v for violations in state.violations_by_rule.values() for v in violations]

    def _affected_rules(
        self,
        changed: Iterable[ComponentReference],
        choices: dict[ComponentReference, set[ComponentReference]],
    ) -> set[Rule]:
        """Rules naming a changed component or one of its selected SUB answers."""
        affected: set[Rule] = set()
        for ref in changed:
            affected.update(self._rules_by_component.get(ref, ()))
            for option in choices.get(ref, ()):
                affected.update(self._rules_by_component.get(option, ()))
        return affected

    def _dependency_order_violations(
        self,
        rule: DependencyRule,
        all_sources: frozenset[ComponentReference],
        state: ValidationState,
        order_pass: OrderPass,
    ) -> list[RuleViolation]:
        """Active sources requiring the rule whose targets do not come before them.

        A selected SUB answer stands for its installable component.
        """
        active = state.active_components
        sources = active & all_sources
        sources.update(
            option.get_base_component_reference()
            for option in all_sources & order_pass.selection
            if option.is_sub_option() and option.get_base_component_reference() in active
        )

        evaluator = self._create_order_evaluator(rule, order_pass.context)
        requirements = order_pass.requirements
        violations = []
        for src in sources:
            if src not in requirements:
                requirements[src] = self.ordering_requirements(
                    src, order_pass.context, order_pass.choices.get(src, set())
                )
            if rule not in requirements[src]:
                continue
            preceding = order_pass.positions.preceding(state.positions[src])
            if evaluator.is_satisfied(preceding):
                continue
            missing = tuple(evaluator.get_missing(preceding))
            violations.append(RuleViolation(rule=rule, affected_components=(src, *missing)))
        return violations

    def _order_rule_violations(
        self,
        rule: OrderRule,
        resolved: tuple[frozenset[ComponentReference], frozenset[ComponentReference]],
        state: ValidationState,
        order_pass: OrderPass,
    ) -> list[RuleViolation]:
        """Pairs placed against the rule, targets installed by other sequences included."""
        all_sources, all_targets = resolved
        active = state.active_components
        sources = active & all_sources
        targets = all_targets & active
        direction = rule.order_direction

        outside = all_targets & (
            order_pass.earlier if direction == OrderDirection.BEFORE else order_pass.later
        )
        violations = [
            RuleViolation(rule, (source, target))
            for source in sources
            for target in outside
            if source != target
        ]
        if not targets:
            return violations

        # A source that cannot violate the rule against its extreme target is skipped;
        # otherwise every violating pair is reported.
        positions = state.positions
        targets_with_pos = [(tgt, positions[tgt]) for tgt in targets]
        target_positions = [tgt_pos for _, tgt_pos in targets_with_pos]
        extreme_target = (
            min(target_positions)
            if direction == OrderDirection.BEFORE
            else max(target_positions)
        )
        for src in sources:
            src_pos = positions[src]
            if not self._check_order_violation(src_pos, extreme_target, direction):
                continue
            violations.extend(
                RuleViolation(rule=rule, affected_components=(src, tgt))
                for tgt, tgt_pos in targets_with_pos
                if src != tgt and self._check_order_violation(src_pos, tgt_pos, direction)
            )
        return violations

    def _publish_order_violations(
        self, state: ValidationState, rule: Rule, violations: list[RuleViolation]
    ) -> None:
        """Record a rule's findings for the sequence and in the shared index."""
        if not violations:
            return
        state.violations_by_rule[id(rule)].extend(violations)
        for violation in violations:
            self._indexes.add_order_violation(violation)

    @staticmethod
    def _check_order_violation(
        source_pos: int,
        target_pos: int,
        direction: OrderDirection,
    ) -> bool:
        """Check if there is an order violation."""
        if direction == OrderDirection.BEFORE:
            return source_pos > target_pos
        return source_pos < target_pos

    def _withdraw_order_violations(
        self, state: ValidationState, rule_ids: Iterable[int]
    ) -> None:
        """Forget a sequence's findings for these rules, in the state and in the shared index."""
        self._indexes.remove_order_violations(
            [
                violation
                for rule_id in rule_ids
                for violation in state.violations_by_rule.pop(rule_id, [])
            ]
        )

    def _clear_game_states(self, game_id: str | None) -> None:
        """Clean up validation states for a specific game, withdrawing their published findings."""
        if game_id is None:
            return

        keys_to_remove = [key for key in self._validation_states if key[0] == game_id]
        for key in keys_to_remove:
            state = self._validation_states.pop(key)
            self._withdraw_order_violations(state, list(state.violations_by_rule))

        logger.debug(f"Cleared {len(keys_to_remove)} validation states for game {game_id}")

    # ========================================
    # PUBLIC API
    # ========================================

    def get_rules_for_component(self, reference: ComponentReference) -> list[Rule]:
        """Get presentation rules in catalogue order for either side of a reference.

        The list is a copy: callers may change it without altering the published index.
        """
        return list(self._rules_by_component.get(reference, ()))

    def get_selection_violations(self, reference: ComponentReference) -> list[RuleViolation]:
        """Get cached selection violations for a specific component."""
        return self._indexes.get_selection_violations(reference)

    def get_order_violations(self, reference: ComponentReference) -> list[RuleViolation]:
        """Get cached order violations for a specific component."""
        return self._indexes.get_order_violations(reference)

    def get_requirements(self, reference: ComponentReference) -> tuple[DependencyRule, ...]:
        """Return outgoing expressions, including rules applying to the entire mod."""
        wildcard = ComponentReference.for_mod(reference.mod_id)
        return tuple(
            dict.fromkeys(
                self._dependencies_by_source.get(reference, [])
                + self._dependencies_by_source.get(wildcard, [])
            )
        )

    def active_requirements(
        self,
        reference: ComponentReference,
        selection: Selection,
        options: set[ComponentReference],
    ) -> set[DependencyRule]:
        """Return the mandatory prerequisites that the execution plan must keep.

        Optional dependencies are left out: they never block a component and must not
        change the identity of a plan or the grouping of its batches.
        """
        return {
            rule
            for rule in self.ordering_requirements(reference, selection, options)
            if not rule.optional
        }

    def ordering_requirements(
        self,
        reference: ComponentReference,
        selection: Selection,
        options: set[ComponentReference],
    ) -> set[DependencyRule]:
        """Lift conditions on a selected SUB answer to its installable component.

        Optional dependencies are included: their selected targets must come first.
        """
        return {
            rule
            for source in {reference} | options
            for rule in self.get_requirements(source)
            if self._create_source_evaluator(rule, source).is_satisfied(selection)
        }

    def _lost_requirement(
        self,
        reference: ComponentReference,
        options: set[ComponentReference],
        selection: SelectionContext,
        projection: LossProjection,
    ) -> bool:
        """Whether an active prerequisite lost its last preceding provider."""
        relevant = projection.dependents_of_lost()
        if not relevant:
            return False

        for rule in self.active_requirements(reference, selection, options) & relevant:
            target = self._create_target_evaluator(rule)
            if target.is_satisfied(projection.expected) and not target.is_satisfied(
                projection.available
            ):
                return True
        return False

    def preferred_order(
        self,
        editorial: list[ComponentReference],
        earlier: set[ComponentReference],
        selection: set[ComponentReference],
    ) -> SuggestedOrder:
        """Schedule the earliest ready editorial entry, retaining unresolved cycles for review."""
        scheduled = self._schedule_editorial(editorial, earlier, selection, listed_only=False)
        return SuggestedOrder(scheduled.placed + scheduled.pending, scheduled.cycle)

    def editorial_order(
        self,
        editorial: list[ComponentReference],
        earlier: set[ComponentReference],
        selection: set[ComponentReference],
    ) -> SuggestedOrder:
        """Schedule an editorial order blind to the components it does not list.

        A requirement is only waited for through the listed entries and what is installed
        earlier: a selected component missing from the editorial order delays nothing.
        Entries left unplaced by a cycle keep their editorial position, so that the order
        violations show them where the editorial order put them.

        Args:
            editorial: Editorial order of the sequence, restricted to the selection
            earlier: Components installed by the previous sequences
            selection: Whole selection, SUB answers included

        Returns:
            The scheduled entries and the cycle met, if any
        """
        scheduled = self._schedule_editorial(editorial, earlier, selection, listed_only=True)
        return SuggestedOrder(scheduled.pending_at_editorial_positions(), scheduled.cycle)

    def _schedule_editorial(
        self,
        editorial: list[ComponentReference],
        earlier: set[ComponentReference],
        selection: set[ComponentReference],
        listed_only: bool,
    ) -> ScheduledEntries:
        """Place each editorial entry once ready, the earliest editorial position first.

        With ``listed_only``, requirement atoms that neither the entries nor the earlier
        components can provide are dropped instead of being waited for forever.
        """
        entries = list(dict.fromkeys(editorial))
        before = self._explicit_predecessors(entries)
        choices = self._selected_options(selection)
        available = earlier | {option for base in earlier for option in choices.get(base, ())}

        # The selection is fixed during the call: requirements are evaluated once per entry
        selection_context = SelectionContext.of(selection)
        evaluators: dict[int, ConditionEvaluator] = {}
        requirements: dict[ComponentReference, list[DependencyRule]] = {}
        for ref in entries:
            requirements[ref] = [
                rule
                for rule in self.ordering_requirements(
                    ref, selection_context, choices.get(ref, set())
                )
                if rule.implicit_order
            ]
            for rule in requirements[ref]:
                if id(rule) not in evaluators:
                    evaluators[id(rule)] = self._create_order_evaluator(rule, selection_context)

        groups = {
            ref: [group for rule in rules for group in evaluators[id(rule)].as_groups()]
            for ref, rules in requirements.items()
        }
        if listed_only:
            providable = self._providable_atoms(entries, available, choices)
            groups = {
                ref: self._restricted_groups(ref_groups, providable)
                for ref, ref_groups in groups.items()
            }

        ordered = OrderScheduler(entries, before, groups, choices).schedule(available)

        placed = set(ordered)
        pending = [ref for ref in entries if ref not in placed]
        cycle: tuple[ComponentReference, ...] = ()
        if pending:
            available.update(placed)
            available.update(option for ref in ordered for option in choices.get(ref, ()))
            cycle = self._find_order_cycle(
                pending,
                before,
                requirements,
                evaluators,
                SelectionContext.of(available),
                choices,
            )
        return ScheduledEntries(entries, ordered, pending, cycle)

    @staticmethod
    def _providable_atoms(
        entries: list[ComponentReference],
        available: set[ComponentReference],
        choices: dict[ComponentReference, set[ComponentReference]],
    ) -> set[ComponentReference]:
        """Atoms the scheduler can provide: entries, their SUB answers, earlier ones and mods."""
        provided = set(available)
        for entry in entries:
            provided.add(entry)
            provided.update(choices.get(entry, ()))
        provided.update({ComponentReference.for_mod(ref.mod_id) for ref in provided})
        return provided

    @staticmethod
    def _restricted_groups(
        groups: list[ComponentGroup], providable: set[ComponentReference]
    ) -> list[ComponentGroup]:
        """Drop the atoms nothing can provide, and the groups left without any atom."""
        restricted = []
        for group in groups:
            atoms = tuple(atom for atom in group.components if atom in providable)
            if atoms:
                restricted.append(ComponentGroup(atoms, group.operator))
        return restricted

    def _explicit_predecessors(
        self, entries: list[ComponentReference]
    ) -> dict[ComponentReference, set[ComponentReference]]:
        """Entries that order rules place before each entry, keyed by every entry.

        The cycle reported by TopologicalSorter follows the order of the keys and of
        each set: both are built in the same order as before the scheduling was incremental.
        """
        active = set(entries)
        order_rules = {
            id(rule): rule
            for ref in active
            for rule in self._rules_by_component.get(ref, ())
            if isinstance(rule, OrderRule)
        }

        before: dict[ComponentReference, set[ComponentReference]] = defaultdict(set)
        # Deduplicated by identity first, then by value: a set filled with the same first
        # occurrences iterates in the same order, without hashing every repeated rule
        for rule in set(order_rules.values()):
            sources, targets = self._resolved_wildcards_cache[id(rule)]
            active_targets = targets & active
            before_first = rule.order_direction == OrderDirection.BEFORE
            for source in sources & active:
                for target in active_targets:
                    if source == target:
                        continue
                    if before_first:
                        before[target].add(source)
                    else:
                        before[source].add(target)
        for ref in entries:
            before.setdefault(ref, set())
        return before

    @staticmethod
    def _find_order_cycle(
        pending: list[ComponentReference],
        before: dict[ComponentReference, set[ComponentReference]],
        requirements: dict[ComponentReference, list[DependencyRule]],
        evaluators: dict[int, ConditionEvaluator],
        available: SelectionContext,
        choices: dict[ComponentReference, set[ComponentReference]],
    ) -> tuple[ComponentReference, ...]:
        """Add the pending providers of each missing target, then look for a cycle.

        A target that no pending entry provides adds no edge: it is absent, not a cycle.
        """
        providers = PendingProviders.of(set(pending), choices)
        for ref in pending:
            for rule in requirements[ref]:
                evaluator = evaluators[id(rule)]
                if evaluator.is_satisfied(available):
                    continue
                for missing in evaluator.get_missing(available):
                    before[ref].update(providers.providing(missing))
        try:
            TopologicalSorter(before).prepare()
        except CycleError as error:
            return tuple(error.args[1])
        return ()

    @staticmethod
    def _selected_options(
        selection: set[ComponentReference],
    ) -> dict[ComponentReference, set[ComponentReference]]:
        provided: dict[ComponentReference, set[ComponentReference]] = defaultdict(set)
        for choice in selection:
            if choice.is_sub_option():
                provided[choice.get_base_component_reference()].add(choice)
        return provided

    def blocked_positions(
        self,
        sequences: list[list[ComponentReference]],
        unavailable: set[tuple[int, int]],
        completed_through: tuple[int, int],
        selection: set[ComponentReference],
    ) -> set[tuple[int, int]]:
        """Project losses in plan order, keeping repeated occurrences independent."""
        selection_context = SelectionContext.of(selection)
        provided = self._selected_options(selection)
        projection = LossProjection(self._dependents_by_target)
        blocked = set()
        for seq_idx, sequence in enumerate(sequences):
            for idx, ref in enumerate(sequence):
                position = (seq_idx, idx)
                options = provided.get(ref, set())
                identities = {ref} | options
                if position in unavailable:
                    projection.lose(identities)
                elif position > completed_through and self._lost_requirement(
                    ref, options, selection_context, projection
                ):
                    blocked.add(position)
                    projection.lose(identities)
                else:
                    projection.provide(identities)
        return blocked
