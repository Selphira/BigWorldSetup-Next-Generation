"""Install order tables: drag and drop, pauses, search and ignored violations."""

from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtCore import QMimeData, QPoint
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtWidgets import QDialog, QLineEdit, QMenu, QToolButton
import pytest
from pytestqt.qtbot import QtBot

from constants import ICON_ERROR
from core.ComponentReference import ComponentReference
from core.InstallSequences import InstallSequences, SequenceData
from core.RuleManager import RuleManager
from core.Rules import DependencyRule
from core.TranslationManager import tr
from tests.conftest import ModCatalogue
from ui.pages.install_order.DraggableTable import MIME_TYPE_COMPONENT, DraggableTableWidget
from ui.pages.install_order.PauseDescriptionDialog import PauseDescriptionDialog
from ui.pages.InstallOrder import InstallOrderPage


def refs(*values: str) -> list[ComponentReference]:
    return [ComponentReference.from_string(value) for value in values]


def use_rules(rules: RuleManager, *definitions: dict) -> None:
    rules._all_rules = [DependencyRule.from_dict(definition) for definition in definitions]
    rules.rebuild_indexes()


@pytest.fixture
def page(qtbot: QtBot, rules: RuleManager, catalogue: ModCatalogue) -> InstallOrderPage:
    """Shown page with a, b ordered and demo:1 left unordered, without any rule."""
    state = Mock()
    state.get_rule_manager.return_value = rules
    state.get_mod_manager.return_value = catalogue
    state.get_selected_components.return_value = ["a:0", "b:0", "demo:1"]
    page = InstallOrderPage(state)
    qtbot.addWidget(page)
    page._current_game = "eet"
    page._game_def = SimpleNamespace(has_multiple_sequences=False, sequence_count=1)
    page._main_layout.addWidget(page._create_single_sequence_panel(0))
    page._sequences_data = InstallSequences(
        {0: SequenceData(refs("a:0", "b:0"), refs("demo:1"))}
    )
    page.resize(1200, 700)
    page.show()
    page.retranslate_ui()
    return page


def ordered_table(page: InstallOrderPage) -> DraggableTableWidget:
    return page._ordered_table(0)


def unordered_table(page: InstallOrderPage) -> DraggableTableWidget:
    return page._sequence_widgets[0].unordered


def sequence(page: InstallOrderPage) -> SequenceData:
    return page._sequences_data[0]


# ========================================
# DRAG AND DROP
# ========================================


class FakeDrop:
    """Drop of references dragged from a table, as Qt hands it to dropEvent."""

    def __init__(self, source: object, references: list[ComponentReference]) -> None:
        self._source = source
        self._mime = QMimeData()
        self._mime.setData(MIME_TYPE_COMPONENT, "\n".join(map(str, references)).encode())
        self.accepted: bool | None = None

    def source(self) -> object:
        return self._source

    def mimeData(self) -> QMimeData:
        return self._mime

    def acceptProposedAction(self) -> None:
        self.accepted = True

    def ignore(self) -> None:
        self.accepted = False


def drop(target: DraggableTableWidget, source: DraggableTableWidget, rows: list[int], at: int):
    """Drop rows of the source table before a row of the target table."""
    references = [source.reference_at(row) for row in rows]
    source._dragged_rows = rows
    target._drop_indicator_row = at
    event = FakeDrop(source, references)
    target.dropEvent(event)
    return event


def test_dropping_rows_lower_in_the_same_table_moves_them(page: InstallOrderPage) -> None:
    a, b, c = refs("a:0", "b:0", "demo:1")
    table = ordered_table(page)
    page._apply_orders({0: [a, b, c]})
    moved = []
    table.orderChanged.connect(moved.append)

    event = drop(table, table, [0], at=3)

    assert event.accepted
    assert table.references() == [b, c, a]
    assert sequence(page).ordered == [b, c, a]
    assert table.selected_rows() == [2]
    assert moved == [[a]]


def test_dropping_rows_higher_in_the_same_table_moves_them(page: InstallOrderPage) -> None:
    a, b, c = refs("a:0", "b:0", "demo:1")
    table = ordered_table(page)
    page._apply_orders({0: [a, b, c]})

    drop(table, table, [1, 2], at=0)

    assert sequence(page).ordered == [b, c, a]
    assert table.selected_rows() == [0, 1]


def test_dropping_an_unordered_row_orders_it_at_the_drop_position(
    page: InstallOrderPage,
) -> None:
    a, b, c = refs("a:0", "b:0", "demo:1")

    drop(ordered_table(page), unordered_table(page), [0], at=1)

    assert sequence(page).ordered == [a, c, b]
    assert sequence(page).unordered == []
    assert unordered_table(page).rowCount() == 0
    assert ordered_table(page).selected_rows() == [1]


def test_dropping_an_ordered_row_on_the_unordered_table_unorders_it(
    page: InstallOrderPage,
) -> None:
    a, b, c = refs("a:0", "b:0", "demo:1")

    drop(unordered_table(page), ordered_table(page), [0], at=0)

    assert sequence(page).ordered == [b]
    assert set(sequence(page).unordered) == {a, c}
    assert ordered_table(page).references() == [b]


def test_the_unordered_table_refuses_pauses_only(page: InstallOrderPage) -> None:
    pause_event = FakeDrop(ordered_table(page), refs("pause:1::Check"))
    # A mod whose name contains "pause" is not a pause
    mod_event = FakeDrop(ordered_table(page), refs("pauseless:0"))

    assert not unordered_table(page)._should_accept_drag(pause_event)
    assert unordered_table(page)._should_accept_drag(mod_event)
    assert ordered_table(page)._should_accept_drag(pause_event)


# ========================================
# PAUSES
# ========================================


@pytest.fixture
def pause_dialog(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Answers of the pause dialog, accepted with the next description."""
    answers: list[str] = []

    def accept(dialog: PauseDescriptionDialog) -> QDialog.DialogCode:
        dialog.text_edit.setText(answers.pop(0))
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(PauseDescriptionDialog, "exec", accept)
    return answers


@pytest.fixture
def context_menu(monkeypatch: pytest.MonkeyPatch):
    """Open the context menu of a row and trigger the action with this text."""
    menus: list[QMenu] = []

    class RecordingMenu(QMenu):
        def exec(self, *_args: object) -> None:
            menus.append(self)

    monkeypatch.setattr("ui.pages.install_order.OrderTableWidget.QMenu", RecordingMenu)

    def choose(table: DraggableTableWidget, row: int, text: str) -> None:
        position = table.visualRect(table.model().index(row, table.reference_column)).center()
        table.contextMenuEvent(
            QContextMenuEvent(QContextMenuEvent.Reason.Mouse, position, QPoint())
        )
        action = next(action for action in menus.pop().actions() if action.text() == text)
        action.trigger()

    return choose


def test_pause_button_inserts_a_pause_after_the_selection(
    page: InstallOrderPage, pause_dialog: list[str]
) -> None:
    a, b = refs("a:0", "b:0")
    ordered_table(page).select_rows([0])
    pause_dialog.append("Check")
    button = next(
        button
        for button in page.findChildren(QToolButton)
        if button.text() == tr("page.order.btn_add_pause")
    )

    button.click()

    assert [str(reference) for reference in sequence(page).ordered] == [
        "a:0",
        "pause:1::Check",
        "b:0",
    ]
    assert ordered_table(page).selected_rows() == [1]
    page.save_state()
    page.state_manager.set_install_order.assert_called_with(
        {0: ["a:0", "pause:1::Check", "b:0"]}
    )


def test_pauses_are_inserted_edited_and_removed_from_the_context_menu(
    page: InstallOrderPage, pause_dialog: list[str], context_menu
) -> None:
    table = ordered_table(page)

    pause_dialog.append("First")
    context_menu(table, 1, tr("page.order.insert_pause_after"))
    assert [str(reference) for reference in sequence(page).ordered][2].endswith("::First")
    assert table.selected_rows() == [2]
    assert table.item(2, table.reference_column + 1).text() == "First"

    pause_dialog.append("Second")
    context_menu(table, 2, tr("page.order.edit_pause"))
    assert str(sequence(page).ordered[2]).endswith("::Second")
    assert table.item(2, table.reference_column + 1).text() == "Second"

    context_menu(table, 2, tr("page.order.remove_pause"))
    assert sequence(page).ordered == refs("a:0", "b:0")


def test_a_pause_without_description_shows_the_default_text(
    page: InstallOrderPage, pause_dialog: list[str], context_menu
) -> None:
    table = ordered_table(page)

    pause_dialog.append("")
    context_menu(table, 0, tr("page.order.insert_pause_after"))

    assert table.item(1, table.reference_column).text() == f"⏸ {tr('page.order.pause_label')}"
    assert table.item(1, table.reference_column + 1).text() == tr(
        "page.order.pause_description"
    )


def test_double_click_orders_a_component_after_the_selection(page: InstallOrderPage) -> None:
    a, b, c = refs("a:0", "b:0", "demo:1")
    ordered_table(page).select_rows([0])
    unordered = unordered_table(page)

    unordered.itemDoubleClicked.emit(unordered.item(0, unordered.reference_column))

    assert sequence(page).ordered == [a, c, b]
    assert sequence(page).unordered == []


# ========================================
# SEARCH
# ========================================


def search_widgets(page: InstallOrderPage) -> tuple[QLineEdit, QToolButton, QToolButton]:
    (search,) = [
        line
        for line in page.findChildren(QLineEdit)
        if line.placeholderText() == tr("page.order.search_placeholder")
    ]
    buttons = {button.toolTip(): button for button in page.findChildren(QToolButton)}
    return search, buttons[tr("page.order.search_prev")], buttons[tr("page.order.search_next")]


def test_search_selects_each_matching_row_in_turn(page: InstallOrderPage) -> None:
    page._apply_orders({0: refs("a:0", "b:0", "demo:1")})
    table = ordered_table(page)
    search, previous, following = search_widgets(page)
    matches = [
        row
        for row in range(table.rowCount())
        if "[0]" in table.item(row, table.reference_column + 1).text()
    ]
    assert matches == [0, 1]

    search.setText("[0]")
    assert table.selected_rows() == [0]
    assert (previous.isEnabled(), following.isEnabled()) == (False, True)

    following.click()
    assert table.selected_rows() == [1]
    assert (previous.isEnabled(), following.isEnabled()) == (True, False)

    previous.click()
    assert table.selected_rows() == [0]

    search.setText("nothing")
    assert (previous.isEnabled(), following.isEnabled()) == (False, False)
    search.setText("")
    assert (previous.isEnabled(), following.isEnabled()) == (False, False)


# ========================================
# IGNORED VIOLATIONS
# ========================================


def mod_cell_text(page: InstallOrderPage, row: int) -> str:
    table = ordered_table(page)
    return table.item(row, table.reference_column).text()


def test_ignoring_the_violations_of_a_row_from_the_menu_hides_them(
    page: InstallOrderPage, rules: RuleManager, context_menu
) -> None:
    use_rules(rules, {"source": "a:0", "target": "b:0"})
    page._validate_sequence(0)
    assert mod_cell_text(page, 0).startswith(ICON_ERROR)

    context_menu(ordered_table(page), 0, tr("page.order.ignore_violations"))
    assert not mod_cell_text(page, 0).startswith(ICON_ERROR)

    context_menu(ordered_table(page), 0, tr("page.order.restore_violations"))
    assert mod_cell_text(page, 0).startswith(ICON_ERROR)


def test_a_rule_violated_after_the_ignore_shows_up_again(
    page: InstallOrderPage, rules: RuleManager, context_menu
) -> None:
    use_rules(rules, {"source": "a:0", "target": "b:0"})
    page._validate_sequence(0)
    context_menu(ordered_table(page), 0, tr("page.order.ignore_violations"))

    use_rules(rules, {"source": "a:0", "target": "b:0"}, {"source": "a:0", "target": "demo:1"})
    page._apply_orders({0: refs("a:0", "b:0", "demo:1")})

    assert mod_cell_text(page, 0).startswith(ICON_ERROR)


def test_dropping_an_ignored_row_restores_its_violations(
    page: InstallOrderPage, rules: RuleManager, context_menu
) -> None:
    use_rules(rules, {"source": "a:0", "target": "demo:1"})
    page._apply_orders({0: refs("a:0", "b:0", "demo:1")})
    table = ordered_table(page)
    context_menu(table, 0, tr("page.order.ignore_violations"))

    drop(table, table, [0], at=2)

    assert table.references() == refs("b:0", "a:0", "demo:1")
    assert mod_cell_text(page, 1).startswith(ICON_ERROR)


def test_the_tooltip_lists_the_conflicts_not_ignored(
    page: InstallOrderPage, rules: RuleManager, context_menu, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QHelpEvent

    from ui.pages.install_order import OrderTableWidget as order_table_module

    shown: list[str] = []
    monkeypatch.setattr(
        order_table_module.QToolTip, "showText", lambda _pos, text, *_args: shown.append(text)
    )
    use_rules(rules, {"source": "a:0", "target": "b:0"})
    page._validate_sequence(0)
    table = ordered_table(page)
    position = table.visualRect(table.model().index(0, table.reference_column)).center()

    def hover() -> None:
        table.viewportEvent(QHelpEvent(QEvent.Type.ToolTip, position, QPoint()))

    hover()
    assert len(shown) == 1 and "b:0" in shown[0]

    context_menu(table, 0, tr("page.order.ignore_violations"))
    hover()
    assert len(shown) == 1
