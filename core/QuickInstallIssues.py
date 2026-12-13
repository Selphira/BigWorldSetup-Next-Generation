"""Issues of a quick installation plan, one row each, as its summary lists them.

Entries left out come first, in log order, then the warnings. A mod missing
from the catalogue takes one row per sequence, whatever its number of
components; a mod of the catalogue takes one row per component left out.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from core.ComponentReference import ComponentReference
from core.CustomArchiveImporter import MissingMod, missing_mods
from core.GameModels import GameDefinition
from core.Mod import ModLookup
from core.QuickInstallPlan import (
    QuickInstallPlan,
    UnresolvedMod,
    UnresolvedReason,
    VersionMismatch,
    versions_differ,
)
from core.WeiDULogParser import WeiDULogEntry


class IssueSeverity(Enum):
    """Whether an issue leaves something out or only warns."""

    ERROR = "error"
    WARNING = "warning"


class IssueCause(Enum):
    """Why a row is listed: an unresolved reason, or a warning."""

    UNKNOWN_MOD = UnresolvedReason.UNKNOWN_MOD.value
    UNKNOWN_COMPONENT = UnresolvedReason.UNKNOWN_COMPONENT.value
    AMBIGUOUS = UnresolvedReason.AMBIGUOUS.value
    OUT_OF_SEQUENCE = UnresolvedReason.OUT_OF_SEQUENCE.value
    UNSUPPORTED_BY_GAME = UnresolvedReason.UNSUPPORTED_BY_GAME.value
    VERSION_MISMATCH = "version_mismatch"
    DEFAULT_ANSWER = "default_answer"


@dataclass(frozen=True, slots=True)
class IssueMod:
    """Mod of an issue, as the catalogue names it, or as the log records it.

    Attributes:
        name: Catalogue name, or the TP2 path of the log for a mod missing from the catalogue
        version: Version the catalogue installs, empty when unknown
        logged_version: Version of the log, only when it differs from the catalogue one
    """

    name: str
    version: str = ""
    logged_version: str = ""


@dataclass(frozen=True, slots=True)
class QuickIssue:
    """One row of the issues of a plan.

    Attributes:
        game: Game of the sequence whose log holds the entry, empty for a whole mod
        component_number: Number of the logged component, or the prompt answered by
            default; empty for a whole mod
        component_name: Name the log gives the component
        missing_mod: Mod whose archive the user may provide, on its first row only
    """

    severity: IssueSeverity
    cause: IssueCause
    game: str
    mod: IssueMod
    component_number: str = ""
    component_name: str = ""
    missing_mod: MissingMod | None = None


def quick_issues(
    plan: QuickInstallPlan, game: GameDefinition, catalogue: ModLookup
) -> list[QuickIssue]:
    """Rows of the issues of a plan: entries left out, then warnings."""
    return _QuickIssueBuilder(plan, game, catalogue).build()


class _QuickIssueBuilder:
    """Builds the rows of one plan, offering each missing archive once."""

    def __init__(
        self, plan: QuickInstallPlan, game: GameDefinition, catalogue: ModLookup
    ) -> None:
        self._plan = plan
        self._game = game
        self._catalogue = catalogue
        self._missing = missing_mods(plan, game, catalogue)
        self._logged_versions = {
            mismatch.mod_id: mismatch.logged_version for mismatch in plan.version_mismatches
        }

    def build(self) -> list[QuickIssue]:
        issues: list[QuickIssue] = []
        for group in self._plan.unresolved_by_mod():
            issues += self._unresolved(group)
        issues += [
            self._version_mismatch(mismatch) for mismatch in self._plan.version_mismatches
        ]
        issues += [
            self._default_answer(prompt)
            for prompt in sorted(self._plan.defaulted_prompts, key=str)
        ]
        return issues

    # ========================================
    # Rows
    # ========================================

    def _unresolved(self, group: UnresolvedMod) -> list[QuickIssue]:
        game = self._game.sequences[group.sequence_index].game
        cause = IssueCause(group.reason.value)
        # Each missing archive is offered once, even when several sequences install its mod
        missing_mod = self._missing.pop(group.mod_id, None)

        if group.reason is UnresolvedReason.UNKNOWN_MOD:
            mod = IssueMod(group.tp2_path)
            return [QuickIssue(IssueSeverity.ERROR, cause, game, mod, missing_mod=missing_mod)]

        mod = self._mod(group.mod_id, group.entries[0])
        issues = []
        for entry in group.entries:
            issues.append(
                QuickIssue(
                    IssueSeverity.ERROR,
                    cause,
                    game,
                    mod,
                    entry.component_number,
                    entry.component_name,
                    missing_mod,
                )
            )
            missing_mod = None
        return issues

    def _version_mismatch(self, mismatch: VersionMismatch) -> QuickIssue:
        mod = self._catalogue.get_mod_by_id(mismatch.mod_id)
        return QuickIssue(
            IssueSeverity.WARNING,
            IssueCause.VERSION_MISMATCH,
            "",
            IssueMod(
                (mod.name or mod.id) if mod else mismatch.mod_id,
                mismatch.catalogue_version,
                mismatch.logged_version,
            ),
        )

    def _default_answer(self, prompt: ComponentReference) -> QuickIssue:
        return QuickIssue(
            IssueSeverity.WARNING,
            IssueCause.DEFAULT_ANSWER,
            "",
            self._mod(prompt.mod_id, None),
            str(prompt).partition(":")[2],
        )

    def _mod(self, mod_id: str, entry: WeiDULogEntry | None) -> IssueMod:
        """The catalogue mod, else the mod as its log entry records it."""
        mod = self._catalogue.get_mod_by_id(mod_id)
        if mod is None:
            return IssueMod(entry.tp2_path if entry else mod_id)

        logged = (entry.version if entry else "") or self._logged_versions.get(mod_id, "")
        if not versions_differ(logged, mod.version):
            logged = ""
        return IssueMod(mod.name or mod.id, mod.version, logged)
