"""Rows of the quick summary table: entries left out first, then warnings."""

from core.ComponentReference import ComponentReference
from core.GameModels import GameDefinition
from core.Mod import Mod
from core.QuickInstallIssues import IssueCause, IssueMod, IssueSeverity, quick_issues
from core.QuickInstallPlan import (
    QuickInstallPlan,
    UnresolvedEntry,
    UnresolvedReason,
    VersionMismatch,
)
from core.WeiDULogParser import WeiDULogEntry
from tests.conftest import ModCatalogue

TRILOGY = GameDefinition.from_dict(
    {"id": "eet", "name": "EET", "sequences": [{"game": "sod"}, {"game": "bg2ee"}]}
)


def catalogue_mod(mod_id: str, **fields: object) -> Mod:
    return Mod({"id": mod_id, "name": mod_id.title(), "links": {}, "components": {}, **fields})


def unresolved(
    sequence: int, tp2: str, number: str, reason: UnresolvedReason, description: str = ""
) -> UnresolvedEntry:
    line = f"~{tp2}~ #0 #{number} // {description}"
    mod_name = tp2.lower().partition("/")[0].removesuffix(".tp2")
    entry = WeiDULogEntry(mod_name, mod_name, tp2, number, "0", line, 1, description)
    return UnresolvedEntry(sequence, entry, reason)


def test_missing_mod_takes_one_row_offering_its_archive_once() -> None:
    plan = QuickInstallPlan(
        unresolved=[
            unresolved(0, "GONE/GONE.TP2", "0", UnresolvedReason.UNKNOWN_MOD),
            unresolved(0, "GONE/GONE.TP2", "1", UnresolvedReason.UNKNOWN_MOD),
            unresolved(1, "GONE/GONE.TP2", "2", UnresolvedReason.UNKNOWN_MOD),
        ]
    )

    first, second = quick_issues(plan, TRILOGY, ModCatalogue([]))

    assert (first.game, first.mod, first.component_number) == (
        "sod",
        IssueMod("GONE/GONE.TP2"),
        "",
    )
    assert first.cause is IssueCause.UNKNOWN_MOD
    assert first.missing_mod is not None
    assert first.missing_mod.games == ("sod", "bg2ee")
    assert second.game == "bg2ee"
    assert second.missing_mod is None


def test_catalogue_mod_takes_one_row_per_component_with_both_versions() -> None:
    catalogue = ModCatalogue([catalogue_mod("bg1aerie", version="2.5")])
    plan = QuickInstallPlan(
        unresolved=[
            unresolved(
                0,
                "SETUP-BG1AERIE.TP2",
                "0",
                UnresolvedReason.UNKNOWN_COMPONENT,
                "Aerie for BG:EE: v2.4",
            ),
            unresolved(0, "SETUP-BG1AERIE.TP2", "1", UnresolvedReason.UNKNOWN_COMPONENT),
        ]
    )

    issues = quick_issues(plan, TRILOGY, catalogue)

    assert [(issue.component_number, issue.component_name) for issue in issues] == [
        ("0", "Aerie for BG:EE"),
        ("1", ""),
    ]
    assert issues[0].mod == IssueMod("Bg1Aerie", "2.5", "v2.4")
    assert issues[0].cause is IssueCause.UNKNOWN_COMPONENT
    # An official mod is never replaced by a user archive
    assert all(issue.missing_mod is None for issue in issues)


def test_warnings_follow_the_entries_left_out() -> None:
    catalogue = ModCatalogue([catalogue_mod("late", version="1.0"), catalogue_mod("core")])
    plan = QuickInstallPlan(
        unresolved=[unresolved(1, "CORE/CORE.TP2", "0", UnresolvedReason.OUT_OF_SEQUENCE)],
        version_mismatches=[VersionMismatch("late", "0.9", "1.0")],
        defaulted_prompts={ComponentReference.from_string("core:3.1")},
    )

    issues = quick_issues(plan, TRILOGY, catalogue)

    assert [(issue.severity, issue.cause) for issue in issues] == [
        (IssueSeverity.ERROR, IssueCause.OUT_OF_SEQUENCE),
        (IssueSeverity.WARNING, IssueCause.VERSION_MISMATCH),
        (IssueSeverity.WARNING, IssueCause.DEFAULT_ANSWER),
    ]
    assert issues[1].mod == IssueMod("Late", "1.0", "0.9")
    assert issues[2].component_number == "3.1"
