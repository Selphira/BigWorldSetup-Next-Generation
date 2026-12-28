"""Install order page: moves of the selection, editorial order and drag feedback."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFileDialog,
    QMessageBox,
    QStyleOptionViewItem,
    QTableWidgetItem,
)
import pytest
from pytestqt.qtbot import QtBot

from core import OrderFile
from core.ComponentReference import ComponentReference
from core.GameModels import GameDefinition
from core.InstallSequences import InstallSequences, SequenceData
from core.OrderPlacement import OrderPlacement
from core.OrderSelection import OrderSelection, SelectionMove
from core.RuleManager import RuleManager
from core.TranslationManager import tr
from tests.conftest import ModCatalogue, dependency_rule, refs, use_rules
from ui.ItemRoles import ROLE_COMPONENT
from ui.pages.install_order.DraggableTable import (
    COL_HANDLE,
    COL_ROW_NUMBER,
    ORDER_AUTO_SCROLL_MAX_PIXELS_PER_SECOND,
    ORDER_AUTO_SCROLL_MIN_ROWS_PER_SECOND,
    DraggableTableWidget,
    auto_scroll_speed,
)
from ui.pages.install_order.MoveTargetDialog import MoveTargetDialog
from ui.pages.InstallOrder import InstallOrderPage
from ui.Stylesheet import COLOR_BACKGROUND_SECONDARY

# ========================================
# MOVES OF THE SELECTION
# ========================================


def test_moving_up_shifts_each_block_and_keeps_the_gaps() -> None:
    selection = OrderSelection.of(list("abcdef"), {0, 2, 3, 5})

    moved = selection.moved(SelectionMove.UP)

    # The block already at the top stays there, the others climb one row
    assert moved.order == tuple("acdbfe")
    assert moved.selected == (0, 1, 2, 4)
    assert moved.selected_entries == list("acdf")


def test_moving_down_from_the_bottom_changes_nothing() -> None:
    selection = OrderSelection.of(list("abc"), {2})

    assert not selection.can_apply(SelectionMove.DOWN)
    assert not selection.can_apply(SelectionMove.BOTTOM)
    assert selection.moved(SelectionMove.DOWN).order == tuple("abc")
    assert selection.moved(SelectionMove.UP).order == tuple("acb")


def test_moving_to_an_end_gathers_the_selection_in_its_order() -> None:
    selection = OrderSelection.of(list("abcde"), {3, 1})

    top = selection.moved(SelectionMove.TOP)
    bottom = selection.moved(SelectionMove.BOTTOM)

    assert (top.order, top.selected) == (tuple("bdace"), (0, 1))
    assert (bottom.order, bottom.selected) == (tuple("acebd"), (3, 4))


def test_placing_before_or_after_a_target_keeps_the_target_in_place() -> None:
    selection = OrderSelection.of(list("abcde"), {0, 1})

    after = selection.moved(SelectionMove.AFTER, target=3)
    before = selection.moved(SelectionMove.BEFORE, target=4)

    assert (after.order, after.selected) == (tuple("cdabe"), (2, 3))
    assert before.order == tuple("cdabe")
    with pytest.raises(ValueError):
        selection.moved(SelectionMove.AFTER, target=1)


def test_a_whole_selection_has_no_target() -> None:
    selection = OrderSelection.of(list("ab"), {0, 1})

    assert not selection.can_apply(SelectionMove.BEFORE)
    assert not selection.can_apply(SelectionMove.TOP)
    assert not OrderSelection.of(list("ab"), set()).can_apply(SelectionMove.DOWN)


def test_placement_covers_mods_and_sub_answers() -> None:
    a, base, answer, b = refs("a:0", "demo:1", "demo:1.1.A", "b:0")
    placement = OrderPlacement([a, base, b])

    assert placement.positions_of(answer) == [1]
    assert placement.positions_of(ComponentReference.for_mod("demo")) == [1]
    assert placement.last_of([a, b]) == b
    assert placement.first_of([b, answer]) == base
    assert placement.last_of(refs("demo:2")) is None


# ========================================
# EDITORIAL ORDER
# ========================================


def test_editorial_order_ignores_requirements_on_unlisted_components(
    rules: RuleManager,
) -> None:
    a, b, c = refs("a:0", "b:0", "demo:1")
    use_rules(rules, dependency_rule("a:0", "b:0"))

    # b is selected but not listed: a used to wait for it until the end of the order
    assert rules.preferred_order([a, c], set(), {a, b, c}).components == [c, a]
    assert rules.editorial_order([a, c], set(), {a, b, c}).components == [a, c]


def test_editorial_order_still_follows_listed_requirements(rules: RuleManager) -> None:
    a, b = refs("a:0", "b:0")
    use_rules(rules, dependency_rule("a:0", "b:0"))

    assert rules.editorial_order([a, b], set(), {a, b}).components == [b, a]


def test_editorial_order_keeps_a_cycle_at_its_editorial_position(rules: RuleManager) -> None:
    a, b, c = refs("a:0", "b:0", "demo:1")
    use_rules(rules, dependency_rule("a:0", "b:0"), dependency_rule("b:0", "a:0"))

    suggestion = rules.editorial_order([a, c, b], set(), {a, b, c})

    assert suggestion.components == [a, c, b]
    assert suggestion.cycle
    assert rules.preferred_order([a, c, b], set(), {a, b, c}).components == [c, a, b]


def test_default_order_of_the_page_ignores_unlisted_dependencies(
    qtbot: QtBot, rules: RuleManager
) -> None:
    use_rules(rules, dependency_rule("a:0", "b:0"))
    services = Mock()
    state = Mock()
    services.rules = rules
    state.get_selected_components.return_value = ["a:0", "b:0", "demo:1"]
    page = InstallOrderPage(state, services)
    qtbot.addWidget(page)
    page._game_def = SimpleNamespace(sequences=[SimpleNamespace(order=["a:0", "demo:1"])])
    sequence = SequenceData([], refs("a:0", "b:0", "demo:1"))
    page._sequences_data = InstallSequences({0: sequence})

    page._load_default_order()

    assert sequence.ordered == refs("a:0", "demo:1")
    assert sequence.unordered == refs("b:0")


def test_default_order_is_strict_and_the_adapted_one_an_explicit_choice(
    qtbot: QtBot, rules: RuleManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_rules(rules, dependency_rule("a:0", "b:0"))
    services = Mock()
    state = Mock()
    services.rules = rules
    state.get_selected_components.return_value = ["a:0", "b:0"]
    page = InstallOrderPage(state, services)
    qtbot.addWidget(page)
    page._game_def = SimpleNamespace(sequences=[SimpleNamespace(order=["a:0", "b:0"])])
    sequence = SequenceData([], refs("a:0", "b:0"))
    page._sequences_data = InstallSequences({0: sequence})
    monkeypatch.setattr(page, "_confirm_order_replacement", lambda *_: True)

    # The broken rule is reported, but the order of the game is left as it is
    page._action_default_strict.trigger()
    assert sequence.ordered == refs("a:0", "b:0")
    assert sequence.validation.has_errors

    page._action_default_adapted.trigger()
    assert sequence.ordered == refs("b:0", "a:0")
    assert not sequence.validation.has_errors


# ========================================
# DRAG FEEDBACK
# ========================================


def test_auto_scroll_starts_slowly_and_speeds_up_near_the_edge_then_over_time() -> None:
    row = 30
    slowest = ORDER_AUTO_SCROLL_MIN_ROWS_PER_SECOND * row

    assert auto_scroll_speed(0.0, 0, row) == pytest.approx(slowest)
    # Halfway in the margin, at once: still a few rows per second
    assert auto_scroll_speed(0.5, 0, row) < 2 * slowest
    assert auto_scroll_speed(0.5, 0, row) < auto_scroll_speed(1.0, 0, row)
    assert auto_scroll_speed(1.0, 0, row) < auto_scroll_speed(1.0, 2_000, row)
    # Past the edge of the table, once the ramp is over, the speed is bounded
    assert auto_scroll_speed(5.0, 60_000, row) == pytest.approx(
        ORDER_AUTO_SCROLL_MAX_PIXELS_PER_SECOND
    )


def cells_of(reference: ComponentReference) -> list[QTableWidgetItem]:
    cell = QTableWidgetItem(str(reference))
    cell.setData(ROLE_COMPONENT, reference)
    return [cell]


def component_table(
    qtbot: QtBot, references: list[ComponentReference], numbered: bool = False
) -> DraggableTableWidget:
    table = DraggableTableWidget(cells_of, column_count=1, numbered=numbered)
    qtbot.addWidget(table)
    for row, reference in enumerate(references):
        cell = QTableWidgetItem(str(reference))
        cell.setData(ROLE_COMPONENT, reference)
        table.insert_component_row(row, [cell])
    return table


def test_rows_are_dragged_by_their_handle_and_selected_elsewhere(qtbot: QtBot) -> None:
    table = component_table(qtbot, refs("a:0", "b:0", "demo:1"))
    table.resize(300, 200)
    table.show()

    def press(column: int) -> None:
        rect = table.visualRect(table.model().index(0, column))
        qtbot.mousePress(table.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
        qtbot.mouseRelease(table.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())

    press(table.reference_column)
    assert not table.dragEnabled()
    press(COL_HANDLE)
    assert table.dragEnabled()

    assert table.columnCount() == 2
    assert table.references() == refs("a:0", "b:0", "demo:1")


def displayed_row_numbers(table: DraggableTableWidget) -> list[str]:
    delegate = table.itemDelegateForColumn(COL_ROW_NUMBER)
    numbers = []
    for row in range(table.rowCount()):
        option = QStyleOptionViewItem()
        delegate.initStyleOption(option, table.model().index(row, COL_ROW_NUMBER))
        numbers.append(option.text)
    return numbers


def test_numbered_table_shows_row_positions_in_a_column_after_the_handle(
    qtbot: QtBot,
) -> None:
    table = component_table(qtbot, refs("a:0", "b:0", "demo:1"), numbered=True)
    table.set_column_labels(["Mod"])

    assert table.columnCount() == 3
    assert table.horizontalHeaderItem(COL_ROW_NUMBER).text() == "#"
    assert table.reference_column == COL_ROW_NUMBER + 1
    assert table.references() == refs("a:0", "b:0", "demo:1")
    assert displayed_row_numbers(table) == ["1", "2", "3"]

    # Numbers follow the rows: removing the first one renumbers the others
    table.removeRow(0)
    assert table.references() == refs("b:0", "demo:1")
    assert displayed_row_numbers(table) == ["1", "2"]


def test_row_number_cell_takes_the_hover_color_of_its_row(qtbot: QtBot) -> None:
    table = component_table(qtbot, refs("a:0", "b:0"), numbered=True)
    table.resize(300, 200)
    table.show()

    # The cursor points at the data cell, not at the number of its row
    pointed = table.visualRect(table.model().index(1, table.reference_column)).center()
    qtbot.mouseMove(table.viewport(), pointed)
    qtbot.waitUntil(lambda: table.hover_row == 1)
    image = table.viewport().grab().toImage()

    def number_color(row: int) -> str:
        cell = table.visualRect(table.model().index(row, COL_ROW_NUMBER))
        return image.pixelColor(cell.left() + 2, cell.center().y()).name()

    hover = QColor(COLOR_BACKGROUND_SECONDARY).name()
    assert number_color(1) == hover
    assert number_color(0) != hover


def test_non_consecutive_rows_are_selected_as_ranges(qtbot: QtBot) -> None:
    table = component_table(qtbot, refs("a:0", "b:0", "demo:1", "demo:2"))
    table.setSelectionMode(DraggableTableWidget.SelectionMode.ExtendedSelection)

    table.select_rows([3, 0, 1])

    assert table.selected_rows() == [0, 1, 3]


def test_the_scroll_zone_grows_deeper_towards_the_edges(qtbot: QtBot) -> None:
    table = component_table(qtbot, [])
    table.resize(300, 400)
    table.show()
    height = table.viewport().height()

    assert table._auto_scroll_zone(height // 2) == (0, 0.0)
    assert table._auto_scroll_zone(-50) == (-1, 1.0)
    direction, depth = table._auto_scroll_zone(height - 5)
    assert direction == 1 and 0.5 < depth < 1.0

    table._update_auto_scroll(QPoint(10, height - 5))
    assert table._auto_scroll_timer.isActive()
    table.end_drag_feedback()
    assert not table._auto_scroll_timer.isActive()


def test_target_dialog_filters_by_every_word(qtbot: QtBot) -> None:
    dialog = MoveTargetDialog(
        SelectionMove.AFTER,
        [(0, "[a] Alpha — [0] Core"), (2, "[b] Beta — [0] Core"), (3, "[b] Beta — [1] Extra")],
    )
    qtbot.addWidget(dialog)

    assert dialog.selected_position() == 0
    dialog._filter.setText("core beta")
    assert dialog.selected_position() == 2
    dialog._filter.setText("nothing")
    assert dialog.selected_position() is None


# ========================================
# PAGE MOVES
# ========================================


@pytest.fixture
def order_page(qtbot: QtBot, rules: RuleManager, catalogue: ModCatalogue) -> InstallOrderPage:
    """Page with one sequence of three ordered components and no rule."""
    services = Mock()
    state = Mock()
    services.rules = rules
    services.mods = catalogue
    state.get_selected_components.return_value = ["a:0", "b:0", "demo:1"]
    page = InstallOrderPage(state, services)
    qtbot.addWidget(page)
    page._current_game = "eet"
    page._game_def = SimpleNamespace(has_multiple_sequences=False)
    page._main_layout.addWidget(page._create_single_sequence_panel(0))
    page._sequences_data = InstallSequences({0: SequenceData(refs("a:0", "b:0", "demo:1"), [])})
    page._refresh_sequence_tables(0)
    return page


def test_move_buttons_follow_the_selection(order_page: InstallOrderPage) -> None:
    table = order_page._ordered_table(0)
    buttons = order_page._sequence_widgets[0].move_buttons

    table.select_rows([0])

    assert not buttons[SelectionMove.UP].isEnabled()
    assert buttons[SelectionMove.DOWN].isEnabled()
    assert buttons[SelectionMove.AFTER].isEnabled()


def test_moving_the_selection_keeps_it_selected(order_page: InstallOrderPage) -> None:
    table = order_page._ordered_table(0)
    table.select_rows([2])

    order_page._move_selection(0, SelectionMove.TOP)

    assert order_page._sequences_data[0].ordered == refs("demo:1", "a:0", "b:0")
    assert table.selected_rows() == [0]


def test_moving_relative_to_a_chosen_target(
    order_page: InstallOrderPage, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = order_page._ordered_table(0)
    table.select_rows([0])
    monkeypatch.setattr(order_page, "_ask_move_target", lambda *_: 2)

    order_page._move_selection(0, SelectionMove.AFTER)

    assert order_page._sequences_data[0].ordered == refs("b:0", "demo:1", "a:0")
    assert table.selected_rows() == [2]


def test_quick_fix_moves_a_component_after_its_requirement(
    order_page: InstallOrderPage, rules: RuleManager
) -> None:
    a, b, c = refs("a:0", "b:0", "demo:1")
    use_rules(rules, dependency_rule("a:0", "demo:1"))
    order_page._validate_sequence(0)
    assert order_page._sequences_data[0].validation.has_errors

    order_page._move_next_to(0, a, SelectionMove.AFTER, c)

    assert order_page._sequences_data[0].ordered == [b, c, a]
    assert not order_page._sequences_data[0].validation.has_errors


def test_violation_card_fixes_and_ignores_from_the_panel(
    order_page: InstallOrderPage, rules: RuleManager
) -> None:
    from PySide6.QtWidgets import QPushButton, QToolButton

    from core.TranslationManager import tr

    a = refs("a:0")[0]
    use_rules(rules, dependency_rule("a:0", "demo:1"))
    order_page._validate_sequence(0)
    panel = order_page._sequence_widgets[0].violation_panel
    table = order_page._ordered_table(0)

    table.select_rows([0])
    assert not panel.isHidden()

    ignore = next(
        button
        for button in panel.findChildren(QToolButton)
        if button.text() == tr("page.order.violation.ignore")
    )
    ignore.click()
    assert order_page._sequence_widgets[0].ignores.is_ignored(a)
    assert any(
        button.text() == tr("page.order.violation.restore")
        for button in panel.findChildren(QToolButton)
    )

    # An ignored card is collapsed: its quick fix stays at hand once expanded
    toggle = next(
        button
        for button in panel.findChildren(QToolButton)
        if button.arrowType() == Qt.ArrowType.RightArrow
    )
    toggle.click()
    fix = next(
        button for button in panel.findChildren(QPushButton) if button.isVisibleTo(panel)
    )
    fix.click()
    assert order_page._sequences_data[0].ordered == refs("b:0", "demo:1", "a:0")
    assert panel.isHidden()


def test_ignored_violation_is_neither_counted_nor_blocking(
    order_page: InstallOrderPage, rules: RuleManager
) -> None:
    from core.TranslationManager import tr

    a, target = refs("a:0", "demo:1")
    use_rules(rules, dependency_rule("a:0", "demo:1"))
    order_page._validate_sequence(0)
    table = order_page._ordered_table(0)
    checkbox = order_page._validation_overrides._chk_ignore_errors
    label = tr("page.order.ignore_errors")

    assert checkbox.text() == f"{label} (1)"
    assert not order_page.can_go_to_next_page()

    # The violation is still shown on the row of the other component
    table._ignore_violations(a)
    assert checkbox.text() == f"{label} (1)"
    assert not order_page.can_go_to_next_page()

    table._ignore_violations(target)
    assert checkbox.text() == label
    assert order_page.can_go_to_next_page()

    table._restore_violations(a)
    assert checkbox.text() == f"{label} (1)"
    assert not order_page.can_go_to_next_page()


def test_violation_cards_never_show_up_as_windows(
    order_page: InstallOrderPage, rules: RuleManager, qapp: object
) -> None:
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtWidgets import QApplication, QWidget

    windows: list[QWidget] = []

    class WindowSpy(QObject):
        def eventFilter(self, watched: QObject, event: QEvent) -> bool:
            if (
                event.type() == QEvent.Type.Show
                and isinstance(watched, QWidget)
                and watched.isWindow()
            ):
                windows.append(watched)
            return False

    use_rules(rules, dependency_rule("a:0", "demo:1"))
    order_page._validate_sequence(0)
    spy = WindowSpy()
    QApplication.instance().installEventFilter(spy)
    try:
        order_page._ordered_table(0).select_rows([0])
        order_page._move_selection(0, SelectionMove.DOWN)
    finally:
        QApplication.instance().removeEventFilter(spy)

    assert not order_page._sequence_widgets[0].violation_panel.isHidden()
    assert windows == []


def test_tooltip_line_names_identifiers_with_their_row(order_page: InstallOrderPage) -> None:
    from core.OrderConflict import OrderConflict
    from core.Rules import RuleViolation
    from ui.pages.install_order.ViolationTexts import ViolationTexts

    a, b, c = refs("a:0", "b:0", "demo:1")
    rule = dependency_rule("a:0", ["demo:1", "b:*"])
    conflict = OrderConflict(RuleViolation(rule, (a, c)), a, earlier=[c, refs("b:*")[0]])

    line = ViolationTexts.compact_summary(conflict, OrderPlacement([a, b, c]))

    assert "demo:1" in line and "3" in line
    assert "[" not in line


# ========================================
# VALIDATIONS
# ========================================


def count_validations(rules: RuleManager, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Sequence index of every order validation."""
    validated = []
    validate_order = rules.validate_order

    def spy(game, seq_idx, *args, **kwargs):
        validated.append(seq_idx)
        return validate_order(game, seq_idx, *args, **kwargs)

    monkeypatch.setattr(rules, "validate_order", spy)
    return validated


def test_restoring_the_orders_of_two_sequences_validates_each_once(
    order_page: InstallOrderPage, rules: RuleManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    order_page._sequences_data[1] = SequenceData([], refs("b:0"))
    order_page.state_manager.get_install_order.return_value = {
        0: ["demo:1", "a:0"],
        1: ["b:0"],
    }
    validated = count_validations(rules, monkeypatch)

    assert order_page._restore_saved_order()

    assert sorted(validated) == [0, 1]
    assert order_page._sequences_data[1].ordered == refs("b:0")


@pytest.fixture
def no_popup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail on any warning window of the order page."""

    def refuse(*_args, **_kwargs):
        raise AssertionError("unexpected popup")

    monkeypatch.setattr("ui.pages.InstallOrder.QMessageBox.warning", refuse)


@pytest.mark.usefixtures("no_popup")
def test_unavailable_selection_is_removed_and_only_logged(order_page: InstallOrderPage) -> None:
    order_page._game_def = GameDefinition.from_dict(
        {"id": "eet", "name": "EET", "sequences": [{"game": "eet"}]}
    )
    order_page.state_manager.get_selected_components.return_value = ["a:0", "gone:0", "b:9"]

    order_page._load_components()

    order_page.state_manager.set_selected_components.assert_called_once_with(["a:0"])
    assert order_page._sequences_data[0].unordered == refs("a:0")


@pytest.mark.usefixtures("no_popup")
def test_unavailable_saved_order_is_only_logged(order_page: InstallOrderPage) -> None:
    saved = {0: ["gone:0", "demo:1", "a:0", "b:0"]}
    order_page.state_manager.get_install_order.return_value = saved

    assert order_page._restore_saved_order()

    assert order_page._sequences_data[0].ordered == refs("demo:1", "a:0", "b:0")
    assert order_page.state_manager.config.order.unmatched_order == saved


def test_imported_order_ignores_components_left_out_of_the_selection(
    order_page: InstallOrderPage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    order_file = tmp_path / "order.json"
    OrderFile.export_json({0: refs("gone:0", "demo:1", "a:0"), 1: refs("b:0")}, order_file)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(order_file), ""))
    information = Mock()
    monkeypatch.setattr(QMessageBox, "information", information)

    order_page._import_order_file()

    assert order_page._sequences_data[0].ordered == refs("demo:1", "a:0")
    assert order_page._sequences_data[0].unordered == refs("b:0")
    information.assert_called_once_with(
        order_page,
        tr("page.order.import_success_title"),
        tr("page.order.import_success_message", ordered=2, unordered=1),
    )


def test_reordering_a_sequence_does_not_validate_the_others_again(
    order_page: InstallOrderPage, rules: RuleManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    order_page._sequences_data[1] = SequenceData([], [])
    validated = count_validations(rules, monkeypatch)
    order_page._ordered_table(0).select_rows([2])

    order_page._move_selection(0, SelectionMove.TOP)

    assert validated == [0]


def test_unordering_a_component_validates_the_other_sequences(
    order_page: InstallOrderPage, rules: RuleManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    order_page._sequences_data[1] = SequenceData([], [])
    validated = count_validations(rules, monkeypatch)
    ordered = order_page._ordered_table(0)
    unordered = order_page._sequence_widgets[0].unordered

    ordered.removeRow(2)
    unordered.insert_reference(0, refs("demo:1")[0])
    order_page._on_order_changed(0)

    assert validated == [0, 1]
    assert order_page._sequences_data[0].unordered == refs("demo:1")
