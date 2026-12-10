"""Installation plan of the quick mode, rebuilt from the WeiDU.log of each sequence.

The logs are trusted: catalogue rules (dependencies, conflicts, order) are not
checked, the order of each log is the installation order of its sequence. Only
entries that cannot be installed at all are reported; they are left out of the
plan, which never waits for them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import logging
from pathlib import Path

from constants import WEIDU_SETUP_PREFIX
from core.ComponentReference import ComponentReference, ReferenceIndexes
from core.GameModels import GameDefinition, GameSequence
from core.InstallSequences import WEIDU_MOD_IDS
from core.Mod import Mod
from core.SelectionCascade import SelectionCascade, SelectionConstraints
from core.SelectionImport import SelectionImport
from core.WeiDULogParser import WeiDULogEntry, WeiDULogParser

logger = logging.getLogger(__name__)

# Prefix some versions carry ("v1.2"), ignored when comparing them
VERSION_PREFIX = "v"


def logged_component_id(entry: WeiDULogEntry) -> str:
    """Reference of a logged component, as the catalogue would name it."""
    return entry.component_id.removeprefix(WEIDU_SETUP_PREFIX)


def versions_differ(logged: str, catalogue: str) -> bool:
    """Whether a logged version differs from the catalogue one, both known."""
    if not logged or not catalogue:
        return False
    return _normalized_version(logged) != _normalized_version(catalogue)


def _normalized_version(version: str) -> str:
    return version.strip().lower().removeprefix(VERSION_PREFIX)


def logged_mod_id(entry: WeiDULogEntry) -> str:
    """Identifier of a logged mod, as the catalogue would name it: "bg1aerie" for
    a TP2 at the root of the game ("SETUP-BG1AERIE.TP2") as for one in its folder."""
    return logged_component_id(entry).partition(":")[0]


class UnresolvedReason(Enum):
    """Why an entry of a WeiDU.log cannot be installed."""

    # The catalogue has no such mod
    UNKNOWN_MOD = "unknown_mod"
    # The catalogue has the mod, but no component of this number in its version
    UNKNOWN_COMPONENT = "unknown_component"
    AMBIGUOUS = "ambiguous"
    OUT_OF_SEQUENCE = "out_of_sequence"
    UNSUPPORTED_BY_GAME = "unsupported_by_game"


@dataclass(frozen=True, slots=True)
class UnresolvedEntry:
    """Entry of a WeiDU.log left out of the plan."""

    sequence_index: int
    entry: WeiDULogEntry
    reason: UnresolvedReason

    @property
    def mod_id(self) -> str:
        return logged_mod_id(self.entry)


@dataclass(frozen=True, slots=True)
class UnresolvedMod:
    """Entries of one mod left out of a sequence for the same reason, in log order."""

    sequence_index: int
    reason: UnresolvedReason
    entries: tuple[WeiDULogEntry, ...]

    @property
    def mod_id(self) -> str:
        return logged_mod_id(self.entries[0])

    @property
    def tp2_path(self) -> str:
        return self.entries[0].tp2_path

    @property
    def version(self) -> str:
        """Version the log records for the mod, empty when none is recorded."""
        return next((entry.version for entry in self.entries if entry.version), "")


@dataclass(frozen=True, slots=True)
class VersionMismatch:
    """Mod logged with another version than the one the catalogue installs."""

    mod_id: str
    logged_version: str
    catalogue_version: str


@dataclass
class QuickInstallPlan:
    """Selection and order of every sequence, with what the summary reports.

    Attributes:
        selection: Selected references, cascade included (parents, default answers)
        orders: Components of each sequence in installation order
        unresolved: Entries left out of the selection and of the orders
        defaulted_prompts: SUB prompts the logs do not answer, given their default answer
        version_mismatches: Mods whose logged version differs from the catalogue one
    """

    selection: set[ComponentReference] = field(default_factory=set)
    orders: dict[int, list[ComponentReference]] = field(default_factory=dict)
    unresolved: list[UnresolvedEntry] = field(default_factory=list)
    defaulted_prompts: set[ComponentReference] = field(default_factory=set)
    version_mismatches: list[VersionMismatch] = field(default_factory=list)

    @property
    def component_count(self) -> int:
        return sum(len(order) for order in self.orders.values())

    @property
    def mod_ids(self) -> set[str]:
        return {reference.mod_id for order in self.orders.values() for reference in order}

    def unresolved_by_mod(self) -> list[UnresolvedMod]:
        """Unresolved entries grouped by sequence, reason and mod, in log order."""
        groups: dict[tuple[int, UnresolvedReason, str], list[WeiDULogEntry]] = {}
        for item in self.unresolved:
            key = (item.sequence_index, item.reason, item.mod_id)
            groups.setdefault(key, []).append(item.entry)
        return [
            UnresolvedMod(index, reason, tuple(entries))
            for (index, reason, _), entries in groups.items()
        ]

    def selected_components(self) -> list[str]:
        """Selection in the format saved by the selection page: installable references."""
        return sorted(
            str(reference)
            for reference in self.selection
            if not reference.is_mod() and not reference.is_muc() and not reference.is_sub()
        )

    def install_order(self) -> dict[int, list[str]]:
        """Orders in the format saved by the order page."""
        return {
            index: [str(reference) for reference in order]
            for index, order in self.orders.items()
        }


class QuickInstallPlanner:
    """Builds a quick installation plan from one WeiDU.log per sequence of a game."""

    def __init__(self, game: GameDefinition, indexes: ReferenceIndexes) -> None:
        self._game = game
        self._indexes = indexes

    def plan(self, logs: dict[int, Path]) -> QuickInstallPlan:
        """Plan the installation of the components listed by the logs.

        Args:
            logs: WeiDU.log of each sequence, by sequence index

        Returns:
            The plan; a sequence without log gets an empty order

        Raises:
            ValueError: A sequence index does not exist for the game
            OSError: A log cannot be read
        """
        unknown_sequences = set(logs) - set(range(self._game.sequence_count))
        if unknown_sequences:
            raise ValueError(f"Unknown sequences for {self._game.id}: {unknown_sequences}")

        plan = QuickInstallPlan(
            orders={index: [] for index in range(self._game.sequence_count)}
        )
        cascade = SelectionCascade(self._indexes, plan.selection, self._constraints())
        logged_versions: dict[str, str] = {}

        for index, log_path in sorted(logs.items()):
            entries = WeiDULogParser().parse_file(log_path, strict=True).entries
            logger.info(
                "Planning sequence %d from %s: %d entries", index, log_path, len(entries)
            )
            self._plan_sequence(plan, cascade, index, entries)
            for entry in entries:
                if entry.version:
                    logged_versions.setdefault(logged_mod_id(entry), entry.version)

        self._select_weidu(cascade)
        plan.version_mismatches = self._version_mismatches(plan, logged_versions)
        logger.info(
            "Quick plan: %d components, %d unresolved, %d prompts answered by default",
            plan.component_count,
            len(plan.unresolved),
            len(plan.defaulted_prompts),
        )
        return plan

    def _select_weidu(self, cascade: SelectionCascade) -> None:
        """Select the WeiDU binary the game forces: no WeiDU.log lists it, yet its
        archive is prepared before any mod. It is never part of an order."""
        for reference in ComponentReference.from_string_list(
            self._game.get_forced_components()
        ):
            if reference.mod_id in WEIDU_MOD_IDS:
                cascade.select(reference)

    def _constraints(self) -> SelectionConstraints:
        return SelectionConstraints(
            self._game.id, frozenset(self._game.get_forced_components())
        )

    # ========================================
    # One sequence
    # ========================================

    def _plan_sequence(
        self,
        plan: QuickInstallPlan,
        cascade: SelectionCascade,
        index: int,
        entries: list[WeiDULogEntry],
    ) -> None:
        """Select and order the entries of one log, in the order of the log."""
        entries = [entry for entry in entries if entry.mod_name not in WEIDU_MOD_IDS]
        component_ids = [logged_component_id(entry) for entry in entries]
        report = SelectionImport.reconcile(component_ids, self._indexes)
        plan.defaulted_prompts.update(report.unanswered)

        sequence = self._game.sequences[index]
        order = plan.orders[index]
        for entry, component_id in zip(entries, component_ids, strict=True):
            reason = self._place(cascade, sequence, report, component_id, order)
            if reason is not None:
                plan.unresolved.append(UnresolvedEntry(index, entry, reason))
                logger.warning("Unresolved %s in sequence %d: %s", entry, index, reason.value)

    def _place(
        self,
        cascade: SelectionCascade,
        sequence: GameSequence,
        report: SelectionImport,
        component_id: str,
        order: list[ComponentReference],
    ) -> UnresolvedReason | None:
        """Select a logged component and append it to the order; the reason when it cannot be."""
        if component_id in report.missing:
            mod = self._indexes.resolve(
                ComponentReference.for_mod(component_id.partition(":")[0])
            )
            if isinstance(mod, Mod):
                return UnresolvedReason.UNKNOWN_COMPONENT
            return UnresolvedReason.UNKNOWN_MOD

        # Competing answers of one choice are reported under their catalogue reference
        reference = report.remapped.get(component_id) or ComponentReference.from_string(
            component_id
        )
        if component_id in report.ambiguous or str(reference) in report.ambiguous:
            return UnresolvedReason.AMBIGUOUS

        if reference in order:
            return None

        if not sequence.is_mod_allowed(reference.mod_id) or not sequence.is_component_allowed(
            reference.mod_id, reference.get_base_component_key()
        ):
            return UnresolvedReason.OUT_OF_SEQUENCE

        if not cascade.select(reference):
            return UnresolvedReason.UNSUPPORTED_BY_GAME

        order.append(reference)
        return None

    # ========================================
    # Versions
    # ========================================

    def _version_mismatches(
        self, plan: QuickInstallPlan, logged_versions: dict[str, str]
    ) -> list[VersionMismatch]:
        """Mods of the plan whose logged version differs from the catalogue one.

        Logged versions are keyed by logged mod id, which is the catalogue id of
        every mod but a renamed one: those are not compared.
        """
        mismatches = []
        for mod_id in sorted(plan.mod_ids):
            logged = logged_versions.get(mod_id)
            mod = self._indexes.resolve(ComponentReference.for_mod(mod_id))
            if not logged or not isinstance(mod, Mod):
                continue
            if versions_differ(logged, mod.version):
                mismatches.append(VersionMismatch(mod_id, logged, mod.version))
        return mismatches
