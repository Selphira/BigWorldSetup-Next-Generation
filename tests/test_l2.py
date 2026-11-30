"""Backup integrity, interruption recovery and non-destructive path validation."""

from datetime import datetime
import json
import os
from pathlib import Path
import shutil
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.BackupInfo import BackupInfo, BackupStatus
from core.BackupManager import BackupManager
from core.BackupManifest import BackupManifest
from core.BackupNames import BackupNames
from core.BackupSnapshot import BackupSnapshot
from core.TranslationManager import tr
from core.validators.FolderRelationshipValidator import FolderRelationshipValidator
from core.validators.FolderValidator import (
    WritableFolderValidator,
)


@pytest.fixture
def backup(tmp_path: Path) -> tuple[BackupManager, Path, str]:
    game = tmp_path / "Jeu d'épreuve 日本"
    game.mkdir()
    for name in (
        "chitin.key",
        "root.bif",
        "Manuals/readme",
        "data/base.bif",
        "sod-dlc/base.zip",
        "mod/backup/0/original",
        "weidu.log",
        "save/slot/data",
        "portraits/custom.bmp",
    ):
        path = game / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
    (game / "empty").mkdir()
    manager = BackupManager()
    manager.set_backup_root(tmp_path / "backups")
    success, info, error = manager.create_backup("bg2ee", "BG2EE", game, Mock())
    assert success, error
    assert info is not None
    return manager, game, info.backup_id


def test_name_and_notes_given_at_creation_are_kept(tmp_path: Path) -> None:
    game = tmp_path / "game"
    game.mkdir()
    (game / "chitin.key").write_bytes(b"key")
    manager = BackupManager()
    manager.set_backup_root(tmp_path / "backups")
    success, info, error = manager.create_backup(
        "bg2ee", "BG2EE", game, Mock(), custom_name="Before BWS", notes="Clean install"
    )
    assert success, error
    assert info is not None
    stored = manager.load_backup_info(info.backup_id)
    assert stored is not None
    assert (stored.display_name, stored.notes) == ("Before BWS", "Clean install")


def _named_backup(backup_id: str, game_code: str, custom_name: str = "") -> BackupInfo:
    return BackupInfo(
        backup_id=backup_id,
        game_code=game_code,
        game_name=game_code,
        game_path=Path("game"),
        creation_date=datetime(2026, 11, 24),
        total_size=0,
        file_count=0,
        custom_name=custom_name,
    )


@pytest.fixture
def backup_names() -> list[BackupInfo]:
    return [
        _named_backup("BG2EE_1", "bg2ee", "Before BWS"),
        _named_backup("BG2EE_2", "bg2ee"),
        _named_backup("BGEE_1", "bgee", "Vanilla"),
    ]


@pytest.mark.parametrize("name", ["Before BWS", "  before bws ", "BG2EE_2"])
def test_name_shown_by_another_backup_of_the_game_is_used(
    backup_names: list[BackupInfo], name: str
) -> None:
    assert BackupNames(backup_names, ["bg2ee"]).contains(name)


@pytest.mark.parametrize("name", ["", "   ", "Vanilla", "After BWS"])
def test_empty_or_other_installation_name_is_free(
    backup_names: list[BackupInfo], name: str
) -> None:
    assert not BackupNames(backup_names, ["bg2ee"]).contains(name)


def test_installation_spanning_two_games_shares_its_names(
    backup_names: list[BackupInfo],
) -> None:
    eet_names = BackupNames(backup_names, ["bgee", "bg2ee"])
    assert eet_names.contains("Vanilla") and eet_names.contains("Before BWS")


def test_renamed_backup_may_keep_its_own_name(backup_names: list[BackupInfo]) -> None:
    assert not BackupNames(backup_names, ["bg2ee"], "BG2EE_1").contains("Before BWS")


def test_full_snapshot_and_current_user_data(backup: tuple[BackupManager, Path, str]) -> None:
    manager, game, identifier = backup
    before = BackupSnapshot(game).inventory()
    (game / "chitin.key").write_bytes(b"modified")
    (game / "root.bif").unlink()
    (game / "added_mod").mkdir()
    (game / "added_mod" / "extra").write_bytes(b"added")
    (game / "save" / "slot" / "data").write_bytes(b"new save")
    (game / "portraits" / "custom.bmp").unlink()
    current = BackupSnapshot(game).inventory()
    success, recovery, error = manager.restore_backup(identifier, game, Mock())
    assert success, error
    assert recovery is not None
    restored = BackupManifest.from_dict(before).with_current_user_files(
        BackupManifest.from_dict(current)
    )
    assert BackupSnapshot(game).inventory() == restored.to_dict()
    assert BackupSnapshot(recovery / "original").inventory() == current
    assert manager.validate_backup(identifier) == (True, "")
    assert json.loads((recovery / manager.JOURNAL_FILE).read_text())["phase"] == "complete"


def test_backup_counters_and_empty_directories_follow_the_snapshot(tmp_path: Path) -> None:
    game = tmp_path / "game"
    for name, content in (("chitin.key", b"key"), ("data/sub/a.bif", b"abc"), ("b", b"")):
        path = game / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    (game / "empty" / "nested").mkdir(parents=True)
    (game / "data" / "hollow").mkdir()
    snapshot = BackupSnapshot(game).inventory()
    manager = BackupManager()
    manager.set_backup_root(tmp_path / "backups")

    assert manager.calculate_backup_size(game) == 6
    success, info, error = manager.create_backup("bg2ee", "BG2EE", game, Mock())

    assert success, error
    assert info is not None
    assert (info.file_count, info.total_size) == (3, 6)
    backup_files = tmp_path / "backups" / info.backup_id / manager.GAME_FILES_DIR
    assert BackupSnapshot(backup_files).inventory() == snapshot
    assert manager.validate_backup(info.backup_id) == (True, "")

    (game / "empty" / "nested").rmdir()
    (game / "data" / "hollow").rmdir()
    success, _, error = manager.restore_backup(info.backup_id, game, Mock())

    assert success, error
    assert BackupSnapshot(game).inventory() == snapshot


@pytest.mark.parametrize(
    "damage", ["content", "missing", "extra", "directory", "metadata", "manifest"]
)
def test_corrupt_backup_never_moves_game(
    backup: tuple[BackupManager, Path, str],
    damage: str,
) -> None:
    manager, game, identifier = backup
    directory = manager._backup_directory(identifier)
    stored = directory / manager.GAME_FILES_DIR
    if damage == "content":
        path = stored / "chitin.key"
        path.write_bytes(b"x" * path.stat().st_size)
    elif damage == "missing":
        (stored / "chitin.key").unlink()
    elif damage == "extra":
        (stored / "extra").write_bytes(b"extra")
    elif damage == "directory":
        (stored / "empty").rmdir()
    elif damage == "manifest":
        (directory / manager.MANIFEST_FILE).unlink()
    else:
        path = directory / manager.METADATA_FILE
        data = json.loads(path.read_text())
        data["game_code"] = "other"
        path.write_text(json.dumps(data))
    before = BackupSnapshot(game).inventory()
    assert not manager.validate_backup(identifier)[0]
    success, recovery, error = manager.restore_backup(identifier, game, Mock())
    assert not success and error and recovery is None
    assert BackupSnapshot(game).inventory() == before


@pytest.mark.parametrize(
    ("damages", "refusal"),
    [
        (["backup"], tr("backup_manager.error.backup_directory_not_found")),
        (["metadata"], tr("backup_manager.error.metadata_missing")),
        (["game_files"], tr("backup_manager.error.game_files_missing")),
        (["unreadable"], tr("backup_manager.error.invalid_metadata")),
        (["unreadable", "game_files"], tr("backup_manager.error.game_files_missing")),
        (["other_backup"], tr("backup_manager.error.invalid_metadata")),
        (
            ["manifest"],
            tr(
                "backup_manager.error.validation_failed",
                error=tr("backup_manager.error.invalid_backup"),
            ),
        ),
    ],
)
def test_damaged_backup_is_refused_with_its_reason(
    backup: tuple[BackupManager, Path, str], damages: list[str], refusal: str
) -> None:
    manager, _, identifier = backup
    directory = manager._backup_directory(identifier)
    metadata = directory / manager.METADATA_FILE
    for damage in damages:
        if damage == "backup":
            shutil.rmtree(directory)
        elif damage == "metadata":
            metadata.unlink()
        elif damage == "game_files":
            shutil.rmtree(directory / manager.GAME_FILES_DIR)
        elif damage == "unreadable":
            metadata.write_text("{truncated", encoding="utf-8")
        elif damage == "other_backup":
            data = json.loads(metadata.read_text(encoding="utf-8"))
            metadata.write_text(json.dumps(data | {"backup_id": "other"}), encoding="utf-8")
        else:
            (directory / manager.MANIFEST_FILE).unlink()

    assert manager.validate_backup(identifier) == (False, refusal)


def test_backup_without_manifest_is_listed_as_incomplete(
    backup: tuple[BackupManager, Path, str],
) -> None:
    manager, _, identifier = backup
    directory = manager._backup_directory(identifier)
    (directory / manager.MANIFEST_FILE).unlink()

    info = manager.load_backup_info(identifier)
    assert info is not None and info.status == BackupStatus.INCOMPLETE

    (directory / manager.METADATA_FILE).unlink()
    assert manager.load_backup_info(identifier) is None


def test_restore_copies_the_manifest_it_validated(
    backup: tuple[BackupManager, Path, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, game, identifier = backup
    manifest_path = manager._backup_directory(identifier) / manager.MANIFEST_FILE
    before = BackupSnapshot(game).inventory()
    verify = BackupSnapshot.verify

    def verify_then_tamper(snapshot: BackupSnapshot, expected: dict) -> None:
        verify(snapshot, expected)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["tree"]["files"].pop("chitin.key", None)
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    monkeypatch.setattr(BackupSnapshot, "verify", verify_then_tamper)
    success, _, error = manager.restore_backup(identifier, game, Mock())
    monkeypatch.setattr(BackupSnapshot, "verify", verify)

    assert success, error
    assert BackupSnapshot(game).inventory() == before


@pytest.mark.parametrize("boundary", ["prepared", "original_saved", "complete", "publish"])
def test_interrupted_restore_retains_original_and_can_roll_back(
    backup: tuple[BackupManager, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    boundary: str,
) -> None:
    import importlib

    module = importlib.import_module("core.RestoreTransaction")
    manager, game, identifier = backup
    (game / "chitin.key").write_bytes(b"current modified game")
    original = BackupSnapshot(game).inventory()
    write = module.write_json_atomic
    rename = Path.rename

    def write_fault(path: Path, value: dict) -> None:
        if value.get("phase") == boundary:
            raise OSError("injected journal failure")
        write(path, value)

    def rename_fault(path: Path, target: Path) -> Path:
        if boundary == "publish" and path.name == "staged":
            raise OSError("injected publication failure")
        return rename(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(module, "write_json_atomic", write_fault)
        patch.setattr(Path, "rename", rename_fault)
        success, recovery, error = manager.restore_backup(identifier, game, Mock())
    assert not success and recovery is not None and str(recovery) in error
    if (recovery / "original").exists():
        assert BackupSnapshot(recovery / "original").inventory() == original
    else:
        assert BackupSnapshot(game).inventory() == original
    assert manager.recover_restore(recovery) == (True, "")
    assert BackupSnapshot(game).inventory() == original
    assert manager.recover_restore(recovery) == (True, "")


def test_copy_failure_keeps_game_and_does_not_publish_backup(
    backup: tuple[BackupManager, Path, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, game, identifier = backup
    original = BackupSnapshot(game).inventory()
    monkeypatch.setattr(manager, "_copy_files", Mock(side_effect=OSError("disk full")))
    assert not manager.create_backup("bg2ee", "BG2EE", game, Mock())[0]
    assert [info.backup_id for info in manager.list_backups()] == [identifier]
    success, recovery, _ = manager.restore_backup(identifier, game, Mock())
    assert not success and recovery is not None
    assert BackupSnapshot(game).inventory() == original


def test_initial_journal_failure_reports_directory_and_keeps_game(
    backup: tuple[BackupManager, Path, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, game, identifier = backup
    original = BackupSnapshot(game).inventory()
    monkeypatch.setattr(
        "core.RestoreTransaction.write_json_atomic",
        Mock(side_effect=OSError("journal unavailable")),
    )

    success, recovery_dir, error = manager.restore_backup(identifier, game, Mock())

    assert not success
    assert recovery_dir is not None and recovery_dir.is_dir()
    assert str(recovery_dir) in error
    assert BackupSnapshot(game).inventory() == original


def test_space_preflight_on_both_destination_volumes(
    backup: tuple[BackupManager, Path, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, game, identifier = backup
    usage = Mock(return_value=SimpleNamespace(free=0))
    monkeypatch.setattr("shutil.disk_usage", usage)
    before = BackupSnapshot(game).inventory()
    assert not manager.create_backup("bg2ee", "BG2EE", game, Mock())[0]
    assert usage.call_args.args[0] == manager._backup_root
    assert not manager.restore_backup(identifier, game, Mock())[0]
    assert usage.call_args.args[0] == game.parent
    assert BackupSnapshot(game).inventory() == before


@pytest.mark.parametrize(
    "identifier", ["..", "../outside", "a/b", "a\\b", "C:game", ".candidate_x", "game."]
)
def test_backup_id_cannot_escape_root(tmp_path: Path, identifier: str) -> None:
    manager = BackupManager()
    manager.set_backup_root(tmp_path)
    assert not manager.delete_backup(identifier)[0]
    assert manager.load_backup_info(identifier) is None


@pytest.mark.parametrize("relation", ["same", "inside", "outside"])
def test_nested_paths_are_rejected(tmp_path: Path, relation: str) -> None:
    game = tmp_path / "game"
    game.mkdir()
    (game / "chitin.key").write_bytes(b"game")
    manager = BackupManager()
    manager.set_backup_root(
        {"same": game, "inside": game / "backup", "outside": tmp_path}[relation]
    )
    assert not manager.create_backup("game", "Game", game, Mock())[0]
    assert (game / "chitin.key").read_bytes() == b"game"


def test_other_target_is_rejected(
    backup: tuple[BackupManager, Path, str], tmp_path: Path
) -> None:
    manager, _, identifier = backup
    other = tmp_path / "other"
    other.mkdir()
    (other / "chitin.key").write_bytes(b"other version")
    before = BackupSnapshot(other).inventory()
    assert not manager.restore_backup(identifier, other, Mock())[0]
    assert BackupSnapshot(other).inventory() == before


def test_write_probe_preserves_existing_file(tmp_path: Path) -> None:
    sentinel = tmp_path / ".write_test"
    sentinel.write_bytes(b"keep")
    assert WritableFolderValidator().validate(str(tmp_path)) == (True, "")
    assert sentinel.read_bytes() == b"keep"
    assert list(tmp_path.iterdir()) == [sentinel]


def test_archive_and_game_roots_must_be_independent(tmp_path: Path) -> None:
    game, backups, archives = (tmp_path / name for name in ("game", "backups", "archives"))
    assert FolderRelationshipValidator().validate([str(game), str(backups), str(archives)])[0]
    assert not FolderRelationshipValidator().validate(
        [str(game), str(backups), str(game / "archives")]
    )[0]
    assert not FolderRelationshipValidator().validate([str(game), str(backups), str(backups)])[
        0
    ]


def test_junction_is_rejected_without_touching_target(
    backup: tuple[BackupManager, Path, str],
    tmp_path: Path,
) -> None:
    manager, game, identifier = backup
    original = BackupSnapshot(game).inventory()
    target = tmp_path / "outside"
    target.mkdir()
    (target / "kept.txt").write_text("outside the game")
    link = game / "data" / "escape"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)

    assert not manager.create_backup("bg2ee", "BG2EE", game, Mock())[0]
    assert not manager.restore_backup(identifier, game, Mock())[0]
    assert (target / "kept.txt").read_text() == "outside the game"

    if os.name == "nt":
        os.rmdir(link)  # removes the junction only
    else:
        link.unlink()
    assert BackupSnapshot(game).inventory() == original


def test_corrupted_user_save_copy_never_replaces_game(
    backup: tuple[BackupManager, Path, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, game, identifier = backup
    original = BackupSnapshot(game).inventory()
    transfer = manager._transfer

    def corrupt(source: Path, destination: Path, *, move: bool) -> None:
        transfer(source, destination, move=move)
        if source.name == "save":
            (destination / "slot" / "data").write_bytes(b"corrupt")

    monkeypatch.setattr(manager, "_transfer", corrupt)
    assert not manager.restore_backup(identifier, game, Mock())[0]
    assert BackupSnapshot(game).inventory() == original


def test_source_changes_during_creation_are_not_published(
    backup: tuple[BackupManager, Path, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, game, identifier = backup
    copy = shutil.copy2

    def copy_then_change_source(source: Path, destination: Path) -> None:
        copy(source, destination)
        (game / "chitin.key").write_bytes(b"changed after its copy")

    monkeypatch.setattr(shutil, "copy2", copy_then_change_source)
    assert not manager.create_backup("bg2ee", "BG2EE", game, Mock())[0]
    assert [info.backup_id for info in manager.list_backups()] == [identifier]


def test_failed_creation_leaves_no_unfinished_copy(
    backup: tuple[BackupManager, Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, game, identifier = backup
    monkeypatch.setattr(
        BackupSnapshot, "verify", Mock(side_effect=RuntimeError("copy differs"))
    )
    assert not manager.create_backup("bg2ee", "BG2EE", game, Mock())[0]
    assert sorted(path.name for path in (tmp_path / "backups").iterdir()) == [identifier]


def test_game_changed_while_restore_is_prepared_is_not_moved(
    backup: tuple[BackupManager, Path, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, game, identifier = backup
    (game / "chitin.key").write_bytes(b"current modified game")
    copy = shutil.copy2

    def copy_then_change_game(source: Path, destination: Path) -> None:
        copy(source, destination)
        (game / "root.bif").write_bytes(b"written by another program")

    monkeypatch.setattr(shutil, "copy2", copy_then_change_game)
    success, recovery, _ = manager.restore_backup(identifier, game, Mock())

    assert not success and recovery is not None
    assert not (recovery / "original").exists()
    assert (game / "chitin.key").read_bytes() == b"current modified game"


@pytest.mark.parametrize("operation", ["create", "restore"])
def test_progress_rises_steadily_to_completion(
    backup: tuple[BackupManager, Path, str],
    operation: str,
) -> None:
    manager, game, identifier = backup
    from core.TranslationManager import tr

    (game / "data" / "large.bif").write_bytes(b"x" * (3 * 1024 * 1024))
    reports: list[tuple[str, int, int]] = []

    def record(message: str, current: int, total: int) -> None:
        reports.append((message, current, total))

    if operation == "create":
        success = manager.create_backup("bg2ee", "BG2EE", game, record)[0]
    else:
        success = manager.create_backup("bg2ee", "BG2EE", game, Mock())[0]
        assert success
        identifier = manager.list_backups()[0].backup_id
        success = manager.restore_backup(identifier, game, record)[0]

    assert success
    currents = [current for _, current, _ in reports]
    (total,) = {total for _, _, total in reports}
    assert currents == sorted(currents) and currents[-1] == total

    # Hashing moves the bar before the copy, and the last verification still has room.
    copying = tr("backup_manager.progress.copying_file", file="large.bif")
    verifying = tr("backup_manager.progress.verifying_copy")
    first_copy = next(current for message, current, _ in reports if message == copying)
    final_check = next(current for message, current, _ in reports if message == verifying)
    assert first_copy > 0 and final_check < total * 0.8


def test_backup_table_sorts_dates_and_sizes_on_their_value(qtbot) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QTableWidget

    from ui.widgets.TableItems import SortableTableItem

    table = QTableWidget(0, 2)
    qtbot.addWidget(table)
    rows = [
        ("24/11/2026", datetime(2026, 11, 24), "900.0 MB", 900 * 1024**2),
        ("25/10/2026", datetime(2026, 10, 25), "1.2 GB", 1288490188),
        ("01/12/2025", datetime(2025, 12, 1), "50.0 KB", 50 * 1024),
    ]
    for row, (date_text, date, size_text, size) in enumerate(rows):
        table.insertRow(row)
        table.setItem(row, 0, SortableTableItem(date_text, date))
        table.setItem(row, 1, SortableTableItem(size_text, size))

    table.sortItems(0, Qt.SortOrder.DescendingOrder)
    assert [table.item(row, 0).text() for row in range(3)] == [
        "24/11/2026",
        "25/10/2026",
        "01/12/2025",
    ]
    table.sortItems(1, Qt.SortOrder.AscendingOrder)
    assert [table.item(row, 1).text() for row in range(3)] == ["50.0 KB", "900.0 MB", "1.2 GB"]


def test_backup_selection_and_notes_follow_the_sorted_rows(qtbot, tmp_path: Path) -> None:
    from PySide6.QtCore import QPoint, Qt

    from ui.pages.BackupPage import COL_BACKUP_NAME, BackupPage

    def backup(backup_id: str, date: datetime, notes: str) -> BackupInfo:
        return BackupInfo(backup_id, "BG2EE", "BG2EE", tmp_path, date, 0, 0, notes=notes)

    page = BackupPage(Mock())
    qtbot.addWidget(page)
    for info in (
        backup("old", datetime(2025, 1, 1), "first"),
        backup("new", datetime(2026, 1, 1), "second"),
    ):
        page._backups[info.backup_id] = info
    page._refresh_backup_table()
    table = page._backup_table

    table.selectRow(0)

    assert table.item(0, COL_BACKUP_NAME).text() == "new"
    assert page._selected_backup_id == "new"
    assert page._btn_restore.isEnabled()

    table.sortItems(COL_BACKUP_NAME, Qt.SortOrder.DescendingOrder)
    table.selectRow(0)

    assert page._selected_backup_id == "old"
    assert table.key_at(1) == "new"
    assert table.key_at_pos(table.visualItemRect(table.item(1, 0)).center()) == "new"
    assert table.key_at_pos(QPoint(-1, -1)) is None


def test_restore_worker_keeps_recovery_path(tmp_path: Path) -> None:
    from ui.pages.BackupPage import BackupTaskWorker

    manager = Mock(spec=BackupManager)
    manager.restore_backup.return_value = (False, tmp_path, "interrupted")
    worker = BackupTaskWorker(
        lambda progress: manager.restore_backup("backup", tmp_path / "game", progress),
        lambda error: (False, None, error),
    )
    results: list[tuple[bool, Path, str]] = []
    worker.completed.connect(results.append)
    worker.run()
    assert results == [(False, tmp_path, "interrupted")]


def test_backup_operation_error_becomes_its_failure_result() -> None:
    from ui.pages.BackupPage import BackupTaskWorker

    def failing(progress: object) -> tuple[bool, str]:
        raise OSError("disk lost")

    worker = BackupTaskWorker(failing, lambda error: (False, error))
    results: list[tuple[bool, str]] = []
    worker.completed.connect(results.append)
    worker.run()
    assert results == [(False, "disk lost")]


@pytest.fixture
def backup_page(qtbot, monkeypatch: pytest.MonkeyPatch):
    from PySide6.QtWidgets import QMessageBox

    from ui.pages.BackupPage import BackupPage

    page = BackupPage(Mock())
    qtbot.addWidget(page)
    monkeypatch.setattr(page, "_load_backups", Mock())
    monkeypatch.setattr(
        QMessageBox, "question", Mock(return_value=QMessageBox.StandardButton.Yes)
    )
    for name in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, name, Mock())
    return page


def test_backup_deletion_runs_off_the_interface_thread(qtbot, backup_page, tmp_path) -> None:
    import threading

    from PySide6.QtWidgets import QMessageBox

    deleting_threads: list[threading.Thread] = []

    def delete_backup(backup_id: str) -> tuple[bool, str]:
        deleting_threads.append(threading.current_thread())
        return True, ""

    backup_page._backup_manager = Mock(spec=BackupManager)
    backup_page._backup_manager.delete_backup.side_effect = delete_backup
    backup_page._backups["old"] = BackupInfo(
        "old", "BG2EE", "BG2EE", tmp_path, datetime(2025, 1, 1), 0, 0
    )

    backup_page._delete_backup("old")
    assert backup_page._is_operating and not backup_page.can_go_to_previous_page()
    qtbot.waitUntil(lambda: not backup_page._is_operating)

    assert deleting_threads and deleting_threads[0] is not threading.main_thread()
    assert "old" not in backup_page._backups
    QMessageBox.information.assert_called_once()


@pytest.mark.parametrize("deletable", [True, False])
def test_moved_game_files_are_deleted_off_the_interface_thread(
    qtbot, backup_page, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, deletable: bool
) -> None:
    from PySide6.QtWidgets import QMessageBox

    moved = tmp_path / "removed"
    (moved / "override").mkdir(parents=True)
    if not deletable:
        monkeypatch.setattr(shutil, "rmtree", Mock(side_effect=PermissionError("locked")))
    monkeypatch.setattr(backup_page, "_confirm_restore_complete", Mock(return_value=True))
    restored = BackupInfo("old", "BG2EE", "BG2EE", tmp_path, datetime(2025, 1, 1), 0, 0)

    backup_page._on_backup_restored(restored, "BG2EE", True, moved, "")
    assert backup_page._is_operating
    backup_page._load_backups.assert_not_called()
    qtbot.waitUntil(lambda: not backup_page._is_operating)

    assert moved.exists() is not deletable
    assert QMessageBox.warning.called is not deletable
    backup_page._load_backups.assert_called_once()


def test_denied_game_rename_preserves_prepared_copy_and_original_location(
    backup: tuple[BackupManager, Path, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, game, identifier = backup
    before = BackupSnapshot(game).inventory()
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", Mock(side_effect=PermissionError("denied")))
        success, directory, error = manager.restore_backup(identifier, game, Mock())
    assert not success and str(game) in error and "denied" in error
    assert directory and (directory / "staged").is_dir()
    assert not (directory / "original").exists()
    assert (
        json.loads((directory / manager.JOURNAL_FILE).read_text(encoding="utf-8"))["phase"]
        == "prepared"
    )
    assert BackupSnapshot(game).inventory() == before


@pytest.mark.parametrize(
    ("content", "modded"),
    [
        (None, False),
        ("", False),
        ("// Log of Currently Installed WeiDU Mods\n// ~OLD.TP2~ #0 #1\n", False),
        ("~unfinished.tp2~ #0\n~notes.txt~ #0 #1", False),
        ("\ufeff~MOD/SETUP-MOD.TP2~ #0 #0 // Composant installé", True),
    ],
)
def test_backup_detects_only_installed_weidu_components(
    tmp_path: Path,
    content: str | None,
    modded: bool,
) -> None:
    if content is not None:
        (tmp_path / "weidu.log").write_text(content, encoding="utf-8")
    assert BackupManager().is_game_modded(tmp_path) is modded


@pytest.mark.parametrize(
    ("boundary", "game_moved"),
    [("prepared", False), ("original_saved", True), ("publish", True)],
)
def test_restore_failure_says_whether_the_game_folder_was_touched(
    backup: tuple[BackupManager, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    boundary: str,
    game_moved: bool,
) -> None:
    import importlib

    from core.TranslationManager import tr

    module = importlib.import_module("core.RestoreTransaction")
    manager, game, identifier = backup
    write = module.write_json_atomic
    rename = Path.rename

    def write_fault(path: Path, value: dict) -> None:
        if value.get("phase") == boundary:
            raise OSError("injected journal failure")
        write(path, value)

    def rename_fault(path: Path, target: Path) -> Path:
        if boundary == "publish" and path.name == "staged":
            raise OSError("injected publication failure")
        return rename(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(module, "write_json_atomic", write_fault)
        patch.setattr(Path, "rename", rename_fault)
        success, recovery, error = manager.restore_backup(identifier, game, Mock())

    assert not success and recovery is not None
    untouched = tr("backup_manager.error.restore_game_untouched")
    if game_moved:
        assert str(recovery / "original") in error and untouched not in error
    else:
        assert untouched in error and str(recovery / "original") not in error
