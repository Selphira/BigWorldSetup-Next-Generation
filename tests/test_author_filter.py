"""Author filter: authors listed for a game, mods kept by author, searchable list."""

from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QCheckBox
import pytest
from pytestqt.qtbot import QtBot

from core.ModManager import ModManager
from tests.test_category_filter import make_mod, make_selector, visible_components
from ui.pages.mod_selection.ComponentSelector import ComponentSelector
from ui.widgets.MultiSelectComboBox import MultiSelectComboBox

AUTHORS = {"jastey": "jastey", "CamDawg": "CamDawg", "Argent77": "Argent77"}


@pytest.fixture
def selector(qtbot: QtBot, tmp_path: Path) -> ComponentSelector:
    return make_selector(
        qtbot,
        tmp_path,
        [
            make_mod("solo", ["quest"], {"0": {"type": "std"}}, authors=["jastey"]),
            make_mod("duo", ["kit"], {"0": {"type": "std"}}, authors=["CamDawg", "Argent77"]),
            make_mod("anonymous", ["kit"], {"0": {"type": "std"}}),
        ],
    )


@pytest.fixture
def combo(qtbot: QtBot) -> MultiSelectComboBox:
    combo = MultiSelectComboBox(min_selection_count=0, searchable=True)
    qtbot.addWidget(combo)
    combo.set_items(AUTHORS)
    return combo


def shown_items(combo: MultiSelectComboBox) -> list[str]:
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    return [box.text() for box in combo.findChildren(QCheckBox) if not box.isHidden()]


# ========================================
# Listed authors
# ========================================


def test_listed_authors_are_those_of_the_game_mods_sorted_regardless_of_case() -> None:
    mods = [
        make_mod("a", [], {}, authors=["zed", "Bob"], games=["bg"]),
        make_mod("b", [], {}, authors=["bob", "Bob"], games=["bg"]),
        make_mod("c", [], {}, authors=["Other game"], games=["iwd"]),
        make_mod("d", [], {}, games=["bg"]),
    ]
    manager = SimpleNamespace(mods_data={mod.id: mod for mod in mods})

    assert ModManager.get_authors(manager, "bg") == ["Bob", "bob", "zed"]


# ========================================
# Filtered mods
# ========================================


@pytest.mark.parametrize(
    "authors,expected",
    [
        (set(), {"solo": ["0"], "duo": ["0"], "anonymous": ["0"]}),
        ({"Argent77"}, {"duo": ["0"]}),
        ({"jastey", "CamDawg"}, {"solo": ["0"], "duo": ["0"]}),
        ({"Nobody"}, {}),
    ],
    ids=[
        "no author keeps every mod",
        "one of the mod authors",
        "any checked author",
        "unknown",
    ],
)
def test_author_filter_keeps_the_mods_of_a_checked_author(
    selector: ComponentSelector, authors: set[str], expected: dict[str, list[str]]
) -> None:
    selector.apply_filters(authors=authors)

    assert visible_components(selector) == expected


def test_category_counts_follow_the_author_filter(selector: ComponentSelector) -> None:
    selector.apply_filters(authors={"jastey"})

    assert selector.get_filtered_mod_count_by_category() == {"all": 1, "quest": 1}


# ========================================
# Searchable list
# ========================================


def test_search_shows_the_items_holding_the_text_regardless_of_case(
    combo: MultiSelectComboBox,
) -> None:
    combo._search_input.setText("AM")

    assert shown_items(combo) == ["CamDawg"]


def test_search_keeps_the_hidden_checked_items_selected(combo: MultiSelectComboBox) -> None:
    combo.set_selected_keys(["jastey"])

    combo._search_input.setText("cam")

    assert combo.selected_keys() == ["jastey"]


def test_loading_items_again_clears_the_search(combo: MultiSelectComboBox) -> None:
    combo._search_input.setText("cam")

    combo.set_items(AUTHORS)

    assert combo._search_input.text() == ""
    assert sorted(shown_items(combo)) == sorted(AUTHORS)


def test_the_selection_can_be_emptied(combo: MultiSelectComboBox) -> None:
    combo.set_selected_keys(["jastey"])

    combo.set_selected_keys([])

    assert combo.selected_keys() == []
