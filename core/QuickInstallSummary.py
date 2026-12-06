"""What a quick installation will do, shown before it starts.

The summary adds to the plan what the logs cannot tell: the archives still to
download or to provide by hand, and the state of each game folder, which
decides whether a backup is created first, restored first, or whether the
installation cannot start at all.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import logging
from pathlib import Path

from core.ArchiveService import ArchiveService
from core.BackupInfo import BackupInfo, BackupStatus
from core.BackupManager import BackupManager
from core.DownloadManager import ArchiveStatus
from core.GameModels import GameDefinition
from core.Mod import Mod, ModLookup
from core.QuickInstallPlan import QuickInstallPlan

logger = logging.getLogger(__name__)


class FolderState(Enum):
    """What the quick installation does with a game folder before installing."""

    # Unmodded: backed up first, unless a backup of an unmodded game exists
    CLEAN = "clean"
    # Modded: its backup of the unmodded game is restored first
    RESTORABLE = "restorable"
    # Modded without any backup of the unmodded game: nothing can be installed
    BLOCKED = "blocked"


@dataclass(frozen=True, slots=True)
class GameFolderReadiness:
    """State of one game folder of the installation.

    Attributes:
        game_code: Game of the folder, as the sequences and backups name it
        folder: Game folder
        state: What is done with the folder before installing
        clean_backup: Most recent valid backup of the unmodded game, if any
    """

    game_code: str
    folder: Path
    state: FolderState
    clean_backup: BackupInfo | None


@dataclass(frozen=True, slots=True)
class QuickInstallSummary:
    """Plan of the logs, with the archives and game folders it needs.

    Attributes:
        plan: Selection and orders rebuilt from the logs
        folders: State of each game folder, in sequence order
        archive_count: Archives the installation needs
        download_bytes: Size of the archives still to download
        to_download: Mods whose archive is still to download
        manual_archives: Mods whose archive has no download address: the user provides it
    """

    plan: QuickInstallPlan
    folders: tuple[GameFolderReadiness, ...]
    archive_count: int
    download_bytes: int
    to_download: tuple[str, ...]
    manual_archives: tuple[str, ...]

    @property
    def blocked_folders(self) -> tuple[GameFolderReadiness, ...]:
        return tuple(folder for folder in self.folders if folder.state is FolderState.BLOCKED)

    @property
    def can_install(self) -> bool:
        """Whether nothing prevents the installation from starting."""
        return not self.blocked_folders


class QuickInstallSummarizer:
    """Builds the summary of a quick installation plan."""

    def __init__(
        self,
        game: GameDefinition,
        catalogue: ModLookup,
        archive_service: ArchiveService,
        backups: BackupManager,
        platform: str,
    ) -> None:
        self._game = game
        self._catalogue = catalogue
        self._archive_service = archive_service
        self._backups = backups
        self._platform = platform

    def summarize(
        self, plan: QuickInstallPlan, game_dirs: dict[int, Path], download_dir: Path | None
    ) -> QuickInstallSummary:
        """Summarize a plan for the folders the user chose.

        Args:
            plan: Plan rebuilt from the logs
            game_dirs: Game folder of each sequence
            download_dir: Folder of the archives; None counts every archive as missing
        """
        owners = self._archive_owners(plan)
        to_download: list[Mod] = []
        manual_archives: list[str] = []
        for mod in owners:
            status = self._archive_status(mod, download_dir)
            if status is ArchiveStatus.MANUAL_EXPECTED:
                manual_archives.append(mod.id)
            elif status is ArchiveStatus.MISSING:
                to_download.append(mod)

        return QuickInstallSummary(
            plan=plan,
            folders=self.folders(game_dirs),
            archive_count=len(owners),
            download_bytes=sum(self._archive_size(mod) for mod in to_download),
            to_download=tuple(mod.id for mod in to_download),
            manual_archives=tuple(manual_archives),
        )

    # ========================================
    # Archives
    # ========================================

    def _archive_owners(self, plan: QuickInstallPlan) -> list[Mod]:
        """Mods whose archives the selection needs, providers included, once each."""
        owners: dict[str, Mod] = {}
        selected_mods = {
            reference.partition(":")[0] for reference in plan.selected_components()
        }
        for mod_id in sorted(selected_mods):
            mod = self._catalogue.get_mod_by_id(mod_id)
            owner = mod.archive_owner(self._catalogue) if mod else None
            if owner is not None:
                owners[owner.id] = owner
        return list(owners.values())

    def _archive_status(self, mod: Mod, download_dir: Path | None) -> ArchiveStatus:
        if download_dir is None:
            file = mod.get_file_for_platform(self._platform) if mod.has_file() else None
            if file is None or not file.has_download_url():
                return ArchiveStatus.MANUAL_EXPECTED
            return ArchiveStatus.MISSING
        return self._archive_service.resolve(mod, download_dir, self._platform).status

    def _archive_size(self, mod: Mod) -> int:
        file = mod.get_file_for_platform(self._platform) if mod.has_file() else None
        return file.size if file else 0

    # ========================================
    # Game folders
    # ========================================

    def folders(self, game_dirs: dict[int, Path]) -> tuple[GameFolderReadiness, ...]:
        """State of each game folder, once per game even when sequences share it."""
        folders: dict[str, GameFolderReadiness] = {}
        for index, sequence in enumerate(self._game.sequences):
            folder = game_dirs.get(index)
            if folder is None or sequence.game in folders:
                continue
            folders[sequence.game] = self._readiness(sequence.game, folder)
        return tuple(folders.values())

    def _readiness(self, game_code: str, folder: Path) -> GameFolderReadiness:
        clean_backup = next(
            (
                backup
                for backup in self._backups.list_backups([game_code])
                if not backup.is_modded and backup.status is BackupStatus.VALID
            ),
            None,
        )
        if not self._backups.is_game_modded(folder):
            state = FolderState.CLEAN
        elif clean_backup is not None:
            state = FolderState.RESTORABLE
        else:
            state = FolderState.BLOCKED
        logger.info("Game folder %s (%s): %s", folder, game_code, state.value)
        return GameFolderReadiness(game_code, folder, state, clean_backup)
