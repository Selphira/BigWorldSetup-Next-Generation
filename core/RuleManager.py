from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
from typing import Any, TypeGuard

from constants import (
    CACHE_DIR,
    CUSTOM_MODS_DIR,
    DEPENDENCY_RULES,
    INCOMPATIBILITY_RULES,
    ORDER_RULES,
    RULE_CACHE_PREFIX,
)
from core.atomic_io import read_json
from core.ComponentReference import ComponentReference, IndexManager
from core.LocalizedCache import LocalizedCacheManager, source_fingerprint
from core.LossProjection import LossProjection
from core.ModManager import ModManager
from core.OrderPositions import OrderPositions
from core.OrderScheduler import ScheduledEntries, schedule_editorial
from core.RuleCacheBuilder import RuleCacheBuilderThread, RuleSources
from core.Rules import (
    ComponentGroup,
    Condition,
    DependencyRule,
    IncompatibilityRule,
    OrderDirection,
    OrderRule,
    Rule,
    RuleViolation,
    condition_matched,
    condition_matches,
    condition_missing,
)
from core.SelectionContext import Selection, SelectionContext

logger = logging.getLogger(__name__)


@dataclass
class SuggestedOrder:
    components: list[ComponentReference]
    cycle: tuple[ComponentReference, ...] = ()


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


@dataclass(frozen=True, slots=True)
class PreparedRule:
    """Part of a dependency or incompatibility check that does not depend on the selection.

    Prepared once per revision. A dependency is violated by unsatisfied targets,
    an incompatibility by satisfied ones.
    """

    rule: DependencyRule | IncompatibilityRule
    explicit_sources: frozenset[ComponentReference]
    source_mods: frozenset[str]
    source_condition: Condition
    target_condition: Condition
    targets_required: bool

    @classmethod
    def of(cls, rule: DependencyRule | IncompatibilityRule) -> PreparedRule:
        """Prepare a rule with the conditions on its sources and targets."""
        return cls(
            rule=rule,
            explicit_sources=frozenset(
                source for source in rule.sources if not source.is_mod()
            ),
            source_mods=frozenset(source.mod_id for source in rule.sources if source.is_mod()),
            source_condition=rule.source_groups or (),
            target_condition=rule.target_condition(),
            targets_required=isinstance(rule, DependencyRule),
        )

    def has_source(self, reference: ComponentReference) -> bool:
        """Check if a source of the rule covers the reference, in two lookups."""
        return reference in self.explicit_sources or reference.mod_id in self.source_mods

    def target_findings(self, selection: Selection) -> tuple[ComponentReference, ...] | None:
        """Targets that violate the rule, or None when they do not.

        Missing targets violate a dependency, selected ones an incompatibility.
        """
        condition = self.target_condition
        satisfied = condition_matches(condition, selection)
        if self.targets_required:
            return None if satisfied else tuple(condition_missing(condition, selection))
        return tuple(condition_matched(condition, selection)) if satisfied else None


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
            self._sources_met[key] = condition_matches(prepared.source_condition, self._context)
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
                data.get(DEPENDENCY_RULES, []), DependencyRule
            )
            incompatibility_rules = self._load_rules_from_cache(
                data.get(INCOMPATIBILITY_RULES, []), IncompatibilityRule
            )
            order_rules = self._load_rules_from_cache(data.get(ORDER_RULES, []), OrderRule)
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
                prepared_rules[id(rule)] = PreparedRule.of(rule)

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

    @staticmethod
    def _is_source_active(
        rule: DependencyRule | IncompatibilityRule,
        source_ref: ComponentReference,
        selection: Selection,
    ) -> bool:
        """Whether the rule covers the source and the selection meets its source groups."""
        return any(source.covers(source_ref) for source in rule.sources) and condition_matches(
            rule.source_groups or (), selection
        )

    @staticmethod
    def _order_condition(rule: DependencyRule, selection: Selection) -> Condition:
        """Targets that must precede the sources of a dependency.

        An optional dependency is reduced to its selected targets: with none selected,
        nothing has to come first.
        """
        if not rule.optional:
            return rule.target_condition()

        return tuple(
            ComponentGroup(selected, group.operator)
            for group in rule.target_condition()
            if (selected := tuple(group.get_matched_components(selection)))
        )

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

        condition = self._order_condition(rule, order_pass.context)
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
            if condition_matches(condition, preceding):
                continue
            missing = tuple(condition_missing(condition, preceding))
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
            if self._is_source_active(rule, source, selection)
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
            target = rule.target_condition()
            if condition_matches(target, projection.expected) and not condition_matches(
                target, projection.available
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
        """Gather what each editorial entry waits for, then schedule the entries."""
        entries = list(dict.fromkeys(editorial))
        choices = self._selected_options(selection)

        # The selection is fixed during the call: requirements are evaluated once per entry
        selection_context = SelectionContext.of(selection)
        conditions: dict[int, Condition] = {}
        requirements: dict[ComponentReference, list[ComponentGroup]] = {}
        for ref in entries:
            requirements[ref] = []
            for rule in self.ordering_requirements(
                ref, selection_context, choices.get(ref, set())
            ):
                if not rule.implicit_order:
                    continue
                if id(rule) not in conditions:
                    conditions[id(rule)] = self._order_condition(rule, selection_context)
                requirements[ref].extend(conditions[id(rule)])

        return schedule_editorial(
            entries,
            self._explicit_predecessors(entries),
            requirements,
            choices,
            earlier,
            listed_only,
        )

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
