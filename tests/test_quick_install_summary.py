"""Summary of a quick installation: archives to fetch and state of the game folders."""

from datetime import datetime
from pathlib import Path

import pytest

from core.ArchiveRegistry import ArchiveRegistry
from core.ArchiveService import ArchiveService
from core.BackupInfo import BackupInfo, BackupStatus
from core.BackupManager import BackupManager
from core.ComponentReference import ComponentReference
from core.GameModels import GameDefinition
from core.Mod import Mod
from core.QuickInstallPlan import QuickInstallPlan, UnresolvedEntry, UnresolvedReason
from core.QuickInstallSummary import FolderState, QuickInstallSummarizer
from core.WeiDULogParser import WeiDULogEntry
from tests.conftest import ModCatalogue

PLATFORM = "windows"
TRILOGY = GameDefinition.from_dict(
    {
        "id": "trilogy",
        "name": "Trilogy",
        "sequences": [{"game": "first"}, {"game": "second"}],
    }
)


def mod(mod_id: str, size: int, url: str | None = "https://example.invalid/a.zip") -> Mod:
    files = [{"filename": f"{mod_id}.zip", "size": size, "sha256": None, "download": url}]
    return Mod(
        {"id": mod_id, "links": {}, "components": {"0": {"type": "std"}}, "files": files}
    )


@pytest.fixture
def catalogue() -> ModCatalogue:
    provided = Mod(
        {"id": "extra", "links": {}, "provided_by": "big", "components": {"0": {"type": "std"}}}
    )
    return ModCatalogue(
        [mod("big", 1000), mod("small", 10), mod("manual", 5, url=None), provided]
    )


@pytest.fixture
def backups(tmp_path: Path) -> BackupManager:
    manager = BackupManager()
    manager.set_backup_root(tmp_path / "backups")
    return manager


@pytest.fixture
def summarizer(
    tmp_path: Path, catalogue: ModCatalogue, backups: BackupManager
) -> QuickInstallSummarizer:
    service = ArchiveService(ArchiveRegistry.load(tmp_path / "archives.json"))
    return QuickInstallSummarizer(TRILOGY, catalogue, service, backups, PLATFORM)


def plan_of(*references: str) -> QuickInstallPlan:
    order = [ComponentReference.from_string(reference) for reference in references]
    return QuickInstallPlan(selection=set(order), orders={0: order, 1: []})


def game_folder(tmp_path: Path, name: str, modded: bool = False) -> Path:
    folder = tmp_path / name
    folder.mkdir()
    if modded:
        (folder / "WeiDU.log").write_text("~A/A.TP2~ #0 #0 // A\n", encoding="utf-8")
    return folder


def clean_backup(game_code: str) -> BackupInfo:
    return BackupInfo(game_code, game_code, game_code, Path("game"), datetime(2026, 1, 1), 1, 1)


def test_archives_to_download_are_counted_once_with_their_size(
    tmp_path: Path, summarizer: QuickInstallSummarizer
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / "small.zip").write_bytes(b"already downloaded")

    summary = summarizer.summarize(
        plan_of("big:0", "extra:0", "small:0", "manual:0"), {}, downloads
    )

    # The provided mod needs the archive of its provider, counted once
    assert summary.archive_count == 3
    assert summary.to_download == ("big",)
    assert summary.download_bytes == 1000
    assert summary.manual_archives == ("manual",)


def test_without_download_folder_every_archive_is_to_download(
    summarizer: QuickInstallSummarizer,
) -> None:
    summary = summarizer.summarize(plan_of("big:0", "small:0"), {}, None)

    assert summary.to_download == ("big", "small")
    assert summary.download_bytes == 1010


def test_unmodded_game_can_be_installed(
    tmp_path: Path, summarizer: QuickInstallSummarizer
) -> None:
    folders = {0: game_folder(tmp_path, "first"), 1: game_folder(tmp_path, "second")}

    summary = summarizer.summarize(plan_of("big:0"), folders, None)

    assert [folder.state for folder in summary.folders] == [FolderState.CLEAN] * 2
    assert summary.can_install


def test_modded_game_is_restored_from_its_clean_backup_or_blocks(
    tmp_path: Path,
    summarizer: QuickInstallSummarizer,
    backups: BackupManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    modded_backup = clean_backup("first")
    modded_backup.is_modded = True
    incomplete = clean_backup("second")
    incomplete.status = BackupStatus.INCOMPLETE
    available = {"first": [modded_backup, clean_backup("first")], "second": [incomplete]}
    monkeypatch.setattr(backups, "list_backups", lambda codes: available[codes[0]])
    folders = {
        0: game_folder(tmp_path, "first", modded=True),
        1: game_folder(tmp_path, "second", modded=True),
    }

    summary = summarizer.summarize(plan_of("big:0"), folders, None)

    first, second = summary.folders
    assert first.state is FolderState.RESTORABLE
    assert not first.clean_backup.is_modded
    assert second.state is FolderState.BLOCKED
    assert summary.blocked_folders == (second,)
    assert not summary.can_install


def test_unresolved_entries_do_not_block_the_installation(
    summarizer: QuickInstallSummarizer,
) -> None:
    plan = plan_of("big:0")
    entry = WeiDULogEntry("gone", "gone", "GONE/GONE.TP2", "0", "0", "~GONE/GONE.TP2~ #0 #0", 2)
    plan.unresolved.append(UnresolvedEntry(0, entry, UnresolvedReason.UNKNOWN))

    summary = summarizer.summarize(plan, {}, None)

    assert summary.can_install
