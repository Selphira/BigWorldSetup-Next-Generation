"""Services of the application, built once the catalogue is in place."""

from __future__ import annotations

from dataclasses import InitVar, dataclass, field
from pathlib import Path

from constants import ARCHIVE_REGISTRY_FILE, CACHE_DIR
from core.ArchiveRegistry import ArchiveRegistry
from core.ArchiveService import ArchiveService
from core.BackupManager import BackupManager
from core.CatalogueLocation import CatalogueLocation
from core.DownloadSession import DownloadSession
from core.ExtractionSession import ExtractionSession
from core.GameManager import GameManager
from core.InstallationSession import InstallationSession
from core.ModManager import ModManager
from core.RuleManager import RuleManager
from core.StateManager import StateManager
from core.TaskRunner import TaskRunner


@dataclass
class AppServices:
    """Catalogue, archives, backups and the sessions every page shares.

    The custom mode pages and the quick installation work on the same sessions:
    a run started by one is seen, and can be carried on, by the other.
    """

    state: InitVar[StateManager]
    games: GameManager
    mods: ModManager
    rules: RuleManager
    archives: ArchiveService
    backups: BackupManager = field(default_factory=BackupManager)
    tasks: TaskRunner = field(default_factory=TaskRunner)

    downloads: DownloadSession = field(init=False)
    extraction: ExtractionSession = field(init=False)
    installation: InstallationSession = field(init=False)

    def __post_init__(self, state: StateManager) -> None:
        self.downloads = DownloadSession(state, self)
        self.extraction = ExtractionSession(state, self)
        self.installation = InstallationSession(state, self)

    @classmethod
    def load(
        cls, state: StateManager, registry_file: Path = ARCHIVE_REGISTRY_FILE
    ) -> AppServices:
        """Services reading the active catalogue; the games and mods are loaded later."""
        catalogue = CatalogueLocation.active()
        tasks = TaskRunner()
        mods = ModManager(
            mods_dir=catalogue.mods_dir, cache_dir=CACHE_DIR, follow_thread=tasks.follow
        )
        return cls(
            state,
            tasks=tasks,
            games=GameManager(catalogue.games_dir),
            mods=mods,
            rules=RuleManager(mods, rules_dir=catalogue.rules_dir),
            archives=ArchiveService(ArchiveRegistry.load(registry_file)),
        )
