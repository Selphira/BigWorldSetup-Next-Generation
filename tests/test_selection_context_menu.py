"""Corrective actions offered by the context menu of the mod selection."""

from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QMenu, QWidgetAction
import pytest
from pytestqt.qtbot import QtBot

from core.ComponentReference import ComponentReference, IndexManager
from core.Mod import Mod
from core.ModManager import ModManager
from core.Rules import (
    ComponentGroup,
    DependencyMode,
    DependencyRule,
    IncompatibilityRule,
    RuleViolation,
)
from core.TranslationManager import tr

SEPARATOR = "---"


def ref(value: str) -> ComponentReference:
    return ComponentReference.from_string(value)


@pytest.fixture
def mods() -> dict[str, Mod]:
    """Mods a (two components), b and c, every component resolvable."""
    indexes = IndexManager.get_indexes()
    mods = {}
    for mod_id, keys in (("a", ("0", "1")), ("b", ("0",)), ("c", ("0",))):
        mod = Mod(
            {
                "id": mod_id,
                "name": f"Mod {mod_id.upper()}",
                "links": {},
                "components": {key: {"type": "std"} for key in keys},
                "translations": {"components": {key: f"Text {mod_id}{key}" for key in keys}},
            }
        )
        indexes.register_parent_child(
            indexes.register_mod(mod),
            [indexes.register_component(component) for component in mod.get_components()],
        )
        mods[mod_id] = mod
    return mods


def violation(rule_type: type, source: str, target: str, **extra: str) -> RuleViolation:
    rule = rule_type(sources=(ref(source),), targets=(ref(target),), **extra)
    found = RuleViolation(rule, (ref(source), ref(target)))
    IndexManager.get_indexes().add_selection_violation(found)
    return found


def select(*values: str) -> None:
    for value in values:
        IndexManager.get_indexes().select(ref(value))


def component_label(key: str, value: str) -> str:
    mod_id, comp_key = value.split(":")
    return tr(
        key,
        mod=f"Mod {mod_id.upper()}",
        comp_key=comp_key,
        component=f"Text {mod_id}{comp_key}",
    )


def select_label(value: str) -> str:
    return component_label("page.selection.violation.select_component", value)


def unselect_label(value: str) -> str:
    return component_label("page.selection.violation.unselect_component", value)


def unselect_mod_label(mod_id: str) -> str:
    return tr("page.selection.violation.unselect_mod", mod=f"Mod {mod_id.upper()}")


KEEP = "page.selection.violation.keep_this_component"
UNSELECT_THIS = "page.selection.violation.unselect_this_component"
SELECT_THIS = "page.selection.violation.select_this_component"


@pytest.fixture
def open_menu(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch):
    """Open the menu of a reference; return its entries and the controller it drives."""
    from ui.pages.mod_selection import ComponentContextMenu as menu_module

    shown: list[QMenu] = []

    class RecordingMenu(QMenu):
        def exec(self, *args: object) -> None:
            shown.append(self)

    monkeypatch.setattr(menu_module, "QMenu", RecordingMenu)

    def open_(value: str, specific: RuleViolation | None = None):
        controller = Mock()
        shown.clear()
        menu_module.ComponentContextMenu(controller, Mock()).show_menu(
            SimpleNamespace(reference=ref(value)), None, specific_violation=specific
        )
        if not shown:
            return [], controller, {}
        actions = [action for action in shown[0].actions() if not action.menu()]
        entries = [SEPARATOR if action.isSeparator() else action.text() for action in actions]
        by_text = {action.text(): action for action in actions if not action.isSeparator()}
        return entries, controller, by_text

    return open_


def test_selected_component_offers_its_dependencies_and_conflicts(mods, open_menu) -> None:
    select("a:0", "c:0")
    violation(DependencyRule, "a:0", "b:0")
    violation(IncompatibilityRule, "a:0", "c:0")

    entries, controller, actions = open_menu("a:0")

    assert entries == [
        tr(KEEP),
        tr(UNSELECT_THIS),
        SEPARATOR,
        select_label("b:0"),
        SEPARATOR,
        unselect_label("c:0"),
    ]
    actions[select_label("b:0")].trigger()
    controller.select.assert_called_once_with(ref("b:0"))
    actions[unselect_label("c:0")].trigger()
    actions[tr(UNSELECT_THIS)].trigger()
    assert [call.args for call in controller.unselect.call_args_list] == [
        (ref("c:0"),),
        (ref("a:0"),),
    ]


def test_unselected_requirement_offers_to_unselect_what_needs_it(mods, open_menu) -> None:
    select("a:0", "c:0")
    violation(DependencyRule, "a:0", "b:0")
    violation(DependencyRule, "c:*", "b:0")
    violation(DependencyRule, "b:0", "a:1")

    entries, controller, actions = open_menu("b:0")

    assert entries == [
        tr(SELECT_THIS),
        SEPARATOR,
        SEPARATOR,
        unselect_label("a:0"),
        SEPARATOR,
        unselect_mod_label("c"),
    ]
    actions[unselect_mod_label("c")].trigger()
    controller.unselect.assert_called_once_with(ref("c:*"))


def test_mod_menu_gathers_the_violations_of_its_selected_components(mods, open_menu) -> None:
    select("a:0", "a:1", "c:0")
    violation(DependencyRule, "a:0", "b:0")
    violation(IncompatibilityRule, "a:1", "c:0")
    violation(IncompatibilityRule, "a:0", "a:1")

    entries, controller, actions = open_menu("a:*")

    assert entries[:6] == [
        tr("page.selection.violation.unselect_this_mod_components"),
        SEPARATOR,
        select_label("b:0"),
        SEPARATOR,
        unselect_label("a:0"),
        SEPARATOR,
    ]
    # Conflicts come in no particular order, a conflict inside the mod included
    conflicts = entries[6:]
    assert len(conflicts) == 3
    assert set(conflicts) == {unselect_label(value) for value in ("a:0", "a:1", "c:0")}
    actions[tr("page.selection.violation.unselect_this_mod_components")].trigger()
    controller.unselect.assert_called_once_with(ref("a:*"))


def test_mod_menu_without_violation_or_link_is_not_shown(mods, open_menu) -> None:
    select("a:0")

    entries, _, _ = open_menu("a:*")

    assert entries == []


def test_component_without_violation_has_no_menu(mods, open_menu) -> None:
    select("a:0")

    entries, _, _ = open_menu("a:0")

    assert entries == []


def test_muc_menu_shows_the_violations_of_its_selected_option(mods, open_menu) -> None:
    indexes = IndexManager.get_indexes()
    indexes.register_parent_child(ref("a:choice_0"), [ref("a:0"), ref("a:1")])
    select("a:choice_0", "a:1")
    violation(DependencyRule, "a:1", "b:0")

    entries, _, _ = open_menu("a:choice_0")

    assert entries == [tr(KEEP), tr(UNSELECT_THIS), SEPARATOR, select_label("b:0")]


@pytest.mark.parametrize("selected", [True, False], ids=["selected", "unselected"])
def test_dependency_violation_menu(mods, open_menu, selected: bool) -> None:
    select("c:0", *(["a:0"] if selected else []))
    found = violation(DependencyRule, "c:0", "a:0")
    if selected:
        found = violation(DependencyRule, "a:0", "b:0", source_url="https://rule")

    entries, _, _ = open_menu("a:0", found)

    if selected:
        assert entries == [
            tr(KEEP),
            SEPARATOR,
            select_label("b:0"),
            SEPARATOR,
            tr(UNSELECT_THIS),
            SEPARATOR,
            tr("page.selection.violation.show_source"),
        ]
    else:
        assert entries == [tr(SELECT_THIS), SEPARATOR, SEPARATOR, unselect_label("c:0")]


def test_incompatibility_violation_menu(mods, open_menu) -> None:
    select("a:0", "c:0")
    found = violation(IncompatibilityRule, "c:0", "a:0")

    entries, _, _ = open_menu("a:0", found)

    assert entries == [tr(KEEP), SEPARATOR, unselect_label("c:0"), SEPARATOR, tr(UNSELECT_THIS)]


# ========================================
# WHOLE MOD AND SUB ANSWER CONFLICTS
# ========================================


@pytest.fixture
def sub_conflict(mods) -> RuleViolation:
    """The whole mod a, or c, conflicts with answer 1.1.A of the mod s; a:0 is selected."""
    ModManager._register_components(
        {
            "id": "s",
            "name": "Mod S",
            "links": {},
            "components": {
                "1": {"type": "sub", "prompts": {"1": {"options": ["A", "B"], "default": "A"}}}
            },
            "translations": {
                "components": {"1": "Text s1", "1.1.A": "Answer A", "1.1.B": "Answer B"}
            },
        },
        {},
        IndexManager.get_indexes(),
    )
    select("a:*", "a:0", "c:*", "c:0", "s:*", "s:1", "s:1.1", "s:1.1.A")
    sources = (ref("a:*"), ref("c:*"))
    rule = IncompatibilityRule(
        sources=sources,
        targets=(ref("s:1.1.A"),),
        source_groups=(ComponentGroup(sources, DependencyMode.ANY),),
    )
    found = RuleViolation(rule, (ref("a:0"), ref("s:1.1.A")))
    IndexManager.get_indexes().add_selection_violation(found)
    return found


REPLACE_ANSWER = "page.selection.violation.replace_answer"


def replace_label() -> str:
    return tr(
        REPLACE_ANSWER, mod="Mod S", comp_key="1", current="Answer A", replacement="Answer B"
    )


def test_whole_mod_conflict_offers_the_answer_change_and_the_other_component(
    sub_conflict, open_menu
) -> None:
    entries, controller, actions = open_menu("a:0", sub_conflict)

    assert entries == [
        tr(KEEP),
        SEPARATOR,
        replace_label(),
        SEPARATOR,
        unselect_label("s:1"),
        SEPARATOR,
        tr(UNSELECT_THIS),
    ]
    actions[replace_label()].trigger()
    controller.select.assert_called_once_with(ref("s:1.1.B"))
    actions[unselect_label("s:1")].trigger()
    controller.unselect.assert_called_once_with(ref("s:1"))


def test_mod_menu_offers_the_other_side_of_a_whole_mod_conflict(
    sub_conflict, open_menu
) -> None:
    entries, _, _ = open_menu("a:*")

    # Neither the mod itself, nor the mod c its rule names as an alternative
    assert entries == [
        tr("page.selection.violation.unselect_this_mod_components"),
        SEPARATOR,
        replace_label(),
        SEPARATOR,
        unselect_label("s:1"),
    ]


def test_mod_menu_gathers_the_conflicts_of_its_answers(sub_conflict, open_menu) -> None:
    rule = IncompatibilityRule(sources=(ref("s:1.1.A"),), targets=(ref("a:*"),))
    IndexManager.get_indexes().add_selection_violation(
        RuleViolation(rule, (ref("s:1.1.A"), ref("a:*")))
    )

    entries, _, _ = open_menu("s:*")

    assert entries == [
        tr("page.selection.violation.unselect_this_mod_components"),
        SEPARATOR,
        replace_label(),
        SEPARATOR,
        unselect_mod_label("a"),
        unselect_label("s:1"),
    ]


# ========================================
# LONG LISTS OF FIXES
# ========================================


def conflicts_with_a(count: int) -> RuleViolation:
    """a:0 conflicts with this number of selected components of the mod many."""
    keys = [str(key) for key in range(count)]
    ModManager._register_components(
        {
            "id": "many",
            "name": "Mod MANY",
            "links": {},
            "components": {key: {"type": "std"} for key in keys},
            "translations": {
                "components": {key: f"Text {key} " + "long " * 80 for key in keys}
            },
        },
        {},
        IndexManager.get_indexes(),
    )
    targets = tuple(ref(f"many:{key}") for key in reversed(keys))
    select("a:0", *map(str, targets))
    found = RuleViolation(
        IncompatibilityRule(sources=(ref("a:0"),), targets=targets), (ref("a:0"), *targets)
    )
    IndexManager.get_indexes().add_selection_violation(found)
    return found


@pytest.fixture
def shown_menu(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch):
    """Show the menu of a:0 without blocking; return it with the controller it drives."""
    from ui.pages.mod_selection import ComponentContextMenu as menu_module

    shown: list[QMenu] = []

    class ShownMenu(QMenu):
        def exec(self, position: QPoint) -> None:
            shown.append(self)
            self.popup(position)

    monkeypatch.setattr(menu_module, "QMenu", ShownMenu)

    def show():
        controller = Mock()
        menu_module.ComponentContextMenu(controller, Mock()).show_menu(
            SimpleNamespace(reference=ref("a:0")), QPoint()
        )
        return shown[0], controller

    yield show
    for menu in shown:
        menu.close()


def action_lists(menu: QMenu) -> list:
    return [
        action.defaultWidget() for action in menu.actions() if isinstance(action, QWidgetAction)
    ]


@pytest.mark.parametrize(("count", "folded"), [(20, False), (21, True)])
def test_fixes_scroll_in_a_list_beyond_twenty(
    mods, shown_menu, qtbot: QtBot, count: int, folded: bool
) -> None:
    conflicts_with_a(count)

    menu, _ = shown_menu()

    lists = action_lists(menu)
    assert bool(lists) is folded
    if folded:
        assert lists[0].count() == count
        qtbot.waitUntil(lambda: lists[0].verticalScrollBar().maximum() > 0)


@pytest.mark.parametrize("by_keyboard", [False, True], ids=["click", "enter"])
def test_a_row_of_the_list_applies_its_fix_and_closes_the_menu(
    mods, shown_menu, qtbot: QtBot, by_keyboard: bool
) -> None:
    from ui.widgets.ScrollingActionList import MAX_LIST_WIDTH

    conflicts_with_a(300)
    menu, controller = shown_menu()
    (fixes,) = action_lists(menu)
    assert fixes.width() == MAX_LIST_WIDTH
    assert menu.height() < 600

    item = fixes.item(250)
    fixes.scrollToItem(item)
    if by_keyboard:
        fixes.setCurrentItem(item)
        qtbot.keyClick(fixes, Qt.Key.Key_Return)
    else:
        qtbot.mouseClick(
            fixes.viewport(),
            Qt.MouseButton.LeftButton,
            pos=fixes.visualItemRect(item).center(),
        )

    controller.unselect.assert_called_once_with(ref("many:250"))
    assert not menu.isVisible()


def test_fixes_are_sorted_by_mod_name_then_component_number(mods, open_menu) -> None:
    conflicts_with_a(12)
    select("c:0", "b:0")
    violation(IncompatibilityRule, "a:0", "c:0")
    violation(IncompatibilityRule, "a:0", "b:0")

    _, controller, actions = open_menu("a:0")
    for text, action in actions.items():
        if text not in (tr(KEEP), tr(UNSELECT_THIS)):
            action.trigger()

    assert [str(call.args[0]) for call in controller.unselect.call_args_list] == [
        "b:0",
        "c:0",
        *(f"many:{key}" for key in range(12)),
    ]
