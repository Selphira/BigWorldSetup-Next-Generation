"""Category panel of the selection page collapsed to its icons, widened on hover."""

from pathlib import Path

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication
import pytest
from pytestqt.qtbot import QtBot

from core.enums.CategoryEnum import CategoryEnum
from core.RuleManager import RuleManager
from core.StateManager import StateManager
from tests.conftest import ModCatalogue
from ui.pages.mod_selection.CategoryPanel import (
    CATEGORY_PANEL_ANIMATION_MS,
    CATEGORY_PANEL_COLLAPSED_WIDTH,
    CATEGORY_PANEL_EXPANDED_WIDTH,
    CATEGORY_PANEL_HOVER_DELAY_MS,
)

ANIMATION_TIMEOUT_MS = 2000
SOME_CATEGORY = CategoryEnum.list_without_all()[0]


@pytest.fixture
def make_page(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    catalogue: ModCatalogue,
    rules: RuleManager,
):
    from ui.pages.ModSelection import ModSelectionPage

    monkeypatch.setattr(StateManager, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(StateManager, "UI_SETTINGS_FILE", tmp_path / "settings.ini")

    def build() -> ModSelectionPage:
        state = StateManager()
        monkeypatch.setattr(state, "get_mod_manager", lambda: catalogue)
        monkeypatch.setattr(state, "get_rule_manager", lambda: rules)

        selection_page = ModSelectionPage(state)
        qtbot.addWidget(selection_page)
        selection_page.resize(1200, 800)
        selection_page.show()
        qtbot.waitExposed(selection_page)
        return selection_page

    return build


def _collapse(qtbot: QtBot, page) -> None:
    panel = page._category_panel
    panel._toggle_button.click()
    qtbot.waitUntil(lambda: panel._compact, timeout=ANIMATION_TIMEOUT_MS)


def _hover(panel, event_type: QEvent.Type) -> None:
    QApplication.sendEvent(panel._content, QEvent(event_type))


def _names_shown(panel) -> bool:
    return panel._buttons[SOME_CATEGORY].category_label.isVisible()


def test_collapsed_panel_shows_only_icons_and_frees_the_room(qtbot: QtBot, make_page) -> None:
    page = make_page()
    panel = page._category_panel
    list_width = page._component_selector.width()

    _collapse(qtbot, page)

    assert panel.width() == CATEGORY_PANEL_COLLAPSED_WIDTH
    assert not _names_shown(panel)
    assert panel._buttons[SOME_CATEGORY].icon_label.isVisible()
    qtbot.waitUntil(lambda: page._component_selector.width() > list_width)


def test_collapsed_state_is_remembered_by_the_next_session(qtbot: QtBot, make_page) -> None:
    first_session = make_page()
    assert not first_session._category_panel.is_collapsed()

    _collapse(qtbot, first_session)

    next_page = make_page()
    next_session = next_page._category_panel
    assert next_session.is_collapsed()
    assert next_session.width() == CATEGORY_PANEL_COLLAPSED_WIDTH
    assert not _names_shown(next_session)


def test_hover_widens_the_names_over_the_list_without_resizing_it(
    qtbot: QtBot, make_page
) -> None:
    page = make_page()
    panel = page._category_panel
    _collapse(qtbot, page)
    qtbot.waitUntil(lambda: page._component_selector.width() > 0)
    list_width = page._component_selector.width()

    _hover(panel, QEvent.Type.Enter)
    qtbot.waitUntil(
        lambda: panel._content.width() == CATEGORY_PANEL_EXPANDED_WIDTH,
        timeout=ANIMATION_TIMEOUT_MS,
    )

    assert _names_shown(panel)
    assert panel.width() == CATEGORY_PANEL_COLLAPSED_WIDTH
    assert page._component_selector.width() == list_width

    # Choosing a category keeps the names in view until the mouse leaves
    panel._buttons[SOME_CATEGORY].clicked.emit(SOME_CATEGORY)
    assert page._current_category == SOME_CATEGORY
    assert panel._content.width() == CATEGORY_PANEL_EXPANDED_WIDTH

    _hover(panel, QEvent.Type.Leave)
    qtbot.waitUntil(lambda: panel._compact, timeout=ANIMATION_TIMEOUT_MS)
    assert panel._content.width() == CATEGORY_PANEL_COLLAPSED_WIDTH
    assert page._component_selector.width() == list_width


def test_hover_leaves_an_expanded_panel_unchanged(qtbot: QtBot, make_page) -> None:
    page = make_page()
    panel = page._category_panel

    _hover(panel, QEvent.Type.Enter)
    qtbot.wait(CATEGORY_PANEL_HOVER_DELAY_MS + CATEGORY_PANEL_ANIMATION_MS * 2)

    assert panel._content.width() == CATEGORY_PANEL_EXPANDED_WIDTH
    assert not panel._content.property("overlay")


def test_hover_on_the_toggle_button_keeps_the_panel_collapsed(qtbot: QtBot, make_page) -> None:
    page = make_page()
    panel = page._category_panel
    _collapse(qtbot, page)

    # Entering the panel right on its button reaches the content first, then the button
    _hover(panel, QEvent.Type.Enter)
    QApplication.sendEvent(panel._toggle_button, QEvent(QEvent.Type.Enter))
    qtbot.wait(CATEGORY_PANEL_HOVER_DELAY_MS + CATEGORY_PANEL_ANIMATION_MS * 2)

    assert panel._content.width() == CATEGORY_PANEL_COLLAPSED_WIDTH
    assert not _names_shown(panel)

    # Moving from the button down to the icons widens the panel
    QApplication.sendEvent(panel._toggle_button, QEvent(QEvent.Type.Leave))
    qtbot.waitUntil(
        lambda: panel._content.width() == CATEGORY_PANEL_EXPANDED_WIDTH,
        timeout=ANIMATION_TIMEOUT_MS,
    )
