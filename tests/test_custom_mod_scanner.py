"""The scan of the game folders turns the extracted mods missing from the catalogue into custom mods."""

import json
from pathlib import Path

import pytest

from constants import TP2_RULE_ORIGIN
from core.CustomModScanner import (
    CataloguedDefinition,
    CustomModScanner,
    ScanCancelled,
    ScanFailureReason,
)

GAME = "bg2ee"


def write_tp2(folder: Path, file_name: str, components: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    tp2_path = folder / file_name
    tp2_path.write_text(f"BACKUP ~backup~\nAUTHOR ~author~\n{components}", encoding="utf-8")
    return tp2_path


def write_definition(path: Path, definition: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(definition), encoding="utf-8")
    return path


def read_definition(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def game_dir(tmp_path: Path) -> Path:
    return tmp_path / "game"


@pytest.fixture
def official_dir(tmp_path: Path) -> Path:
    path = tmp_path / "mods"
    path.mkdir()
    return path


@pytest.fixture
def custom_dir(tmp_path: Path) -> Path:
    path = tmp_path / "custom"
    path.mkdir()
    return path


def scanner(
    game_dir: Path,
    official_dir: Path,
    custom_dir: Path,
    catalogued: dict[str, CataloguedDefinition] | None = None,
) -> CustomModScanner:
    return CustomModScanner(
        [game_dir],
        GAME,
        catalogued or {},
        [official_dir, custom_dir],
        custom_dir,
    )


# ========================================
# DISCOVERY
# ========================================


def test_mods_are_found_at_the_root_and_in_their_own_subfolder(
    game_dir: Path, official_dir: Path, custom_dir: Path
) -> None:
    write_tp2(game_dir / "Alpha", "setup-alpha.tp2", "BEGIN ~Main~\n")
    write_tp2(game_dir, "setup-Beta.tp2", "BEGIN ~Main~\n")
    write_tp2(game_dir / "misplaced", "other.tp2", "BEGIN ~Main~\n")
    write_tp2(game_dir / "deep" / "gamma", "gamma.tp2", "BEGIN ~Main~\n")
    write_tp2(game_dir, "bws-dwn-bg2ee.tp2", "BEGIN ~Main~\n")

    found = scanner(game_dir, official_dir, custom_dir).find_tp2_files()

    assert sorted(item.mod_key for item in found) == ["alpha", "beta"]


# ========================================
# ADDITION
# ========================================


def test_new_mod_becomes_a_custom_definition_of_the_current_game(
    game_dir: Path, official_dir: Path, custom_dir: Path
) -> None:
    write_tp2(game_dir / "alpha", "alpha.tp2", "BEGIN ~Main~\nBEGIN ~Extra~\n")
    (game_dir / "alpha" / "alpha.ini").write_text(
        "[Metadata]\nName = Alpha Mod\nDescription = Adds a quest\nType = Quest, unknown\n",
        encoding="utf-8",
    )

    report = scanner(game_dir, official_dir, custom_dir).scan()

    definition = read_definition(custom_dir / "alpha.json")
    assert [mod.mod_id for mod in report.added] == ["alpha"]
    assert report.added[0].component_count == 2
    assert definition["name"] == "Alpha Mod"
    assert definition["games"] == [GAME]
    assert definition["categories"] == ["custom", "quest"]
    assert definition["custom"] is True
    assert definition["safe"] == 1
    assert definition["translations"] == {
        "en_US": {"description": "Adds a quest", "components": {"0": "Main", "1": "Extra"}}
    }
    assert set(definition["components"]) == {"0", "1"}


def test_official_mod_is_counted_and_left_untouched(
    game_dir: Path, official_dir: Path, custom_dir: Path
) -> None:
    official = write_definition(official_dir / "alpha.json", {"name": "Alpha", "tp2": "alpha"})
    write_tp2(game_dir / "alpha", "alpha.tp2", "BEGIN ~Main~\n")

    report = scanner(
        game_dir, official_dir, custom_dir, {"alpha": CataloguedDefinition(official, False)}
    ).scan()

    assert report.known_count == 1
    assert report.changed_mod_ids == []
    assert read_definition(official) == {"name": "Alpha", "tp2": "alpha"}
    assert not (custom_dir / "alpha.json").exists()


def test_requirement_between_found_mods_becomes_a_rule_whatever_the_scan_order(
    game_dir: Path, official_dir: Path, custom_dir: Path
) -> None:
    write_tp2(
        game_dir / "alpha",
        "alpha.tp2",
        "BEGIN ~Main~ REQUIRE_COMPONENT ~zeta.tp2~ ~0~ ~Needs zeta~\n",
    )
    write_tp2(game_dir / "zeta", "zeta.tp2", "BEGIN ~Main~\n")

    scanner(game_dir, official_dir, custom_dir).scan()

    dependencies = read_definition(custom_dir / "alpha.json")["rules"]["dependencies"]
    assert [rule["origin"] for rule in dependencies] == [TP2_RULE_ORIGIN]
    assert "zeta(0)" in dependencies[0]["rule"]


# ========================================
# UPDATE OF CUSTOM MODS
# ========================================


def test_catalogued_custom_mod_is_updated_from_its_tp2(
    game_dir: Path, official_dir: Path, custom_dir: Path
) -> None:
    stored = write_definition(
        custom_dir / "alpha.json",
        {
            "name": "My Alpha",
            "version": "1",
            "tp2": "alpha",
            "games": ["bgee"],
            "categories": ["npc"],
            "components": {"0": {"type": "std"}},
        },
    )
    write_tp2(game_dir / "alpha", "alpha.tp2", "BEGIN ~Main~\nBEGIN ~New~\n")
    catalogued = {"alpha": CataloguedDefinition(stored, True)}

    report = scanner(game_dir, official_dir, custom_dir, catalogued).scan()

    definition = read_definition(stored)
    assert [mod.mod_id for mod in report.updated] == ["alpha"]
    assert report.added == []
    assert definition["name"] == "My Alpha"
    assert set(definition["components"]) == {"0", "1"}
    assert set(definition["games"]) >= {"bgee", GAME}
    assert definition["categories"] == ["npc", "custom"]


def test_ini_name_and_description_prevail_over_the_stored_ones_of_a_custom_mod(
    game_dir: Path, official_dir: Path, custom_dir: Path
) -> None:
    stored = write_definition(
        custom_dir / "alpha.json",
        {
            "name": "Old name",
            "tp2": "alpha",
            "components": {"0": {"type": "std"}},
            "translations": {"fr_FR": {"description": "Ancienne", "components": {}}},
        },
    )
    write_tp2(game_dir / "alpha", "alpha.tp2", "BEGIN ~Main~\n")
    (game_dir / "alpha" / "alpha.ini").write_text(
        "[Metadata]\nName = New name\nDescription = New description\n", encoding="utf-8"
    )
    catalogued = {"alpha": CataloguedDefinition(stored, True)}

    scanner(game_dir, official_dir, custom_dir, catalogued).scan()

    definition = read_definition(stored)
    assert definition["name"] == "New name"
    assert {
        language: translation["description"]
        for language, translation in definition["translations"].items()
    } == {"fr_FR": "New description", "en_US": "New description"}


def test_custom_mod_already_up_to_date_is_counted_as_known(
    game_dir: Path, official_dir: Path, custom_dir: Path
) -> None:
    write_tp2(game_dir / "alpha", "alpha.tp2", "BEGIN ~Main~\n")
    scanner(game_dir, official_dir, custom_dir).scan()
    stored = custom_dir / "alpha.json"
    catalogued = {"alpha": CataloguedDefinition(stored, True)}

    report = scanner(game_dir, official_dir, custom_dir, catalogued).scan()

    assert report.changed_mod_ids == []
    assert report.known_count == 1


def test_unreadable_custom_definition_is_kept_and_reported(
    game_dir: Path, official_dir: Path, custom_dir: Path
) -> None:
    stored = custom_dir / "alpha.json"
    stored.write_text("{broken", encoding="utf-8")
    write_tp2(game_dir / "alpha", "alpha.tp2", "BEGIN ~Main~\n")

    report = scanner(game_dir, official_dir, custom_dir).scan()

    assert [failure.reason for failure in report.failures] == [
        ScanFailureReason.UNREADABLE_DEFINITION
    ]
    assert stored.read_text(encoding="utf-8") == "{broken"


# ========================================
# FAILURES AND CANCELLATION
# ========================================


def test_tp2_without_component_is_reported_and_not_added(
    game_dir: Path, official_dir: Path, custom_dir: Path
) -> None:
    write_tp2(game_dir / "empty", "empty.tp2", "")
    write_tp2(game_dir / "alpha", "alpha.tp2", "BEGIN ~Main~\n")

    report = scanner(game_dir, official_dir, custom_dir).scan()

    assert [(failure.tp2_name, failure.reason) for failure in report.failures] == [
        ("empty", ScanFailureReason.UNPARSABLE_TP2)
    ]
    assert report.changed_mod_ids == ["alpha"]
    assert not (custom_dir / "empty.json").exists()


def test_cancelled_scan_writes_no_definition(
    game_dir: Path, official_dir: Path, custom_dir: Path
) -> None:
    write_tp2(game_dir / "alpha", "alpha.tp2", "BEGIN ~Main~\n")
    write_tp2(game_dir / "beta", "beta.tp2", "BEGIN ~Main~\n")
    analysed: list[str] = []

    with pytest.raises(ScanCancelled):
        scanner(game_dir, official_dir, custom_dir).scan(
            progress=lambda current, total, name: analysed.append(name),
            is_cancelled=lambda: len(analysed) == 1,
        )

    assert list(custom_dir.glob("*.json")) == []


def test_progress_reports_each_analysed_mod_then_the_end(
    game_dir: Path, official_dir: Path, custom_dir: Path
) -> None:
    write_tp2(game_dir / "alpha", "alpha.tp2", "BEGIN ~Main~\n")
    write_tp2(game_dir / "beta", "beta.tp2", "BEGIN ~Main~\n")
    steps: list[tuple[int, int, str]] = []

    scanner(game_dir, official_dir, custom_dir).scan(
        progress=lambda current, total, name: steps.append((current, total, name))
    )

    assert steps == [(0, 2, "alpha"), (1, 2, "beta"), (2, 2, "")]
