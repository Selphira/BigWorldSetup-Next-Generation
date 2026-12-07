"""Failure injection for catalogue transactions, durable state and portable paths."""

import hashlib
import importlib
import json
from pathlib import Path
import runpy
import sys
from unittest.mock import Mock
import zipfile

from PySide6.QtCore import QSettings
import pytest
from pytestqt.qtbot import QtBot

import constants
from core import atomic_io
from core.ArchiveExtractor import ExtractionFailure, ExtractionResult
from core.DataUpdater import DataUpdater
from core.StateManager import StateManager
from core.TranslationManager import TranslationManager
from tests.conftest import tree_snapshot
from ui.pages.InstallationPage import InstallationPage

updater_module = importlib.import_module("core.DataUpdater")


@pytest.fixture
def update_package(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> tuple[DataUpdater, Path]:
    data, schemas = request.getfixturevalue("small_catalogue")
    archive = tmp_path / "published.zip"
    with zipfile.ZipFile(archive, "w") as package:
        for path in data.rglob("*.json"):
            package.write(path, path.relative_to(data))
    version = {"sha256": hashlib.sha256(archive.read_bytes()).hexdigest()}
    monkeypatch.setattr(updater_module, "DOWNLOADED_CATALOGUE_DIR", data)
    monkeypatch.setattr(updater_module, "SCHEMAS_DIR", schemas)
    updater = DataUpdater()
    monkeypatch.setattr(updater, "_fetch_remote_version", Mock(return_value=version))

    def download(url: str, dest: Path) -> bool:
        dest.write_bytes(archive.read_bytes())
        return True

    monkeypatch.setattr(updater, "_download_file", download)
    return updater, data


def test_update_leaves_only_the_downloaded_catalogue(
    update_package: tuple[DataUpdater, Path],
) -> None:
    updater, data = update_package
    siblings = {path.name for path in data.parent.iterdir()}
    assert updater.update_data()
    assert json.loads((data / "data_version.json").read_text())["sha256"]
    assert {path.name for path in data.parent.iterdir()} == siblings


def test_b01_failed_download_retains_the_catalogue(
    update_package: tuple[DataUpdater, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    updater, data = update_package
    before = tree_snapshot(data)
    failure = Mock(return_value=False)
    monkeypatch.setattr(updater, "_download_file", failure)
    assert not updater.update_data()
    failure.assert_called_once()
    assert tree_snapshot(data) == before


def test_refused_extraction_retains_the_catalogue_and_reports_why(
    update_package: tuple[DataUpdater, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    updater, data = update_package
    before = tree_snapshot(data)
    refusal = ExtractionResult(ExtractionFailure.UNSAFE_PATH, "../escape.json")
    monkeypatch.setattr(updater_module, "extract_archive", Mock(return_value=refusal))
    errors: list[str] = []
    updater.update_error.connect(errors.append)

    assert not updater.update_data()
    assert tree_snapshot(data) == before
    assert len(errors) == 1 and "../escape.json" in errors[0]


def test_catalogue_backup_failure_rolls_back(
    update_package: tuple[DataUpdater, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    updater, data = update_package
    before = tree_snapshot(data)
    monkeypatch.setattr(updater, "_create_backup", Mock(side_effect=OSError("disk failure")))
    assert not updater.update_data()
    assert tree_snapshot(data) == before


def test_catalogue_activation_failure_restores_the_backup(
    update_package: tuple[DataUpdater, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    updater, data = update_package
    before = tree_snapshot(data)
    original = Path.rename

    def fail_activation(path: Path, target: Path) -> Path:
        if path.name == "extracted":
            raise OSError("disk failure")
        return original(path, target)

    monkeypatch.setattr(Path, "rename", fail_activation)
    assert not updater.update_data()
    assert tree_snapshot(data) == before
    assert not data.with_name("data_backup").exists()


def test_rollback_failure_is_recovered_on_next_launch(
    update_package: tuple[DataUpdater, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    updater, data = update_package
    before = tree_snapshot(data)
    original = Path.rename

    def fail_activation_and_restore(path: Path, target: Path) -> Path:
        if target == data:
            raise PermissionError("locked")
        return original(path, target)

    monkeypatch.setattr(Path, "rename", fail_activation_and_restore)
    assert not updater.update_data()
    assert tree_snapshot(data.with_name("data_backup")) == before
    monkeypatch.setattr(Path, "rename", original)
    assert DataUpdater().recover_pending_update()
    assert tree_snapshot(data) == before


@pytest.mark.parametrize("invalid", ["checksum", "schema", "reference", "metadata"])
def test_invalid_package_never_activates(
    update_package: tuple[DataUpdater, Path],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    invalid: str,
) -> None:
    updater, data = update_package
    before = tree_snapshot(data)
    archive = tmp_path / "published.zip"
    if invalid == "metadata":
        monkeypatch.setattr(updater, "_fetch_remote_version", Mock(return_value=None))
    elif invalid == "checksum":
        archive.write_bytes(b"corrupt")
    else:
        with zipfile.ZipFile(archive, "a") as package:
            content = (
                {}
                if invalid == "schema"
                else {
                    "id": "other",
                    "name": "Other",
                    "sequences": [{"game": "bg2ee", "order": ["missing:0"]}],
                }
            )
            package.writestr("games/other.json", json.dumps(content))
        updater._fetch_remote_version.return_value["sha256"] = hashlib.sha256(
            archive.read_bytes()
        ).hexdigest()
    assert not updater.update_data()
    assert tree_snapshot(data) == before


@pytest.fixture
def state_manager(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> StateManager:
    monkeypatch.setattr(StateManager, "STATE_FILE", tmp_path / "state.json")
    manager = StateManager.__new__(StateManager)
    manager.installation_state = manager._load_installation_state()
    return manager


def test_state_atomic_write_failure_retains_previous(
    state_manager: StateManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert state_manager.save_state()
    before = state_manager.STATE_FILE.read_bytes()
    state_manager.installation_state.configuration["selected_game"] = "new"
    monkeypatch.setattr(atomic_io.os, "fsync", Mock(side_effect=OSError("disk full")))
    assert not state_manager.save_state()
    assert state_manager.STATE_FILE.read_bytes() == before
    assert not list(state_manager.STATE_FILE.parent.glob("*.tmp"))


def test_missing_json_file_is_expected_but_unreadable_one_is_reported(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    missing = tmp_path / "missing.json"
    unreadable = tmp_path / "unreadable.json"
    unreadable.write_text("{", encoding="utf-8")

    assert atomic_io.read_json_or(missing, {}, "test file") == {}
    assert not caplog.records
    assert atomic_io.read_json_or(unreadable, {}, "test file") == {}
    assert "Unreadable test file" in caplog.text


def test_json_object_reader_refuses_other_values(tmp_path: Path) -> None:
    listing = tmp_path / "listing.json"
    listing.write_text("[]", encoding="utf-8")

    with pytest.raises(ValueError):
        atomic_io.read_json_object(listing)
    with pytest.raises(FileNotFoundError):
        atomic_io.read_json_object(tmp_path / "missing.json")


def test_text_replaced_atomically_keeps_previous_content_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "nested" / "definition.json"
    atomic_io.write_text_atomic(target, "previous")
    assert target.read_text(encoding="utf-8") == "previous"

    monkeypatch.setattr(atomic_io.os, "fsync", Mock(side_effect=OSError("disk full")))
    with pytest.raises(OSError):
        atomic_io.write_text_atomic(target, "new")

    assert target.read_text(encoding="utf-8") == "previous"
    assert [path.name for path in target.parent.iterdir()] == ["definition.json"]


@pytest.mark.parametrize("corruption", ["{", "[]", '{"version":"future"}', None])
def test_state_recovers_last_valid_backup(
    state_manager: StateManager, corruption: str | None
) -> None:
    state_manager.installation_state.configuration["selected_game"] = "previous"
    assert state_manager.save_state()
    state_manager.installation_state.configuration["selected_game"] = "new"
    assert state_manager.save_state()
    if corruption is None:
        state_manager.STATE_FILE.unlink()
    else:
        state_manager.STATE_FILE.write_text(corruption)
    recovered = state_manager._load_installation_state()
    assert recovered.configuration["selected_game"] == "previous"
    state_manager.installation_state = recovered
    assert state_manager.save_state()
    backup = state_manager.STATE_FILE.with_name("state.json.backup")
    assert StateManager._read_state(backup).configuration["selected_game"] == "previous"


def test_state_save_keeps_previous_version_without_reading_the_file_again(
    state_manager: StateManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_manager.installation_state.configuration["selected_game"] = "previous"
    assert state_manager.save_state()
    state_manager.installation_state.configuration["selected_game"] = "new"
    with monkeypatch.context() as patch:
        patch.setattr(
            "core.StateManager.read_json_object", Mock(side_effect=AssertionError("read"))
        )
        assert state_manager.save_state()

    backup = state_manager.STATE_FILE.with_name("state.json.backup")
    assert StateManager._read_state(backup).configuration["selected_game"] == "previous"
    current = StateManager._read_state(state_manager.STATE_FILE)
    assert current.configuration["selected_game"] == "new"


def test_ui_preference_reaches_the_disk_at_once(tmp_path: Path) -> None:
    settings_file = tmp_path / "settings.ini"
    manager = StateManager.__new__(StateManager)
    manager.settings = QSettings(str(settings_file), QSettings.Format.IniFormat)

    manager.set_ui_categories_collapsed(True)

    assert "selection_categories_collapsed=true" in settings_file.read_text(encoding="utf-8")


def test_paths_do_not_depend_on_cwd(tmp_path: Path) -> None:
    for path in (
        constants.BASE_CATALOGUE_DIR,
        constants.VAR_DIR,
        constants.TOOLS_DIR,
        constants.CACHE_DIR,
        constants.LOG_DIR,
        constants.RESOURCES_DIR,
        constants.STATE_FILE,
        TranslationManager.LOCALES_DIR,
    ):
        assert path.is_absolute()
        assert not path.is_relative_to(tmp_path)
    assert (TranslationManager.LOCALES_DIR / "en_US.json").is_file()


def test_frozen_paths_use_executable_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    executable = tmp_path / "portable" / "BigWorldSetup.exe"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "bundle"), raising=False)
    monkeypatch.delenv(constants.VAR_DIR_ENVIRONMENT_VARIABLE, raising=False)
    paths = runpy.run_path(constants.__file__)
    assert paths["RESOURCE_ROOT"] == executable.parent
    assert paths["VAR_DIR"] == executable.parent / "var"
    assert paths["STATE_FILE"].is_relative_to(paths["VAR_DIR"])


def test_interrupted_activation_recovers_old_catalogue(
    update_package: tuple[DataUpdater, Path],
) -> None:
    updater, data = update_package
    before = tree_snapshot(data)
    updater._create_backup()
    data.mkdir()
    (data / "uncommitted").write_bytes(b"new")
    assert DataUpdater().recover_pending_update()
    assert tree_snapshot(data) == before


@pytest.mark.parametrize("failure", ["version", "commit"])
def test_preparation_and_commit_failures_preserve_catalogue(
    update_package: tuple[DataUpdater, Path],
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    updater, data = update_package
    before = tree_snapshot(data)
    if failure == "version":
        monkeypatch.setattr(
            updater_module, "write_json_atomic", Mock(side_effect=OSError("disk full"))
        )
    else:
        rename = Path.rename

        def fail_commit(path: Path, target: Path) -> Path:
            if target.name == "previous":
                raise PermissionError("locked")
            return rename(path, target)

        monkeypatch.setattr(Path, "rename", fail_commit)
    assert not updater.update_data()
    assert tree_snapshot(data) == before


def test_state_replace_failure_retains_valid_files(
    state_manager: StateManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert state_manager.save_state()
    before = state_manager.STATE_FILE.read_bytes()
    state_manager.installation_state.configuration["selected_game"] = "new"
    replace = Path.replace

    def fail_state_replace(path: Path, target: Path) -> Path:
        if target == state_manager.STATE_FILE:
            raise PermissionError("locked")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", fail_state_replace)
    assert not state_manager.save_state()
    assert state_manager.STATE_FILE.read_bytes() == before
    assert state_manager.STATE_FILE.with_name("state.json.backup").read_bytes() == before


def test_page_reports_persistence_failure(
    state_manager: StateManager,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_manager._mod_manager = Mock()
    page = InstallationPage(state_manager)
    qtbot.addWidget(page)
    monkeypatch.setattr(state_manager, "save_state", Mock(return_value=False))
    dialog = Mock()
    monkeypatch.setattr("ui.pages.InstallationPage.QMessageBox.critical", dialog)
    page.save_state()
    dialog.assert_called_once()
