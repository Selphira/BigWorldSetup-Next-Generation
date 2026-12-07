"""Phases of a quick installation chained by the runner, without any page."""

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pytestqt.qtbot import QtBot

from core.ArchiveRegistry import ArchiveRegistry
from core.ArchiveStatus import ArchiveInfo, ArchiveStatus
from core.BackupInfo import BackupInfo
from core.BackupManager import BackupError
from core.DownloadSession import ProgressPhase
from core.GameModels import GameDefinition
from core.Mod import Mod
from core.QuickInstallRunner import QuickInstallRunner, QuickPhase
from core.TranslationManager import tr
from tests.conftest import ModCatalogue, start_detached

GAME = GameDefinition.from_dict(
    {"id": "bg2ee", "name": "BG2EE", "sequences": [{"game": "bg2ee"}]}
)


def mod(mod_id: str, provided_by: str | None = None) -> Mod:
    data = {"id": mod_id, "links": {}, "components": {"0": {"type": "std"}}}
    if provided_by:
        data["provided_by"] = provided_by
    return Mod(data)


@pytest.fixture
def game_dir(tmp_path: Path) -> Path:
    folder = tmp_path / "game"
    folder.mkdir()
    return folder


@pytest.fixture
def state(tmp_path: Path, game_dir: Path) -> Mock:
    state = Mock()
    state.get_game_manager.return_value.get.side_effect = {"bg2ee": GAME}.get
    state.get_selected_game.return_value = "bg2ee"
    state.get_game_path.return_value = game_dir
    state.get_backup_folder.return_value = str(tmp_path / "backups")
    state.get_download_folder.return_value = str(tmp_path / "downloads")
    state.get_mod_manager.return_value = ModCatalogue(
        [mod("big"), mod("extra", provided_by="big"), mod("small")]
    )
    state.get_archive_registry.return_value = ArchiveRegistry.load(tmp_path / "archives.json")
    state.get_page_option.side_effect = lambda page, option, default: default
    state.get_selected_components.return_value = ["big:0", "extra:0", "small:0"]
    state.get_install_order.return_value = {0: ["big:0", "extra:0", "small:0"]}
    return state


@pytest.fixture
def runner(state: Mock, monkeypatch: pytest.MonkeyPatch) -> QuickInstallRunner:
    """Runner whose phases have nothing to do, the installation failing to open."""
    runner = QuickInstallRunner(state, start_detached)
    monkeypatch.setattr(runner.backups, "list_backups", lambda codes: ["existing backup"])
    monkeypatch.setattr(runner.backups, "is_game_modded", lambda folder: False)
    monkeypatch.setattr(runner.downloads, "load", Mock())
    monkeypatch.setattr(runner.downloads, "download_all_missing", Mock())
    monkeypatch.setattr(runner.extraction, "load", Mock())
    monkeypatch.setattr(runner.installation, "open", Mock(return_value=None))
    return runner


def record(runner: QuickInstallRunner) -> list[tuple]:
    events = []
    runner.phase_started.connect(lambda phase: events.append(("started", phase)))
    runner.issues_found.connect(lambda phase, mods: events.append(("issues", phase, mods)))
    runner.failed.connect(lambda message: events.append(("failed",)))
    runner.stopped.connect(lambda: events.append(("stopped",)))
    return events


def clean_backup(runner: QuickInstallRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    """The game has a valid backup of its unmodded state."""
    backup = BackupInfo("clean", "bg2ee", "BG2EE", Path("game"), datetime(2026, 1, 1), 1, 1)
    monkeypatch.setattr(runner.backups, "list_backups", lambda codes: [backup])


def test_phases_follow_each_other_until_the_installation(
    runner: QuickInstallRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    clean_backup(runner, monkeypatch)
    events = record(runner)

    runner.start()

    assert events == [
        ("started", QuickPhase.BACKUP),
        ("started", QuickPhase.DOWNLOAD),
        ("started", QuickPhase.EXTRACTION),
        ("started", QuickPhase.INSTALLATION),
        ("stopped",),
    ]
    assert not runner.is_running


def test_unmodded_game_without_backup_is_backed_up_first(
    qtbot: QtBot, runner: QuickInstallRunner, monkeypatch: pytest.MonkeyPatch, game_dir: Path
) -> None:
    monkeypatch.setattr(runner.backups, "list_backups", lambda codes: [])
    create = Mock(return_value=None)
    monkeypatch.setattr(runner.backups, "create_backup", create)
    events = record(runner)

    runner.start()
    qtbot.waitUntil(lambda: ("started", QuickPhase.DOWNLOAD) in events)

    assert create.call_args.args[:3] == ("bg2ee", "BG2EE", game_dir)


def test_modded_game_is_restored_from_its_clean_backup(
    qtbot: QtBot, runner: QuickInstallRunner, monkeypatch: pytest.MonkeyPatch, game_dir: Path
) -> None:
    clean_backup(runner, monkeypatch)
    monkeypatch.setattr(runner.backups, "is_game_modded", lambda folder: True)
    restore = Mock(return_value=None)
    monkeypatch.setattr(runner.backups, "restore_backup", restore)
    events = record(runner)

    runner.start()
    qtbot.waitUntil(lambda: ("started", QuickPhase.DOWNLOAD) in events)

    assert restore.call_args.args[:2] == ("clean", game_dir)


def test_failed_backup_stops_the_run(
    qtbot: QtBot, runner: QuickInstallRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner.backups, "list_backups", lambda codes: [])
    monkeypatch.setattr(
        runner.backups, "create_backup", Mock(side_effect=BackupError("disk full"))
    )
    messages = []
    runner.failed.connect(messages.append)

    runner.start()
    qtbot.waitUntil(lambda: bool(messages))

    assert messages == ["disk full"]
    assert runner.phase is QuickPhase.BACKUP and not runner.is_running


def test_modded_game_without_clean_backup_stops_before_anything(
    runner: QuickInstallRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner.backups, "list_backups", lambda codes: [])
    monkeypatch.setattr(runner.backups, "is_game_modded", lambda folder: True)
    events = record(runner)

    runner.start()

    assert events == [("started", QuickPhase.BACKUP), ("failed",), ("stopped",)]


def test_unusable_archives_wait_then_their_mods_are_left_out(
    runner: QuickInstallRunner, state: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    clean_backup(runner, monkeypatch)

    def load(_download_dir: Path) -> None:
        runner.downloads.archives = {
            mod_id: ArchiveInfo(mod_id, f"{mod_id}.zip", None, "")
            for mod_id in ("big", "small")
        }
        runner.downloads.statuses = {"big": ArchiveStatus.ERROR, "small": ArchiveStatus.VALID}

    monkeypatch.setattr(runner.downloads, "load", load)
    events = record(runner)

    runner.start()

    assert events[-1] == ("issues", QuickPhase.DOWNLOAD, ["big"])
    assert not runner.is_running

    runner.ignore(["big"])

    # The provided mod goes with the archive of its provider
    state.set_selected_components.assert_called_once_with(["small:0"])
    state.set_install_order.assert_called_once_with({0: ["small:0"]})
    # Kept with the state, for the report of a run resumed after a restart
    state.set_page_option.assert_called_once_with(
        "quick_install", "left_out_mods", ["big", "extra"]
    )
    assert ("started", QuickPhase.EXTRACTION) in events


def test_open_installation_run_resumes_with_the_installation(
    runner: QuickInstallRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(type(runner), "is_resumable", property(lambda self: True))
    events = record(runner)

    runner.start()

    assert events == [("started", QuickPhase.INSTALLATION), ("stopped",)]


def test_unreadable_journal_stops_before_any_backup_touches_the_game(
    runner: QuickInstallRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner.installation.executor.journal_path.parent.mkdir(parents=True, exist_ok=True)
    runner.installation.executor.journal_path.write_text("{damaged", encoding="utf-8")
    restore = Mock()
    monkeypatch.setattr(runner.backups, "restore_backup", restore)
    events = record(runner)

    runner.start()

    assert events == [("started", QuickPhase.INSTALLATION), ("failed",), ("stopped",)]
    restore.assert_not_called()


def test_progress_tells_which_archive_is_being_extracted(runner: QuickInstallRunner) -> None:
    runner.phase = QuickPhase.EXTRACTION
    runner.extraction.extractions = {
        "demo": SimpleNamespace(archive_path=Path("downloads") / "demo-v2.zip")
    }
    progress = []
    runner.progress.connect(lambda *args: progress.append(args))

    runner.extraction.extraction_started.emit("demo", 3, 10)

    assert progress == [
        (2, 10, tr("page.quick_install.progress.extraction", archive="demo-v2.zip"))
    ]


@pytest.mark.parametrize("phase", list(ProgressPhase))
def test_progress_tells_whether_archives_are_verified_or_downloaded(
    runner: QuickInstallRunner, phase: ProgressPhase
) -> None:
    runner.phase = QuickPhase.DOWNLOAD
    progress = []
    runner.progress.connect(lambda *args: progress.append(args))

    runner.downloads.progress_started.emit(4, phase)

    assert progress == [(0, 4, tr(f"page.quick_install.progress.{phase.name.lower()}"))]
