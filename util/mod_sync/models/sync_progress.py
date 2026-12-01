"""Events a synchronization run reports while it processes the selected mods."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Protocol

from constants import MOD_SYNC_STEP_WEIGHTS

if TYPE_CHECKING:
    # Results depend on the sources, which report their progress with this module
    from util.mod_sync.models.sync_result import ModSyncResult


class SyncStep(Enum):
    """Step of the processing of a mod; the value suffixes ``mod_sync.step.<value>``."""

    PENDING = "pending"
    SOURCE_CHECK = "source_check"
    DOWNLOAD = "download"
    HASH = "hash"
    EXTRACT = "extract"
    PARSE = "parse"
    MERGE = "merge"
    SAVE = "save"

    @property
    def weight(self) -> int:
        """Share of the processing of a mod this step stands for; none while pending."""
        return MOD_SYNC_STEP_WEIGHTS.get(self.value, 0)


@dataclass(frozen=True, slots=True)
class ModEntry:
    """Mod selected for a run, as known before it is processed.

    Attributes:
        tp2_name: Identifier of the mod
        name: Name of the mod, in English
        local_names: Name of the mod in other languages, by language code
        version: Version of the stored definition, None for a new mod
        homepage: Page of the mod, if known
    """

    tp2_name: str
    name: str
    local_names: Mapping[str, str] = field(default_factory=dict)
    version: str | None = None
    homepage: str | None = None

    def name_in(self, language: str) -> str:
        """Return the name of the mod in a language, the English one by default."""
        return self.local_names.get(language) or self.name


class SyncObserver(Protocol):
    """Receives the progress of a run, from the thread running it.

    The mods are processed one after the other: every step and every
    progress reported belongs to the last mod started.
    """

    def mods_selected(self, entries: list[ModEntry]) -> None:
        """The mods the run will process, once the filter is applied."""

    def mod_started(self, tp2_name: str) -> None:
        """The processing of a mod begins."""

    def step_started(self, tp2_name: str, step: SyncStep) -> None:
        """A mod enters a step; a step may be skipped or entered again."""

    def step_progress(self, tp2_name: str, done: int, total: int) -> None:
        """Progress of the current step, in units of work (bytes of a download)."""

    def mod_finished(self, result: ModSyncResult) -> None:
        """A mod is processed; sent again when the TP2 rules pass changes its result."""


class SilentSyncObserver:
    """Observer of a run nobody follows."""

    def mods_selected(self, entries: list[ModEntry]) -> None:
        pass

    def mod_started(self, tp2_name: str) -> None:
        pass

    def step_started(self, tp2_name: str, step: SyncStep) -> None:
        pass

    def step_progress(self, tp2_name: str, done: int, total: int) -> None:
        pass

    def mod_finished(self, result: ModSyncResult) -> None:
        pass


class ModProgress:
    """Reports the steps of one mod, so the parts processing it need not know which mod."""

    def __init__(self, observer: SyncObserver, tp2_name: str):
        self._observer = observer
        self._tp2_name = tp2_name

    def step_started(self, step: SyncStep) -> None:
        self._observer.step_started(self._tp2_name, step)

    def step_progress(self, done: int, total: int) -> None:
        self._observer.step_progress(self._tp2_name, done, total)


# Progress of an archive processed outside of a run
SILENT_PROGRESS = ModProgress(SilentSyncObserver(), "")
