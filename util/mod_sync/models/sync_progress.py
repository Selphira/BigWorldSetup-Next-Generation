"""Events a synchronization run reports while it processes the selected mods."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
import threading
from typing import TYPE_CHECKING, Protocol

from constants import PROGRESS_PERCENT_MAXIMUM

if TYPE_CHECKING:
    # Results depend on the sources, which report their progress with this module
    from util.mod_sync.models.sync_result import ModSyncResult


# Share of the processing of a mod each step stands for, by step (SyncStep
# value): the download of an archive outweighs the rest
MOD_SYNC_STEP_WEIGHTS: dict[str, int] = {
    "source_check": 10,
    "download": 50,
    "hash": 10,
    "extract": 10,
    "parse": 10,
    "merge": 5,
    "save": 5,
}


class SyncCancelled(Exception):
    """The run was asked to stop: the mod in progress is left as stored."""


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

    def mod_percent(self, step_percent: int | None = None) -> int:
        """Share of the processing of a mod done once this step reaches a percentage.

        The steps before this one count as done, skipped ones included: a mod
        whose archive is already valid jumps over the download.

        Args:
            step_percent: Progress of this step, None when it reports none
        """
        steps = list(SyncStep)
        done_weight = sum(step.weight for step in steps[: steps.index(self)])
        step_done = self.weight * (step_percent or 0) / PROGRESS_PERCENT_MAXIMUM
        total_weight = sum(step.weight for step in steps)
        return int((done_weight + step_done) * PROGRESS_PERCENT_MAXIMUM / total_weight)


class ListStep(Enum):
    """Reading done before the mods are listed; the value suffixes ``mod_sync.listing.<value>``."""

    CATALOGUE = "catalogue"
    LCC_CACHE = "lcc_cache"
    LCC_DOWNLOAD = "lcc_download"
    DEFINITIONS = "definitions"


@dataclass(frozen=True, slots=True)
class ModEntry:
    """Mod a run may process, as known before it is processed.

    Attributes:
        tp2_name: Identifier of the mod
        name: Name of the mod, in English
        local_names: Name of the mod in other languages, by language code
        version: Version of the stored definition, None for a new mod
        homepage: Page of the mod, if known
        games: Games the mod supports, in lowercase
        definition_path: Definition file of the mod, existing or to create
        pin: Reference the mod is pinned with (commit or archive link), None if not pinned
    """

    tp2_name: str
    name: str
    local_names: Mapping[str, str] = field(default_factory=dict)
    version: str | None = None
    homepage: str | None = None
    games: frozenset[str] = frozenset()
    definition_path: Path | None = None
    pin: str | None = None

    def name_in(self, language: str) -> str:
        """Return the name of the mod in a language, the English one by default."""
        return self.local_names.get(language) or self.name


class ListObserver(Protocol):
    """Receives the reading done before the mods are listed, from the thread doing it."""

    def list_progress(self, step: ListStep, done: int, total: int) -> None:
        """A reading begins or advances: units done out of total, 0 when unknown.

        LCC reports its files, about to be read from the cache or downloaded;
        the definitions report the mods read.
        """


class SyncObserver(ListObserver, Protocol):
    """Receives the progress of a run, from the thread running it.

    The mods are listed first; then they are processed one after the other:
    every step and every progress reported belongs to the last mod started.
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
        """A mod is processed; sent again when the TP2 rules pass changes its result.

        After a stop, it is sent for the mod in progress and for each mod
        left, cancelled without having started.
        """

    def rules_progress(self, done: int, total: int) -> None:
        """Rules pass, after every mod is processed: mods whose rules are written.

        Sent with no mod done when the pass begins, then after each mod; a
        stopped run has no rules pass.
        """


class SilentSyncObserver:
    """Observer of a run nobody follows."""

    def list_progress(self, step: ListStep, done: int, total: int) -> None:
        pass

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

    def rules_progress(self, done: int, total: int) -> None:
        pass


class ModProgress:
    """Reports the steps of one mod, so the parts processing it need not know which mod.

    It also tells them when the run is asked to stop: a step only begins,
    and a download only goes on, while the run is not cancelled.
    """

    def __init__(
        self,
        observer: SyncObserver,
        tp2_name: str,
        cancel_event: threading.Event | None = None,
    ):
        self._observer = observer
        self._tp2_name = tp2_name
        self._cancel_event = cancel_event or threading.Event()

    def checkpoint(self) -> None:
        """Stop the processing of the mod if the run is cancelled.

        Raises:
            SyncCancelled: The run was asked to stop
        """
        if self._cancel_event.is_set():
            raise SyncCancelled

    def wait(self, seconds: float) -> None:
        """Wait before going on, unless the run is cancelled meanwhile.

        Raises:
            SyncCancelled: The run was asked to stop, before or during the wait
        """
        if self._cancel_event.wait(seconds):
            raise SyncCancelled

    def step_started(self, step: SyncStep) -> None:
        """Enter a step, unless the run is cancelled.

        Raises:
            SyncCancelled: The run was asked to stop
        """
        self.checkpoint()
        self._observer.step_started(self._tp2_name, step)

    def step_progress(self, done: int, total: int) -> None:
        self._observer.step_progress(self._tp2_name, done, total)


# Progress of an archive processed outside of a run, which is never cancelled
SILENT_PROGRESS = ModProgress(SilentSyncObserver(), "")
