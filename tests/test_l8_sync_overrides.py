"""L8: the overrides file gathers the pins written by mod_sync and the LCC corrections edited by hand."""

from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

from util.mod_sync.sources.github_recipes import (
    DirectPin,
    GitHubRecipe,
    GitHubRecipes,
    RecipeMode,
)
from util.mod_sync.sources.sync_overrides import LccOverrides, OverridesFile

ARCHIVE_URL = "https://example.org/files/demo.zip"


def write_overrides(path: Path, overrides: object) -> None:
    path.write_text(json.dumps(overrides), encoding="utf-8")


def test_missing_file_has_no_override(tmp_path: Path) -> None:
    overrides_file = OverridesFile(tmp_path / "overrides.json")

    assert LccOverrides.load(overrides_file) == LccOverrides()
    assert GitHubRecipes(tmp_path / "overrides.json").reference("demo") is None


def test_corrections_edited_by_hand_are_read(tmp_path: Path) -> None:
    path = tmp_path / "overrides.json"
    write_overrides(
        path,
        {
            "ignored_lcc_entries": {"1609": "EET Android: same tp2 as EET"},
            "names": {"Bubb_Fix_Crash": " Fix BG2 ToT Crash "},
        },
    )

    overrides = LccOverrides.load(OverridesFile(path))

    assert overrides.ignored_entry_ids == {1609}
    assert overrides.names == {"bubb_fix_crash": "Fix BG2 ToT Crash"}


def test_pin_written_by_the_tool_keeps_the_sections_edited_by_hand(tmp_path: Path) -> None:
    path = tmp_path / "overrides.json"
    edited_by_hand = {
        "ignored_lcc_entries": {"1609": "EET Android: same tp2 as EET"},
        "names": {"bubb_fix_crash": "Fix BG2 ToT Crash"},
    }
    write_overrides(path, edited_by_hand)
    recipe = GitHubRecipe(
        RecipeMode.BRANCH, "a" * 40, datetime(2026, 1, 10, tzinfo=timezone.utc), "master"
    )

    recipes = GitHubRecipes(path)
    recipes.set("demo", recipe)
    recipes.set("other", DirectPin(ARCHIVE_URL))
    recipes.remove("other")

    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored == {**edited_by_hand, "pins": {"demo": recipe.to_json()}}
    assert GitHubRecipes(path).get("demo") == recipe


@pytest.mark.parametrize(
    "overrides",
    [
        "not an object",
        {"pins": []},
        {"ignored_lcc_entries": {"EET Android": "not an id"}},
        {"names": {"demo": ""}},
    ],
)
def test_invalid_file_stops_without_being_overwritten(
    tmp_path: Path, overrides: object
) -> None:
    path = tmp_path / "overrides.json"
    write_overrides(path, overrides)
    content = path.read_text(encoding="utf-8")

    with pytest.raises(ValueError):
        LccOverrides.load(OverridesFile(path))
        GitHubRecipes(path)

    assert path.read_text(encoding="utf-8") == content


def test_unreadable_json_stops_the_run(tmp_path: Path) -> None:
    path = tmp_path / "overrides.json"
    path.write_text("{ broken", encoding="utf-8")

    with pytest.raises(ValueError):
        GitHubRecipes(path)
