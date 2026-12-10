"""Quick installation plan rebuilt from the WeiDU.log of each sequence."""

from pathlib import Path

import pytest

from core.ComponentReference import ComponentReference, IndexManager, ReferenceIndexes
from core.GameModels import GameDefinition
from core.ModManager import ModManager
from core.QuickInstallPlan import QuickInstallPlanner, UnresolvedReason, VersionMismatch
from core.WeiDULogParser import WeiDULogParser

MODS = [
    {
        "id": "core",
        "tp2": "core",
        "version": "v2.0",
        "games": ["trilogy"],
        "components": {"0": {"type": "std"}, "1": {"type": "std"}},
    },
    {
        "id": "late",
        "tp2": "late",
        "version": "1.5",
        "games": ["trilogy"],
        "components": {
            "0": {"type": "std"},
            "choice_0": {"type": "muc", "components": ["10", "11"]},
            "2": {"type": "sub", "prompts": {"1": {"options": ["A", "B"], "default": "B"}}},
        },
    },
    {
        "id": "p!renamed",
        "tp2": "renamed",
        "games": ["trilogy"],
        "components": {"0": {"type": "std"}},
    },
    {
        "id": "discard armor & book casting",
        "tp2": "discard armor & book casting",
        "games": ["trilogy"],
        "components": {"0": {"type": "std"}},
    },
    {
        "id": "weidu64",
        "tp2": "weidu64",
        "games": ["trilogy"],
        "components": {"0": {"type": "std"}},
    },
    {
        "id": "other",
        "tp2": "other",
        "games": ["another_game"],
        "components": {"0": {"type": "std"}},
    },
]

TRILOGY = {
    "id": "trilogy",
    "name": "Trilogy",
    "forced_components": {"weidu64": ["0"], "core": ["1"]},
    "sequences": [
        {"game": "first", "allowed_mods": ["core"]},
        {"game": "second", "blocked_mods": ["core"]},
    ],
}


def refs(*values: str) -> list[ComponentReference]:
    return [ComponentReference.from_string(value) for value in values]


def write_log(path: Path, *lines: str) -> Path:
    path.write_text("// Log of the WeiDU\n" + "\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def indexes() -> ReferenceIndexes:
    indexes = IndexManager.get_indexes()
    for mod_data in MODS:
        ModManager._register_components({"links": {}, **mod_data}, {}, indexes)
    return indexes


@pytest.fixture
def planner(indexes: ReferenceIndexes) -> QuickInstallPlanner:
    return QuickInstallPlanner(GameDefinition.from_dict(TRILOGY), indexes)


def test_each_log_becomes_the_order_of_its_sequence(
    planner: QuickInstallPlanner, tmp_path: Path
) -> None:
    first = write_log(
        tmp_path / "first.log",
        "~CORE/SETUP-CORE.TP2~ #0 #1 // Second: v2.0",
        "~CORE/SETUP-CORE.TP2~ #0 #0 // First: v2.0",
    )
    second = write_log(
        tmp_path / "second.log",
        "~LATE/LATE.TP2~ #1 #11 // Choice B: 1.5",
        "~LATE/LATE.TP2~ #1 #0 // Base: 1.5",
    )

    plan = planner.plan({0: first, 1: second})

    assert plan.orders == {0: refs("core:1", "core:0"), 1: refs("late:11", "late:0")}
    assert plan.install_order() == {0: ["core:1", "core:0"], 1: ["late:11", "late:0"]}
    assert plan.selected_components() == ["core:0", "core:1", "late:0", "late:11", "weidu64:0"]
    assert not plan.unresolved
    assert not plan.version_mismatches


def test_unknown_and_out_of_sequence_entries_are_left_out(
    planner: QuickInstallPlanner, tmp_path: Path
) -> None:
    second = write_log(
        tmp_path / "second.log",
        "~GONE/GONE.TP2~ #0 #0 // Removed mod",
        "~CORE/CORE.TP2~ #0 #0 // Not in this sequence",
        "~OTHER/OTHER.TP2~ #0 #0 // Another game",
        "~LATE/LATE.TP2~ #0 #0 // Kept",
        "~LATE/LATE.TP2~ #0 #99 // Numbered by another version",
    )

    plan = planner.plan({1: second})

    reasons = {str(item.entry.component_id): item.reason for item in plan.unresolved}
    assert reasons == {
        "gone:0": UnresolvedReason.UNKNOWN_MOD,
        "core:0": UnresolvedReason.OUT_OF_SEQUENCE,
        "other:0": UnresolvedReason.UNSUPPORTED_BY_GAME,
        "late:99": UnresolvedReason.UNKNOWN_COMPONENT,
    }
    assert plan.orders == {0: [], 1: refs("late:0")}
    assert plan.selected_components() == ["late:0", "weidu64:0"]


def test_mod_whose_tp2_lies_at_the_game_root_is_named_without_setup_prefix(
    planner: QuickInstallPlanner, tmp_path: Path
) -> None:
    second = write_log(tmp_path / "second.log", "~SETUP-LATE.TP2~ #0 #99 // Old number")

    plan = planner.plan({1: second})

    (group,) = plan.unresolved_by_mod()
    assert (group.mod_id, group.reason) == ("late", UnresolvedReason.UNKNOWN_COMPONENT)


def test_renamed_mod_folder_is_found_by_its_tp2(
    planner: QuickInstallPlanner, tmp_path: Path
) -> None:
    second = write_log(tmp_path / "second.log", "~RENAMED/SETUP-RENAMED.TP2~ #0 #0 // Renamed")

    plan = planner.plan({1: second})

    assert plan.orders[1] == refs("p!renamed:0")
    assert not plan.unresolved


def test_tp2_named_with_spaces_and_symbols_is_found(
    planner: QuickInstallPlanner, tmp_path: Path
) -> None:
    second = write_log(
        tmp_path / "second.log",
        "~DISCARD ARMOR & BOOK CASTING/SETUP-DISCARD ARMOR & BOOK CASTING.TP2~ #0 #0 // Spells",
    )

    plan = planner.plan({1: second})

    assert plan.orders[1] == refs("discard armor & book casting:0")
    assert not plan.unresolved


def test_unanswered_prompt_gets_its_default_answer(
    planner: QuickInstallPlanner, tmp_path: Path
) -> None:
    second = write_log(tmp_path / "second.log", "~LATE/LATE.TP2~ #0 #2 // With a prompt: 1.5")

    plan = planner.plan({1: second})

    assert plan.orders[1] == refs("late:2")
    assert plan.defaulted_prompts == set(refs("late:2.1"))
    assert plan.selected_components() == ["late:2", "late:2.1.B", "weidu64:0"]
    assert not plan.unresolved


def test_version_differing_from_the_catalogue_is_reported(
    planner: QuickInstallPlanner, tmp_path: Path
) -> None:
    first = write_log(tmp_path / "first.log", "~CORE/CORE.TP2~ #0 #0 // Core: V1.9")
    second = write_log(tmp_path / "second.log", "~LATE/LATE.TP2~ #0 #0 // Late: Base: v1.5")

    plan = planner.plan({0: first, 1: second})

    assert plan.version_mismatches == [VersionMismatch("core", "V1.9", "v2.0")]


def test_unreadable_log_is_an_error(planner: QuickInstallPlanner, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        planner.plan({0: tmp_path / "missing.log"})


def test_log_of_an_unknown_sequence_is_refused(
    planner: QuickInstallPlanner, tmp_path: Path
) -> None:
    with pytest.raises(ValueError):
        planner.plan({2: write_log(tmp_path / "third.log")})


@pytest.mark.parametrize(
    ("description", "version"),
    [
        ("Ascension: v2.0", "v2.0"),
        ("Group -> Tweak: Subtitle: 1.5", "1.5"),
        ("Tweaks: Something", ""),
        ("No version", ""),
        ("", ""),
    ],
)
def test_logged_version_ends_the_description(
    tmp_path: Path, description: str, version: str
) -> None:
    log = write_log(tmp_path / "WeiDU.log", f"~MOD/MOD.TP2~ #0 #0 // {description}".rstrip())

    [entry] = WeiDULogParser().parse_file(log, strict=True).entries

    assert entry.version == version


def test_weidu_forced_by_the_game_is_selected_but_never_ordered(
    planner: QuickInstallPlanner, tmp_path: Path
) -> None:
    first = write_log(tmp_path / "first.log", "~CORE/CORE.TP2~ #0 #0 // Core: v2.0")

    plan = planner.plan({0: first})

    # Other forced components are left to the logs, which are trusted
    assert plan.selected_components() == ["core:0", "weidu64:0"]
    assert plan.orders == {0: refs("core:0"), 1: []}


def test_unresolved_entries_are_grouped_by_mod_in_log_order(
    planner: QuickInstallPlanner, tmp_path: Path
) -> None:
    second = write_log(
        tmp_path / "second.log",
        "~SETUP-GONE/SETUP-GONE.TP2~ #0 #3 // Removed: Part: v2.0",
        "~LATE/LATE.TP2~ #0 #0 // Kept",
        "~SETUP-GONE/SETUP-GONE.TP2~ #0 #1 // Removed too: v2.0",
        "~OTHER/OTHER.TP2~ #0 #0 // Another game",
    )

    plan = planner.plan({1: second})

    groups = plan.unresolved_by_mod()
    assert [(group.mod_id, group.reason) for group in groups] == [
        ("gone", UnresolvedReason.UNKNOWN_MOD),
        ("other", UnresolvedReason.UNSUPPORTED_BY_GAME),
    ]
    gone = groups[0]
    assert gone.sequence_index == 1
    assert (gone.tp2_path, gone.version) == ("SETUP-GONE/SETUP-GONE.TP2", "v2.0")
    assert [entry.component_name for entry in gone.entries] == ["Removed: Part", "Removed too"]
    assert groups[1].version == ""
    assert plan.selected_components() == ["late:0", "weidu64:0"]
