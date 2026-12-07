"""Freshness and translation fallback of the localized mod and rule caches."""

from collections.abc import Iterator
import importlib
import json
import logging
import os
from pathlib import Path
import threading
from unittest.mock import Mock

from PySide6.QtCore import QCoreApplication
import pytest
from pytestqt.qtbot import QtBot

from core.ComponentReference import ComponentReference, IndexManager
from core.LocalizedCache import fallback_translations, first_text
from core.Mod import Mod
from core.ModManager import CacheBuilderThread, ModManager
from core.RuleManager import RuleManager
from tests.conftest import OLD_DATE, build_cache, mod_definition, start_cache_build, write_json

cache_module = importlib.import_module("core.LocalizedCache")


@pytest.fixture
def mods(tmp_path: Path) -> ModManager:
    write_json(tmp_path / "mods" / "alpha.json", mod_definition("alpha"), OLD_DATE)
    write_json(tmp_path / "mods" / "beta.json", mod_definition("beta"), OLD_DATE)
    return ModManager(tmp_path / "mods", tmp_path / "custom", tmp_path / "cache")


# ========================================
# FRESHNESS
# ========================================


def test_built_cache_is_fresh(mods: ModManager, qtbot: QtBot) -> None:
    build_cache(mods, qtbot)

    assert not mods.needs_cache_rebuild()


def test_rewriting_identical_sources_keeps_the_cache(
    mods: ModManager, qtbot: QtBot, tmp_path: Path
) -> None:
    build_cache(mods, qtbot)
    write_json(tmp_path / "mods" / "alpha.json", mod_definition("alpha"), mtime=10**10)

    assert not mods.needs_cache_rebuild()


@pytest.mark.parametrize(
    "change",
    [
        lambda mods_dir: write_json(
            mods_dir / "alpha.json", mod_definition("renamed"), OLD_DATE
        ),
        lambda mods_dir: (mods_dir / "beta.json").unlink(),
        lambda mods_dir: write_json(mods_dir / "gamma.json", mod_definition("gamma"), OLD_DATE),
    ],
    ids=["replaced by an older file", "removed", "added with an old date"],
)
def test_changed_sources_require_a_rebuild_whatever_their_date(
    mods: ModManager, qtbot: QtBot, tmp_path: Path, change
) -> None:
    build_cache(mods, qtbot)
    for cache_file in [*mods._cache_files(), mods._fingerprint_file()]:
        os.utime(cache_file, (10**10, 10**10))

    change(tmp_path / "mods")

    assert mods.needs_cache_rebuild()


def test_cache_is_stale_when_one_language_is_missing(mods: ModManager, qtbot: QtBot) -> None:
    build_cache(mods, qtbot)
    mods._cache_files()[-1].unlink()

    assert mods.needs_cache_rebuild()


def test_cache_without_fingerprint_is_rebuilt(mods: ModManager, qtbot: QtBot) -> None:
    build_cache(mods, qtbot)
    mods._fingerprint_file().unlink()

    assert mods.needs_cache_rebuild()


def test_missing_mod_sources_require_a_rebuild(tmp_path: Path) -> None:
    manager = ModManager(tmp_path / "mods", tmp_path / "custom", tmp_path / "cache")

    assert manager.needs_cache_rebuild()


def test_complete_rule_cache_without_rule_files_is_kept(
    rules: RuleManager, qtbot: QtBot, tmp_path: Path
) -> None:
    build_cache(rules, qtbot)

    assert not rules.needs_cache_rebuild()

    write_json(tmp_path / "rules" / "order.json", {"rules": []}, OLD_DATE)
    assert rules.needs_cache_rebuild()


@pytest.fixture
def mod_rules(mods: ModManager, qtbot: QtBot, tmp_path: Path) -> RuleManager:
    """Rules built after the mod cache, as at startup."""
    build_cache(mods, qtbot)
    manager = RuleManager(
        mods,
        tmp_path / "rules",
        mods_dir=tmp_path / "mods",
        cache_dir=tmp_path / "cache",
        custom_mods_dir=tmp_path / "custom",
    )
    build_cache(manager, qtbot)
    return manager


def test_rules_of_a_mod_definition_are_rule_cache_sources(
    mods: ModManager, mod_rules: RuleManager, qtbot: QtBot, tmp_path: Path
) -> None:
    write_json(
        tmp_path / "mods" / "alpha.json",
        {
            **mod_definition("alpha"),
            "rules": {"order": [{"rule": "alpha(-):beta(-)", "direction": "after"}]},
        },
        OLD_DATE,
    )
    build_cache(mods, qtbot)

    assert mod_rules.needs_cache_rebuild()


def test_rule_cache_freshness_does_not_read_mod_definitions(
    mods: ModManager,
    mod_rules: RuleManager,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    read_bytes = Path.read_bytes

    def refuse_mod_definitions(path: Path) -> bytes:
        assert path.parent != tmp_path / "mods", f"mod definition read: {path.name}"
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", refuse_mod_definitions)

    assert not mod_rules.needs_cache_rebuild()


def test_stale_cache_preparation_fingerprints_its_sources_once(
    mods: ModManager, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    fingerprints: list[str] = []
    fingerprint = mods._source_fingerprint

    def count_fingerprint() -> str:
        fingerprints.append(fingerprint())
        return fingerprints[-1]

    monkeypatch.setattr(mods, "_source_fingerprint", count_fingerprint)

    with qtbot.waitSignal(mods.cache_ready, timeout=10_000):
        mods.prepare_cache()

    assert len(fingerprints) == 1
    assert mods.stored_fingerprint() == fingerprints[0]


# ========================================
# BUILD LIFECYCLE
# ========================================


@pytest.fixture
def blocked_localization(monkeypatch: pytest.MonkeyPatch) -> Iterator[threading.Event]:
    """Holds the mod cache builder on its first entry until the event is set."""
    release = threading.Event()
    localize = CacheBuilderThread._localize_entry

    def wait_then_localize(builder: CacheBuilderThread, entry: dict, language: str) -> dict:
        assert release.wait(10)
        return localize(builder, entry, language)

    monkeypatch.setattr(CacheBuilderThread, "_localize_entry", wait_then_localize)
    yield release
    release.set()


def _watch_outcomes(manager: ModManager | RuleManager) -> Mock:
    outcomes = Mock()
    manager.cache_ready.connect(outcomes.ready)
    manager.cache_error.connect(outcomes.error)
    return outcomes


def _wait_for_builder_end(manager: ModManager | RuleManager, qtbot: QtBot) -> None:
    """Wait until the builder thread ended and every signal it sent was delivered."""
    builder = manager.builder_thread
    qtbot.waitUntil(builder.isFinished, timeout=10_000)
    qtbot.waitUntil(lambda: manager.builder_thread is None, timeout=10_000)
    QCoreApplication.processEvents()


def _build_to_the_end(manager: ModManager | RuleManager, qtbot: QtBot) -> Mock:
    outcomes = _watch_outcomes(manager)
    assert start_cache_build(manager)
    _wait_for_builder_end(manager, qtbot)
    return outcomes


def test_invalid_mod_file_is_skipped_with_a_single_success(
    mods: ModManager, qtbot: QtBot, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "mods" / "broken.json").write_text("{ truncated", encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        outcomes = _build_to_the_end(mods, qtbot)

    outcomes.ready.assert_called_once()
    outcomes.error.assert_not_called()
    assert set(mods.get_all_mods()) == {"alpha", "beta"}
    assert "broken.json" in caplog.text
    assert not mods.needs_cache_rebuild()


def test_invalid_rule_file_is_skipped_with_a_single_success(
    rules: RuleManager, qtbot: QtBot, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules" / "order.json").write_text("{ truncated", encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        outcomes = _build_to_the_end(rules, qtbot)

    outcomes.ready.assert_called_once()
    outcomes.error.assert_not_called()
    assert "order.json" in caplog.text


def test_build_without_valid_source_ends_with_a_single_error(
    tmp_path: Path, qtbot: QtBot
) -> None:
    (tmp_path / "mods").mkdir()
    (tmp_path / "mods" / "broken.json").write_text("{ truncated", encoding="utf-8")
    manager = ModManager(tmp_path / "mods", tmp_path / "custom", tmp_path / "cache")

    outcomes = _build_to_the_end(manager, qtbot)

    outcomes.error.assert_called_once()
    outcomes.ready.assert_not_called()
    assert not manager._fingerprint_file().exists()


@pytest.mark.parametrize("failing_file", ["fingerprint", "language cache"])
def test_failed_cache_write_ends_with_a_single_error(
    mods: ModManager, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, failing_file: str
) -> None:
    failing_path = (
        mods._fingerprint_file() if failing_file == "fingerprint" else mods._cache_files()[-1]
    )
    write = cache_module.write_json_atomic

    def write_or_fail(path: Path, value: object) -> None:
        if path == failing_path:
            raise OSError("disk full")
        write(path, value)

    monkeypatch.setattr(cache_module, "write_json_atomic", write_or_fail)

    outcomes = _build_to_the_end(mods, qtbot)

    outcomes.error.assert_called_once()
    outcomes.ready.assert_not_called()
    assert not mods._fingerprint_file().exists()
    assert mods.needs_cache_rebuild()


def test_build_request_during_a_build_is_refused(
    mods: ModManager, qtbot: QtBot, blocked_localization: threading.Event
) -> None:
    outcomes = _watch_outcomes(mods)
    assert start_cache_build(mods)
    running_builder = mods.builder_thread

    assert not start_cache_build(mods)
    assert mods.builder_thread is running_builder

    blocked_localization.set()
    _wait_for_builder_end(mods, qtbot)
    outcomes.ready.assert_called_once()
    outcomes.error.assert_not_called()


def test_stopped_build_ends_with_a_single_error(
    mods: ModManager, qtbot: QtBot, blocked_localization: threading.Event
) -> None:
    outcomes = _watch_outcomes(mods)
    assert start_cache_build(mods)

    mods.builder_thread.stop()
    blocked_localization.set()
    _wait_for_builder_end(mods, qtbot)

    outcomes.error.assert_called_once()
    outcomes.ready.assert_not_called()
    assert mods.needs_cache_rebuild()


def test_rebuild_requested_on_cache_ready_is_started(mods: ModManager, qtbot: QtBot) -> None:
    build_cache(mods, qtbot)
    restarted: list[bool] = []

    def rebuild_once(_loaded: bool) -> None:
        mods.cache_ready.disconnect(rebuild_once)
        restarted.append(start_cache_build(mods))

    mods.cache_ready.connect(rebuild_once)

    build_cache(mods, qtbot)
    _wait_for_builder_end(mods, qtbot)

    assert restarted == [True]


# ========================================
# CATALOGUE SUBSTITUTION
# ========================================


def test_reloaded_catalogue_leaves_no_reference_to_a_removed_mod(
    mods: ModManager, qtbot: QtBot, tmp_path: Path
) -> None:
    build_cache(mods, qtbot)
    indexes = IndexManager.get_indexes()
    assert ComponentReference.for_mod("beta") in indexes.mod_component_index

    (tmp_path / "mods" / "beta.json").unlink()
    build_cache(mods, qtbot)

    assert set(mods.get_all_mods()) == {"alpha"}
    assert not any(ref.mod_id == "beta" for ref in indexes.mod_component_index)
    assert not any(ref.mod_id == "beta" for ref in indexes.children_index)


def test_failed_cache_load_keeps_the_loaded_catalogue(mods: ModManager, qtbot: QtBot) -> None:
    build_cache(mods, qtbot)
    mods._cache_file(mods.current_language).write_text(
        json.dumps([mod_definition("alpha"), {"broken": True}]), encoding="utf-8"
    )

    assert not mods.load_cache()

    assert set(mods.get_all_mods()) == {"alpha", "beta"}
    assert ComponentReference.for_mod("beta") in IndexManager.get_indexes().mod_component_index


# ========================================
# TRANSLATION FALLBACK
# ========================================


def test_translation_falls_back_to_first_language_providing_text() -> None:
    translations = {"en_US": "English", "de_DE": "", "fr_FR": "Français"}

    assert first_text(fallback_translations(translations, "fr_FR")) == "Français"
    assert first_text(fallback_translations(translations, "de_DE")) == "English"
    assert first_text(fallback_translations(translations, "ko_KR")) == "English"
    assert first_text(fallback_translations({"en_US": ""}, "fr_FR")) == ""


def test_localized_mod_falls_back_key_by_key() -> None:
    mod = {
        "id": "sample",
        "components": {
            "0": {"type": "std"},
            "1": {"type": "muc", "components": ["10", "11"]},
            "2": {"type": "sub", "prompts": {"a": {"options": ["x", "y"]}}},
        },
        "translations": {
            "en_US": {
                "description": "English description",
                "components": {
                    "0": "Zero",
                    "10": "Ten",
                    "2.a": "Question",
                    "2.a.x": "Answer X",
                },
            },
            "de_DE": {
                "description": "",
                "components": {"1": "Eins", "11": "Elf", "2.a.x": "Antwort X"},
            },
            "fr_FR": {
                "description": "",
                "components": {"0": "Zéro", "2.a.y": "Réponse Y"},
            },
        },
    }

    localized = CacheBuilderThread._localize_mod(mod, "fr_FR")

    assert localized["translations"] == {
        "description": "English description",
        "components": {
            "0": "Zéro",
            "1": "Eins",
            "10": "Ten",
            "11": "Elf",
            "2": "",
            "2.a": "Question",
            "2.a.x": "Answer X",
            "2.a.y": "Réponse Y",
        },
    }
    assert mod["translations"]["fr_FR"]["components"]["0"] == "Zéro"


def test_local_name_is_only_taken_from_the_target_language() -> None:
    mod = {
        "id": "stalker",
        "name": "Stealth Walker",
        "links": {},
        "translations": {"zh_CN": {"name": "潜行者"}, "en_US": {"description": "Text"}},
    }

    chinese = Mod(CacheBuilderThread._localize_mod(mod, "zh_CN"))
    german = Mod(CacheBuilderThread._localize_mod(mod, "de_DE"))

    assert (chinese.name, chinese.local_name) == ("Stealth Walker", "潜行者")
    assert (german.name, german.local_name) == ("Stealth Walker", "Stealth Walker")
