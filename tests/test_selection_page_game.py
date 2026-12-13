"""Selection page: the game is applied once, and again after a rebuilt tree."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtCore import Qt
import pytest
from pytestqt.qtbot import QtBot

from core.ComponentReference import ComponentReference, IndexManager
from core.GameModels import GameDefinition
from core.Mod import Mod
from core.RuleManager import RuleManager
from core.StateManager import StateManager
from tests.conftest import ModCatalogue

GAME_ID = "eet"
FORCED = "a:0"


def make_mod(mod_id: str, **fields: object) -> Mod:
    """Mod of the game, shown whatever the language filter."""
    return Mod(
        {
            "id": mod_id,
            "name": mod_id,
            "links": {},
            "tp2": mod_id,
            "games": [GAME_ID],
            "languages": {"all": 0},
            "components": {"0": {"type": "std"}},
            **fields,
        }
    )


@pytest.fixture
def catalogue() -> ModCatalogue:
    """Mods of the game, their components indexed."""
    mods = [make_mod("a"), make_mod("b")]
    indexes = IndexManager.get_indexes()
    for mod in mods:
        for component in mod.get_components():
            indexes.register_component(component)
    return ModCatalogue(mods)


@pytest.fixture
def page(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    catalogue: ModCatalogue,
    rules: RuleManager,
):
    from ui.pages.ModSelection import ModSelectionPage

    game = GameDefinition.from_dict(
        {
            "id": GAME_ID,
            "name": "Test",
            "sequences": [{"game": GAME_ID}],
            "forced_components": {"a": ["0"]},
        }
    )
    monkeypatch.setattr(StateManager, "STATE_FILE", tmp_path / "state.json")
    state = StateManager()
    services = Mock()
    services.mods = catalogue
    services.rules = rules
    monkeypatch.setattr(state, "get_selected_game", lambda: GAME_ID)
    services.games = SimpleNamespace(get=lambda _: game)

    page = ModSelectionPage(state, services)
    qtbot.addWidget(page)
    monkeypatch.setattr(page, "_show_import_report", Mock())
    page.load_state()
    page.on_page_shown()
    return page


def forced_item_is_locked() -> bool:
    item = IndexManager.get_indexes().get_tree_item(ComponentReference.from_string(FORCED))
    return not item.flags() & Qt.ItemFlag.ItemIsUserCheckable


def test_scanned_mods_keep_the_forced_components_locked_and_list_their_authors(
    page, catalogue: ModCatalogue, monkeypatch: pytest.MonkeyPatch
) -> None:
    scanned = make_mod("scanned", authors=["Newcomer"])

    def add_mod(mod_id: str) -> bool:
        catalogue.mods[mod_id] = scanned
        return True

    monkeypatch.setattr(catalogue, "add_mod", add_mod, raising=False)

    page._publish_scanned_mods(["scanned"])

    assert forced_item_is_locked()
    assert "Newcomer" in page._author_select._checkboxes


def test_mods_added_elsewhere_appear_when_the_page_is_shown_again(
    page, catalogue: ModCatalogue
) -> None:
    # As the quick mode does when the user provides the archive of a missing mod
    catalogue.mods["scanned"] = make_mod("scanned", authors=["Newcomer"])
    catalogue.revision += 1

    page.on_page_shown()

    assert forced_item_is_locked()
    assert "Newcomer" in page._author_select._checkboxes


def test_showing_the_page_again_keeps_the_expanded_rows(page) -> None:
    selector = page._component_selector
    mod_index = selector.model().index(0, 0)
    selector.expand(mod_index)

    page.on_page_shown()

    assert selector.isExpanded(mod_index)


def test_authors_ticked_in_a_row_filter_the_tree_once(
    page, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    page._author_select.set_items({"Alice": "Alice", "Bob": "Bob"})
    page._apply_all_filters()
    filterings = []
    monkeypatch.setattr(
        page._component_selector, "apply_filters", lambda **kwargs: filterings.append(kwargs)
    )

    page._author_select._checkboxes["Alice"].setChecked(True)
    page._author_select._checkboxes["Bob"].setChecked(True)
    assert filterings == []

    qtbot.waitUntil(lambda: len(filterings) == 1)
    qtbot.wait(50)
    assert len(filterings) == 1
    assert filterings[0]["authors"] == {"Alice", "Bob"}
