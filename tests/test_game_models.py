"""Sequence and game filters: mod identifiers are matched regardless of their case."""

from pathlib import Path

import pytest

from core.GameManager import GameManager
from core.GameModels import GameDefinition, GameSequence


def _sequence(**filters: object) -> GameSequence:
    return GameSequence.from_dict({"name": "Test", "game": "bg2ee", **filters})


def _game(forced_components: dict[str, list[str]]) -> GameDefinition:
    return GameDefinition.from_dict(
        {
            "id": "test",
            "name": "Test",
            "sequences": [{"game": "bg2ee"}],
            "forced_components": forced_components,
        }
    )


@pytest.mark.parametrize("mod_id", ["DlcMerger", "dlcmerger", "DLCMERGER"])
def test_whitelisted_mod_is_allowed_whatever_its_case(mod_id: str) -> None:
    sequence = _sequence(allowed_mods=["DlcMerger"])

    assert sequence.is_mod_allowed(mod_id)
    assert not sequence.is_mod_allowed("OtherMod")


@pytest.mark.parametrize("mod_id", ["DlcMerger", "dlcmerger", "DLCMERGER"])
def test_blacklisted_mod_is_refused_whatever_its_case(mod_id: str) -> None:
    sequence = _sequence(blocked_mods=["DlcMerger"])

    assert not sequence.is_mod_allowed(mod_id)
    assert sequence.is_mod_allowed("OtherMod")


@pytest.mark.parametrize("mod_id", ["BWS-FR-Fixpack", "bws-fr-fixpack", "BWS-FR-FIXPACK"])
def test_component_filter_applies_whatever_the_mod_case(mod_id: str) -> None:
    sequence = _sequence(allowed_components={"BWS-FR-Fixpack": ["0"]})

    assert sequence.is_component_allowed(mod_id, "0")
    assert not sequence.is_component_allowed(mod_id, "1")
    assert sequence.is_component_allowed("OtherMod", "1")


@pytest.mark.parametrize("mod_id", ["DlcMerger", "dlcmerger", "DLCMERGER"])
def test_forced_component_is_keyed_by_the_lowercase_mod(mod_id: str) -> None:
    game = _game({mod_id: ["1"]})

    assert game.get_forced_components() == ["dlcmerger:1"]


def test_public_filters_keep_their_order_with_lowercase_mod_ids() -> None:
    sequence = _sequence(
        allowed_mods=["WeiDU", "DlcMerger", "EET"],
        blocked_mods=["Soa", "Bg1UB"],
        allowed_components={"EET": ["2", "0"], "DlcMerger": ["1"]},
    )
    game = _game({"WeiDU64": ["0"], "DlcMerger": ["1"]})

    assert sequence.allowed_mods == ("weidu", "dlcmerger", "eet")
    assert sequence.blocked_mods == ("soa", "bg1ub")
    assert list(sequence.allowed_components.items()) == [
        ("eet", ("2", "0")),
        ("dlcmerger", ("1",)),
    ]
    assert game.get_forced_components() == ["weidu64:0", "dlcmerger:1"]


def test_mod_ids_differing_only_by_case_merge_their_components() -> None:
    sequence = _sequence(allowed_components={"DlcMerger": ["1", "0"], "dlcmerger": ["0", "2"]})
    game = _game({"EET": ["0"], "eet": ["0", "1"]})

    assert sequence.allowed_components == {"dlcmerger": ("1", "0", "2")}
    assert game.forced_components == {"eet": ("0", "1")}


def test_missing_filters_allow_everything() -> None:
    sequence = _sequence()

    assert sequence.allowed_mods is None
    assert sequence.blocked_mods is None
    assert sequence.is_mod_allowed("AnyMod")
    assert sequence.is_component_allowed("AnyMod", "7")


def test_empty_mod_lists_mean_no_restriction() -> None:
    sequence = _sequence(allowed_mods=[], blocked_mods=[])

    assert sequence.allowed_mods is None
    assert sequence.blocked_mods is None
    assert sequence.is_mod_allowed("AnyMod")


# ============================================================================
# Executable of the installed game
# ============================================================================


def games_with_executables(tmp_path: Path) -> GameManager:
    """BG2EE requires Baldur.exe; EET installs SoD, then BG2EE last."""
    games = GameManager(tmp_path)
    games.games = {
        "sod": GameDefinition.from_dict(
            {
                "id": "sod",
                "name": "SoD",
                "sequences": [
                    {
                        "game": "sod",
                        "required_files": [
                            {"files": ["chitin.key"]},
                            {"files": ["SiegeOfDragonspear.exe"], "operator": "any"},
                        ],
                    }
                ],
            }
        ),
        "bg2ee": GameDefinition.from_dict(
            {
                "id": "bg2ee",
                "name": "BG2EE",
                "sequences": [
                    {
                        "game": "bg2ee",
                        "required_files": [{"files": ["chitin.key", "Baldur.exe"]}],
                    }
                ],
            }
        ),
    }
    games.games["eet"] = GameDefinition.from_dict(
        {"id": "eet", "name": "EET", "sequences": [{"game": "sod"}, {"game": "bg2ee"}]}
    )
    return games


def test_executable_is_the_one_of_the_game_installed_last(tmp_path: Path) -> None:
    games = games_with_executables(tmp_path)
    folder = tmp_path / "bg2ee"
    folder.mkdir()
    (folder / "chitin.key").touch()
    (folder / "Baldur.exe").touch()

    assert games.find_executable(games.get("eet"), folder) == folder / "Baldur.exe"
    assert games.find_executable(games.get("bg2ee"), folder) == folder / "Baldur.exe"


def test_missing_executable_is_not_guessed(tmp_path: Path) -> None:
    games = games_with_executables(tmp_path)
    folder = tmp_path / "sod"
    folder.mkdir()
    (folder / "chitin.key").touch()

    assert games.find_executable(games.get("sod"), folder) is None


@pytest.mark.parametrize(
    ("orders", "expected"),
    [([[]], False), ([["a:0"], ["b:0"]], False), ([[], ["a:0", "b:0"]], True)],
)
def test_default_order_needs_two_entries_in_a_sequence(
    orders: list[list[str]], expected: bool
) -> None:
    game = GameDefinition.from_dict(
        {
            "id": "test",
            "name": "Test",
            "sequences": [{"game": "bg2ee", "order": order} for order in orders],
        }
    )

    assert game.has_default_order is expected
