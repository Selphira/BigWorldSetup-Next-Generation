"""Tree, violation panel, details panel and links of the mod selection page."""

from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMenu
import pytest
from pytestqt.qtbot import QtBot

from core.ComponentReference import ComponentReference, IndexManager
from core.Mod import Mod
from core.RuleManager import RuleManager
from core.Rules import (
    ABSENT_TARGET_MARK,
    SELECTED_TARGET_MARK,
    ComponentGroup,
    IncompatibilityRule,
    OptionalDependencyRule,
    RuleSeverity,
    RuleViolation,
)
from core.TranslationManager import tr
from tests.conftest import ModCatalogue
from ui.pages.mod_selection.ComponentSelector import ComponentSelector, FilterCriteria
from ui.pages.mod_selection.SelectionController import SelectionController

COMPONENT_A = ComponentReference.from_string("a:0")
COMPONENT_B = ComponentReference.from_string("b:0")
OTHER_COMPONENT = ComponentReference.from_string("d:0")
FORUM_URL = "https://www.gibberlings3.net/forums/topic/1"


def _violation(
    sources: tuple[ComponentReference, ...],
    targets: tuple[ComponentReference, ...],
    severity: RuleSeverity = RuleSeverity.ERROR,
) -> RuleViolation:
    rule = IncompatibilityRule(
        severity=severity,
        sources=sources,
        targets=targets,
    )
    return RuleViolation(rule=rule, affected_components=(*sources, *targets))


def _linked_mod(**links: object) -> Mod:
    return Mod(
        {
            "id": "linked",
            "name": "Linked",
            "links": links,
            "tp2": "linked",
            "games": ["eet"],
            "categories": ["quest", "npc"],
            "components": {"0": {"type": "std"}},
        }
    )


@pytest.fixture
def selector(qtbot: QtBot, catalogue: ModCatalogue, rules: RuleManager) -> ComponentSelector:
    widget = ComponentSelector(catalogue, SelectionController())
    qtbot.addWidget(widget)
    widget.reload()
    widget.retranslate_ui()
    return widget


def _visible_mods(selector: ComponentSelector) -> list[str]:
    model = selector.model()
    return [model.index(row, 0).data() for row in range(model.rowCount())]


# ========================================
# COMPONENT TREE
# ========================================


def test_tree_rows_show_the_mod_name_and_numbered_components(
    selector: ComponentSelector,
) -> None:
    indexes = IndexManager.get_indexes()

    assert indexes.get_tree_item(ComponentReference.for_mod("a")).text() == "a"
    assert indexes.get_tree_item(COMPONENT_A).text() == "[0] "
    assert (
        indexes.get_tree_item(ComponentReference.from_string("demo:1.1.A")).text() == "[1.1.A] "
    )


def _locally_named_mod(mod_id: str, local_name: str) -> Mod:
    return Mod(
        {
            "id": mod_id,
            "name": mod_id,
            "local_name": local_name,
            "links": {},
            "tp2": mod_id,
            "games": ["eet"],
            "components": {"0": {"type": "std"}},
        }
    )


def test_mod_row_shows_the_local_name_and_is_found_by_its_mod_name(
    qtbot: QtBot, catalogue: ModCatalogue, rules: RuleManager
) -> None:
    # A name no component label holds: "B" would also find the "[1.1.B]" answers of demo
    catalogue.mods["bear"] = _locally_named_mod("bear", "乙")
    selector = ComponentSelector(catalogue, SelectionController())
    qtbot.addWidget(selector)
    selector.reload()

    selector._proxy_model.set_filter_criteria(FilterCriteria(text="BEAR"))

    assert _visible_mods(selector) == ["乙"]


def test_mod_row_is_found_by_its_tp2(
    qtbot: QtBot, catalogue: ModCatalogue, rules: RuleManager
) -> None:
    catalogue.mods["bear"] = Mod(
        {
            "id": "bear",
            "name": "Improved weapon",
            "links": {},
            "tp2": "7C#Foebane",
            "games": ["eet"],
            "components": {"0": {"type": "std"}},
        }
    )
    selector = ComponentSelector(catalogue, SelectionController())
    qtbot.addWidget(selector)
    selector.reload()

    selector._proxy_model.set_filter_criteria(FilterCriteria(text="7C#FOE"))

    assert _visible_mods(selector) == ["Improved weapon"]


def test_language_change_renames_the_mod_rows(selector: ComponentSelector, catalogue) -> None:
    catalogue.mods["b"] = _locally_named_mod("b", "乙")

    selector.retranslate_ui()

    assert (
        IndexManager.get_indexes().get_tree_item(ComponentReference.for_mod("b")).text() == "乙"
    )


def test_violation_icons_cover_the_whole_branch(selector: ComponentSelector) -> None:
    indexes = IndexManager.get_indexes()
    mod = ComponentReference.for_mod("demo")
    sub = ComponentReference.from_string("demo:1")
    prompt = ComponentReference.from_string("demo:1.1")
    answer = ComponentReference.from_string("demo:1.1.A")
    indexes.register_parent_child(mod, [sub])
    indexes.register_parent_child(sub, [prompt])
    indexes.register_parent_child(prompt, [answer])
    indexes.add_selection_violation(_violation((answer,), (COMPONENT_A,), RuleSeverity.WARNING))
    indexes.add_selection_violation(_violation((mod,), (COMPONENT_B,)))

    icons = selector._status_delegate._get_icons_for_reference

    assert [icon for icon, _ in icons(mod)] == ["✗", "⚠"]
    assert [icon for icon, _ in icons(sub)] == ["⚠"]
    assert icons(ComponentReference.for_mod("a")) == []


def test_violations_filter_shows_mods_through_their_components_only(
    selector: ComponentSelector,
) -> None:
    indexes = IndexManager.get_indexes()
    # Known gap (AN-03): the mod's own violations do not keep it in the filter.
    indexes.add_selection_violation(_violation((ComponentReference.for_mod("b"),), ()))
    indexes.add_selection_violation(_violation((COMPONENT_A,), ()))

    selector._proxy_model.set_show_violations_only(True)

    assert _visible_mods(selector) == ["a"]


def _status_text(mod_id: str) -> str:
    mod_item = IndexManager.get_indexes().get_tree_item(ComponentReference.for_mod(mod_id))
    return mod_item.model().item(mod_item.row(), 1).text()


def test_cascade_shows_the_checks_and_the_mod_status_once_done(
    qtbot: QtBot, selector: ComponentSelector
) -> None:
    changed_rows = []
    selector.model().dataChanged.connect(lambda top, *_: changed_rows.append(top.data()))
    option = ComponentReference.from_string("demo:choice_0")
    partial = tr("widget.component_selector.selection.partial", count=1, total=3)

    selector._controller.selection_changed.emit(option, True)
    qtbot.waitUntil(lambda: _status_text("demo") == partial)

    item = IndexManager.get_indexes().get_tree_item(option)
    assert item.checkState() == Qt.CheckState.Checked
    assert item.text() in changed_rows


def test_mod_found_by_a_search_goes_back_to_its_place_once_the_search_is_cleared(
    selector: ComponentSelector, catalogue: ModCatalogue
) -> None:
    # Rows of the catalogue out of alphabetical order
    catalogue.mods = {mod_id: catalogue.mods[mod_id] for mod_id in ("demo", "b", "a")} | {
        "zed": _locally_named_mod("zed", "Zed")
    }
    catalogue.mods["éclair"] = _locally_named_mod("éclair", "Éclair")
    selector.reload()
    # Accented names sort among their letter
    ordered = ["a", "b", "Demo", "Éclair", "Zed"]
    assert _visible_mods(selector) == ordered

    selector._proxy_model.set_filter_criteria(FilterCriteria(text="demo"))
    assert _visible_mods(selector) == ["Demo"]
    selector._proxy_model.set_filter_criteria(FilterCriteria())

    assert _visible_mods(selector) == ordered


def test_selection_only_filter_follows_a_bulk_change(selector: ComponentSelector) -> None:
    selector.set_show_selection_only(True)
    assert _visible_mods(selector) == []

    selector._controller.selections_bulk_changed.emit([COMPONENT_B], [])
    selector.refresh_state_filters()

    assert _visible_mods(selector) == ["b"]
    assert _status_text("b") == tr(
        "widget.component_selector.selection.complete", count=1, total=1
    )


# ========================================
# VIOLATION PANEL
# ========================================


@pytest.fixture
def violation_panel(qtbot: QtBot, catalogue: ModCatalogue):
    from ui.pages.mod_selection.ViolationPanel import ViolationPanel

    indexes = IndexManager.get_indexes()
    for mod_id in ("a", "b"):
        indexes.register_component(catalogue.get_mod_by_id(mod_id).get_component("0"))
    panel = ViolationPanel()
    qtbot.addWidget(panel)
    return panel


def _panel_violations(panel) -> list[RuleViolation]:
    table = panel._table
    return [table.item(row, 0).data(0x0100) for row in range(table.rowCount())]


def test_violation_panel_lists_one_row_per_rule(violation_panel) -> None:
    indexes = IndexManager.get_indexes()
    violation = _violation((COMPONENT_A,), (COMPONENT_B,))
    indexes.add_selection_violation(violation)
    indexes.add_selection_violation(RuleViolation(violation.rule, (COMPONENT_A,)))

    violation_panel.update_for_reference(COMPONENT_A)

    assert len(_panel_violations(violation_panel)) == 1
    assert violation_panel._lbl_title.text() == "[0] "


def test_violation_panel_keeps_the_rule_seen_from_the_component(violation_panel) -> None:
    indexes = IndexManager.get_indexes()
    seen_from_b = _violation((COMPONENT_B,), (COMPONENT_A,))
    seen_from_a = _violation((COMPONENT_A,), (COMPONENT_B,), RuleSeverity.WARNING)
    indexes.add_selection_violation(seen_from_b)
    indexes.add_selection_violation(seen_from_a)

    violation_panel.update_for_reference(COMPONENT_A)

    assert _panel_violations(violation_panel) == [seen_from_a]


def test_violation_panel_lists_optional_dependencies_after_violations(
    violation_panel,
) -> None:
    violation = _violation((COMPONENT_A,), (COMPONENT_B,))
    IndexManager.get_indexes().add_selection_violation(violation)
    optional = OptionalDependencyRule(sources=(COMPONENT_A,), targets=(COMPONENT_B,))
    violation_panel.set_rule_manager(
        SimpleNamespace(optional_dependencies=lambda reference: (optional,))
    )

    violation_panel.update_for_reference(COMPONENT_A)

    notice = _panel_violations(violation_panel)[1]
    assert _panel_violations(violation_panel)[0] == violation
    assert notice.rule is optional
    assert violation_panel._table.item(1, 1).text() == tr(
        "page.selection.violation.type_notice"
    )
    assert violation_panel._table.item(1, 2).text() == tr(
        "rule.message_optional_dependency",
        targets=f"{ABSENT_TARGET_MARK} {COMPONENT_B}",
    )


def test_optional_dependency_names_each_target_with_its_selection_state() -> None:
    other = ComponentReference.from_string("c:0")
    rule = OptionalDependencyRule(sources=(COMPONENT_A,), targets=(COMPONENT_B, other))
    notice = RuleViolation(rule=rule, affected_components=(COMPONENT_A, COMPONENT_B, other))

    message = notice.get_message(COMPONENT_A, {COMPONENT_B})

    assert message == tr(
        "rule.message_optional_dependency",
        targets=f"({SELECTED_TARGET_MARK} {COMPONENT_B} ∨ {ABSENT_TARGET_MARK} {other})",
    )


def test_optional_dependency_lists_each_target_group_on_its_own_line() -> None:
    grouped = ComponentReference.from_string("c:0")
    rule = OptionalDependencyRule(
        sources=(COMPONENT_A,),
        targets=(COMPONENT_B, grouped, OTHER_COMPONENT),
        target_groups=(
            ComponentGroup((COMPONENT_B,)),
            ComponentGroup((grouped, OTHER_COMPONENT)),
        ),
    )
    notice = RuleViolation(rule=rule, affected_components=(COMPONENT_A, *rule.targets))

    message = notice.get_message(COMPONENT_A, {COMPONENT_B}, multiline=True)

    assert message == tr(
        "rule.message_optional_dependency",
        targets=(
            f"\n{SELECTED_TARGET_MARK} {COMPONENT_B}"
            f"\n({ABSENT_TARGET_MARK} {grouped} ∨ {ABSENT_TARGET_MARK} {OTHER_COMPONENT})"
        ),
    )


# ========================================
# MOD DETAILS AND LINKS
# ========================================


@pytest.fixture
def details_panel(qtbot: QtBot):
    from ui.pages.mod_selection.ModDetailsPanel import ModDetailsPanel

    panel = ModDetailsPanel()
    qtbot.addWidget(panel)
    return panel


def _link_labels(panel) -> list[tuple[str, str]]:
    layout = panel._links_layout
    labels = [layout.itemAt(index).widget() for index in range(layout.count())]
    return [(label.toolTip(), label.text().split(">")[1].split("<")[0]) for label in labels]


def test_details_list_each_link_once_under_its_last_name(details_panel) -> None:
    mod = _linked_mod(homepage="https://home", readme="https://home", forums=[FORUM_URL])

    details_panel.update_for_mod(mod)

    assert _link_labels(details_panel) == [
        ("https://home", tr("widget.mod_details.link.readme")),
        (FORUM_URL, f"{tr('widget.mod_details.link.forum')} (G3)"),
    ]
    assert not details_panel._links_widget.isHidden()


def test_details_name_the_mod_after_its_local_name(details_panel) -> None:
    details_panel.update_for_mod(_locally_named_mod("stalker", "潜行者"))
    local_title = details_panel._name_label.text()

    details_panel.update_for_mod(_linked_mod())

    assert local_title == tr(
        "widget.mod_details.local_name", local_name="潜行者", name="stalker"
    )
    assert "潜行者" in local_title and "stalker" in local_title
    assert details_panel._name_label.text() == "Linked"


def test_details_hide_links_and_show_badges(details_panel) -> None:
    details_panel.update_for_mod(_linked_mod())

    badges = details_panel._categories_badges_layout
    assert [badges.itemAt(index).widget().text() for index in range(badges.count())] == [
        "npc",
        "quest",
    ]
    games = details_panel._games_badges_layout
    assert [games.itemAt(index).widget().text() for index in range(games.count())] == ["eet"]
    assert details_panel._links_widget.isHidden()
    assert details_panel._authors_widget.isHidden()


def test_details_show_the_tp2_of_weidu_mods_only(details_panel) -> None:
    details_panel.update_for_mod(_linked_mod())

    assert details_panel._tp2_label.text() == tr("widget.mod_details.tp2", tp2="linked")
    assert not details_panel._tp2_label.isHidden()

    non_weidu = {"links": {}, "games": ["eet"], "components": {}, "weidu": False}
    details_panel.update_for_mod(Mod({"id": "override", "name": "Override", **non_weidu}))

    assert details_panel._tp2_label.isHidden()


def test_mod_menu_offers_the_same_links(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    from ui.pages.mod_selection import ComponentContextMenu as context_menu_module
    from ui.pages.mod_selection.TreeItem import TreeItem

    shown: list[list[str]] = []

    class RecordingMenu(QMenu):
        def exec(self, *args: object) -> None:
            (goto,) = self.findChildren(QMenu)
            shown.append([action.text() for action in goto.actions()])

    monkeypatch.setattr(context_menu_module, "QMenu", RecordingMenu)
    mod = _linked_mod(homepage="https://home", readme="https://readme", forums=[FORUM_URL])
    IndexManager.get_indexes().register_mod(mod)

    context_menu = context_menu_module.ComponentContextMenu(SelectionController(), None)
    context_menu.show_menu(TreeItem.create_mod(mod), None)

    assert shown == [
        [
            tr("widget.mod_details.link.homepage"),
            tr("widget.mod_details.link.readme"),
            f"{tr('widget.mod_details.link.forum')} (G3)",
        ]
    ]


# ========================================
# ORDER LABELS
# ========================================


def test_order_cells_and_conflict_names_show_mod_and_component(catalogue: ModCatalogue) -> None:
    from ui.pages.install_order.ViolationTexts import ViolationTexts
    from ui.pages.InstallOrder import InstallOrderPage

    page = SimpleNamespace(_mod_manager=catalogue)
    mod_cell, component_cell = InstallOrderPage._component_items(page, COMPONENT_A)
    missing_cell, missing_component = InstallOrderPage._component_items(
        page, ComponentReference.from_string("zz:3")
    )
    texts = ViolationTexts(catalogue)

    assert (mod_cell.text(), component_cell.text()) == ("[a] a", "[0] ")
    assert (missing_cell.text(), missing_component.text()) == ("[zz] zz", "[3] ")
    assert texts.describe(COMPONENT_A) == "[a] a — [0]"
    assert texts.describe(ComponentReference.for_mod("b")) == "[b] b"
    assert texts.describe(ComponentReference.from_string("zz:3")) == "zz:3"
