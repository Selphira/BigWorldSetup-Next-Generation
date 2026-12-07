"""Catalogue and rules are published whole, and only after a successful load."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from core.ComponentReference import ComponentReference, IndexManager
from core.ModManager import ModManager
from core.RuleManager import RuleManager, rule_source_file
from core.Rules import IncompatibilityRule
from core.StateManager import StateManager
from core.TranslationManager import SUPPORTED_LANGUAGES
from tests.conftest import OLD_DATE, build_cache, mod_definition, write_json

REPLACED_MOD = {
    "name": "Demo",
    "tp2": "demo",
    "links": {},
    "components": {
        "0": {"type": "std"},
        "choice_0": {"type": "muc", "components": ["10", "11"]},
        "1": {"type": "sub", "prompts": {"1": {"options": ["A", "B"], "default": "A"}}},
    },
}


def _other_language(manager: ModManager) -> str:
    return next(code for code, _ in SUPPORTED_LANGUAGES if code != manager.current_language)


def _references_of(mod_id: str) -> set[ComponentReference]:
    """References of a mod in the catalogue indexes; every child is a key of `parent_index`."""
    indexes = IndexManager.get_indexes()
    return {
        reference
        for index in (indexes.mod_component_index, indexes.parent_index, indexes.children_index)
        for reference in index
        if reference.mod_id == mod_id
    }


@pytest.fixture
def mods(tmp_path: Path) -> ModManager:
    write_json(tmp_path / "mods" / "alpha.json", mod_definition("alpha"), OLD_DATE)
    write_json(tmp_path / "mods" / "demo.json", REPLACED_MOD, OLD_DATE)
    return ModManager(tmp_path / "mods", tmp_path / "custom", tmp_path / "cache")


@pytest.fixture
def mod_rules(mods: ModManager, tmp_path: Path, qtbot: QtBot) -> RuleManager:
    """Rules over a loaded catalogue; "custom" is unknown until added as a custom mod."""
    build_cache(mods, qtbot)
    write_json(
        rule_source_file(tmp_path / "rules", "dependencies"),
        {"rules": [{"rule": "custom(-):alpha(0)"}, {"rule": "demo(0):alpha(0)"}]},
        OLD_DATE,
    )
    manager = RuleManager(mods, tmp_path / "rules")
    assert manager.load_rules(mods.current_language)
    return manager


# ========================================
# LANGUAGE RELOAD
# ========================================


def test_language_failing_to_load_is_not_considered_loaded(
    mods: ModManager, qtbot: QtBot
) -> None:
    manager = mods
    build_cache(manager, qtbot)
    loaded_language = manager.current_language
    target_language = _other_language(manager)
    target_cache = manager._cache_file(target_language)
    built_cache = target_cache.read_bytes()
    target_cache.write_text("{broken", encoding="utf-8")

    assert not manager.reload_for_language(target_language)
    assert manager.current_language == loaded_language

    target_cache.write_bytes(built_cache)
    assert manager.reload_for_language(target_language)
    assert manager.current_language == target_language


# ========================================
# REVISION
# ========================================


def test_each_publication_gives_a_new_revision(
    mods: ModManager, mod_rules: RuleManager, tmp_path: Path
) -> None:
    mod_revision, rule_revision = mods.revision, mod_rules.revision

    assert mods.load_cache()
    assert mod_rules.load_rules(mods.current_language)
    mod_rules.rebuild_indexes()

    assert mods.revision == mod_revision + 1
    assert mod_rules.revision == rule_revision + 2

    write_json(tmp_path / "custom" / "custom.json", mod_definition("custom"), OLD_DATE)
    assert mods.add_mod("custom")
    assert mods.revision == mod_revision + 2


def test_failed_load_keeps_the_revision(mods: ModManager, mod_rules: RuleManager) -> None:
    mod_revision = mods.revision
    mods._cache_file(mods.current_language).write_text("{broken", encoding="utf-8")

    assert not mods.load_cache()
    assert not mods.add_mod("missing")

    assert mods.revision == mod_revision


# ========================================
# RULE PUBLICATION
# ========================================


def test_late_failure_while_indexing_keeps_the_published_rules(
    mods: ModManager, mod_rules: RuleManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    demo = ComponentReference.for_component("demo", "0")
    published_rules = list(mod_rules._rules_by_component[demo])
    revision = mod_rules.revision
    assert published_rules

    def failing_resolution(*args: object) -> set[ComponentReference]:
        raise RuntimeError("injected indexing failure")

    monkeypatch.setattr(RuleManager, "_resolve_refs_globally", staticmethod(failing_resolution))

    assert not mod_rules.load_rules(mods.current_language)

    assert len(mod_rules._all_rules) == 2
    assert mod_rules._rules_by_component[demo] == published_rules
    assert mod_rules.revision == revision


def test_rebuilt_indexes_resolve_the_wildcard_of_an_added_mod(
    mods: ModManager, mod_rules: RuleManager, tmp_path: Path
) -> None:
    custom = ComponentReference.for_component("custom", "0")
    write_json(tmp_path / "custom" / "custom.json", mod_definition("custom"), OLD_DATE)
    assert mods.add_mod("custom")
    assert not mod_rules.selection_violations({custom})

    mod_rules.rebuild_indexes()

    (violation,) = mod_rules.selection_violations({custom})
    assert violation.affected_components[0] == custom


def test_rebuilt_indexes_withdraw_published_violations(mod_rules: RuleManager) -> None:
    demo = ComponentReference.for_component("demo", "0")
    assert mod_rules.validate_selection([demo])
    assert mod_rules.validate_order("eet", 0, [demo])
    assert mod_rules.get_selection_violations(demo)

    mod_rules.rebuild_indexes()

    assert not mod_rules.get_selection_violations(demo)
    assert not mod_rules.get_order_violations(demo)
    assert mod_rules.validate_selection([demo])


# ========================================
# CUSTOM MOD REPLACEMENT
# ========================================


def test_replaced_mod_leaves_no_reference_to_its_former_components(
    mods: ModManager, qtbot: QtBot, tmp_path: Path
) -> None:
    build_cache(mods, qtbot)
    former_references = _references_of("demo")
    write_json(tmp_path / "custom" / "demo.json", mod_definition("demo"), OLD_DATE)

    assert mods.add_mod("demo")

    remaining = _references_of("demo")
    assert remaining == {
        ComponentReference.for_mod("demo"),
        ComponentReference.for_component("demo", "0"),
    }
    assert remaining < former_references
    assert mods.get_mod_by_id("demo").get_component("choice_0") is None
    assert _references_of("alpha")


def test_unreadable_custom_mod_keeps_the_replaced_mod(
    mods: ModManager, qtbot: QtBot, tmp_path: Path
) -> None:
    build_cache(mods, qtbot)
    former_references = _references_of("demo")
    (tmp_path / "custom").mkdir(exist_ok=True)
    (tmp_path / "custom" / "demo.json").write_text("{broken", encoding="utf-8")

    assert not mods.add_mod("demo")

    assert _references_of("demo") == former_references
    assert mods.get_mod_by_id("demo").get_component("choice_0") is not None


def test_added_custom_mod_is_validated_against_wildcard_rules(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mods: ModManager,
    mod_rules: RuleManager,
) -> None:
    from ui.pages.ModSelection import ModSelectionPage

    monkeypatch.setattr(StateManager, "STATE_FILE", tmp_path / "state.json")
    state = StateManager()
    monkeypatch.setattr(state, "get_mod_manager", lambda: mods)
    monkeypatch.setattr(state, "get_rule_manager", lambda: mod_rules)
    page = ModSelectionPage(state)
    qtbot.addWidget(page)
    page.load_state()
    write_json(tmp_path / "custom" / "custom.json", mod_definition("custom"), OLD_DATE)
    custom = ComponentReference.for_component("custom", "0")

    page._publish_scanned_mods(["custom"])
    page._selection_controller.select_bulk([custom])
    page._trigger_validation()

    assert mod_rules.get_selection_violations(custom)


def test_rules_of_an_added_custom_mod_apply_at_once(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mods: ModManager,
    mod_rules: RuleManager,
) -> None:
    from ui.pages.ModSelection import ModSelectionPage

    monkeypatch.setattr(StateManager, "STATE_FILE", tmp_path / "state.json")
    state = StateManager()
    monkeypatch.setattr(state, "get_mod_manager", lambda: mods)
    monkeypatch.setattr(state, "get_rule_manager", lambda: mod_rules)
    page = ModSelectionPage(state)
    qtbot.addWidget(page)
    page.load_state()
    definition = {
        **mod_definition("stated"),
        "rules": {"incompatibilities": [{"rule": "stated(0):demo(0)"}]},
    }
    write_json(tmp_path / "custom" / "stated.json", definition, OLD_DATE)
    stated, demo = (ComponentReference.for_component(mod, "0") for mod in ("stated", "demo"))

    page._publish_scanned_mods(["stated"])

    conflicts = {
        frozenset(violation.affected_components)
        for violation in mod_rules.selection_violations({stated, demo})
        if isinstance(violation.rule, IncompatibilityRule)
    }
    assert conflicts == {frozenset({stated, demo})}
