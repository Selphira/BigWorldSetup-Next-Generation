"""Short background reads of the synchronization window: the mods to list, the GitHub quota."""

from __future__ import annotations

import logging

from PySide6.QtCore import QThread, Signal

from util.mod_sync.models.sync_progress import ListStep
from util.mod_sync.models.sync_result import SyncConfig
from util.mod_sync.orchestrator import ModSyncOrchestrator
from util.mod_sync.processors.github_processor import GitHubProcessor, GitHubUnavailableError

logger = logging.getLogger(__name__)


class ModListWorker(QThread):
    """Reads LCC and the stored definitions to list the mods a run may process.

    Signals:
        stepped: Reading in progress (ListStep, done, total)
        listed: Mods a run may process (list[ModEntry])
        error: LCC could not be read (error message)
    """

    stepped = Signal(object, int, int)
    listed = Signal(object)
    error = Signal(str)

    def __init__(self, config: SyncConfig):
        super().__init__()
        self.config = config

    def run(self) -> None:
        try:
            self.listed.emit(ModSyncOrchestrator(self.config).list_mods(self))
        except Exception as e:
            logger.error(f"Mod list error: {e}", exc_info=True)
            self.error.emit(str(e))

    def list_progress(self, step: ListStep, done: int, total: int) -> None:
        """ListObserver, called from the worker thread."""
        self.stepped.emit(step, done, total)


class GitHubQuotaWorker(QThread):
    """Asks GitHub how many API requests are left with the token of the tool.

    Signals:
        checked: Requests left (GitHubQuota)
        failed: GitHub did not answer (False) or refused the token (True)
    """

    checked = Signal(object)
    failed = Signal(bool)

    def __init__(self, github_token: str | None):
        super().__init__()
        self.github_token = github_token

    def run(self) -> None:
        try:
            self.checked.emit(GitHubProcessor(self.github_token).quota())
        except GitHubUnavailableError as e:
            logger.warning(f"GitHub quota not read: {e}")
            self.failed.emit(e.token_rejected)
