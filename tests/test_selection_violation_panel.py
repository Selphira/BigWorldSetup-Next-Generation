"""Visibility of the violation section on the component selection page."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from pytestqt.qtbot import QtBot

from core.ComponentReference import ComponentReference, IndexManager
from core.RuleManager import RuleManager
from core.Rules import IncompatibilityRule, RuleSeverity, RuleViolation
from core.StateManager import StateManager
from core.TranslationManager import tr
from tests.conftest import ModCatalogue, use_rules

COMPONENT_A = ComponentReference.from_string("a:0")
COMPONENT_B = ComponentReference.from_string("b:0")


@pytest.fixture
def page(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    catalogue: ModCatalogue,
    rules: RuleManager,
):
    from ui.pages.ModSelection import ModSelectionPage

    monkeypatch.setattr(StateManager, "STATE_FILE", tmp_path / "state.json")
    state = StateManager()
    services = Mock()
    services.mods = catalogue
    services.rules = rules

    indexes = IndexManager.get_indexes()
    for mod_id in ("a", "b"):
        indexes.register_component(catalogue.get_mod_by_id(mod_id).get_component("0"))

    selection_page = ModSelectionPage(state, services)
    qtbot.addWidget(selection_page)
    selection_page.resize(1200, 800)
    selection_page.show()
    qtbot.waitExposed(selection_page)

    return selection_page


def _add_incompatibility_between_a_and_b() -> None:
    rule = IncompatibilityRule(
        severity=RuleSeverity.ERROR,
        sources=(COMPONENT_A,),
        targets=(COMPONENT_B,),
    )
    IndexManager.get_indexes().add_selection_violation(
        RuleViolation(rule=rule, affected_components=(COMPONENT_A, COMPONENT_B))
    )


def _click(page, reference: ComponentReference) -> None:
    page._component_selector.item_clicked_signal.emit(reference)


def test_violation_section_is_hidden_until_a_component_with_violations_is_clicked(page) -> None:
    assert page._violation_section.isHidden()

    _click(page, COMPONENT_A)
    assert page._violation_section.isHidden()

    _add_incompatibility_between_a_and_b()
    _click(page, COMPONENT_A)
    assert not page._violation_section.isHidden()

    _click(page, ComponentReference.for_mod("a"))
    assert page._violation_section.isHidden()


def test_violation_section_hides_once_the_last_violation_is_resolved(page) -> None:
    _add_incompatibility_between_a_and_b()
    _click(page, COMPONENT_A)

    IndexManager.get_indexes().clear_selection_violations()
    page._violation_panel.update_for_reference(COMPONENT_A)

    assert page._violation_section.isHidden()


def test_violation_section_comes_back_with_the_user_splitter_sizes(page) -> None:
    _add_incompatibility_between_a_and_b()
    _click(page, COMPONENT_A)
    splitter = page._right_splitter
    total_height = sum(splitter.sizes())
    splitter.setSizes([total_height // 2, total_height - total_height // 2])
    user_sizes = splitter.sizes()

    _click(page, ComponentReference.for_mod("a"))
    _click(page, COMPONENT_B)

    assert splitter.sizes() == user_sizes


def test_error_count_follows_the_whole_selection(page, rules: RuleManager) -> None:
    rule = IncompatibilityRule(
        severity=RuleSeverity.ERROR, sources=(COMPONENT_A,), targets=(COMPONENT_B,)
    )
    use_rules(rules, rule)
    checkbox = page._validation_overrides._chk_ignore_errors

    page.import_selection(["a:0", "b:0"], replace=True)
    assert checkbox.text() == f"{tr('page.selection.ignore_errors')} (1)"

    page.import_selection(["a:0"], replace=True)
    assert checkbox.text() == tr("page.selection.ignore_errors")
