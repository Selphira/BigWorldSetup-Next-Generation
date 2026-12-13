"""Background thread running a synchronization and relaying its progress to the window."""

from __future__ import annotations

import logging
import math
import threading
import time

from PySide6.QtCore import QThread, Signal

from constants import PROGRESS_PERCENT_MAXIMUM
from util.mod_sync.models.sync_progress import ListStep, ModEntry, SyncStep
from util.mod_sync.models.sync_result import ModSyncResult, SyncConfig
from util.mod_sync.orchestrator import ModSyncOrchestrator

# Shortest delay between two progress updates of a step sent to the window:
# a download reports every block
MOD_SYNC_PROGRESS_INTERVAL_SECONDS = 0.1


logger = logging.getLogger(__name__)


class SyncWorker(QThread):
    """Runs a synchronization without blocking the window.

    It observes the run and relays its events as signals, received in the
    thread of the window.

    Signals:
        list_stepped: Reading done before the mods are selected (ListStep, done, total)
        selection_made: Mods the run will process (list[ModEntry])
        mod_begun: Processing of a mod begins (tp2)
        step_changed: A mod enters a step (tp2, SyncStep)
        step_percent: Progress of the current step, at most once per interval (tp2, percent)
        mod_done: A mod is processed, or processed again by the rules pass (ModSyncResult)
        rules_written: Progress of the rules pass (mods done, mods in the pass)
        completed: The run ended, completely or stopped (SyncStats)
        error: The run failed before its end (error message)
    """

    list_stepped = Signal(object, int, int)
    selection_made = Signal(object)
    mod_begun = Signal(str)
    step_changed = Signal(str, object)
    step_percent = Signal(str, int)
    mod_done = Signal(object)
    rules_written = Signal(int, int)
    completed = Signal(object)
    error = Signal(str)

    def __init__(self, config: SyncConfig):
        """Initialize worker.

        Args:
            config: Synchronization configuration
        """
        super().__init__()
        self.config = config
        self._last_progress_time = -math.inf
        self._cancel_event = threading.Event()

    @property
    def stop_requested(self) -> bool:
        return self._cancel_event.is_set()

    def stop(self) -> None:
        """Ask the run to stop; it ends once the mod in progress is cancelled."""
        self._cancel_event.set()

    def run(self) -> None:
        """Run synchronization in background thread."""
        try:
            orchestrator = ModSyncOrchestrator(self.config)
            stats = orchestrator.run(self, self._cancel_event)
            self.completed.emit(stats)

        except Exception as e:
            logger.error(f"Synchronization error: {e}", exc_info=True)
            self.error.emit(str(e))

    # ------------------------------------------------------------------
    # SyncObserver, called from the worker thread
    # ------------------------------------------------------------------

    def list_progress(self, step: ListStep, done: int, total: int) -> None:
        self.list_stepped.emit(step, done, total)

    def mods_selected(self, entries: list[ModEntry]) -> None:
        self.selection_made.emit(list(entries))

    def mod_started(self, tp2_name: str) -> None:
        self.mod_begun.emit(tp2_name)

    def step_started(self, tp2_name: str, step: SyncStep) -> None:
        # The first progress of a step is always shown
        self._last_progress_time = -math.inf
        self.step_changed.emit(tp2_name, step)

    def step_progress(self, tp2_name: str, done: int, total: int) -> None:
        # A download reports every block: the window is updated at most once
        # per interval, the next step showing what the last update left out
        now = time.monotonic()
        if now - self._last_progress_time < MOD_SYNC_PROGRESS_INTERVAL_SECONDS:
            return

        self._last_progress_time = now
        percent = done * PROGRESS_PERCENT_MAXIMUM // total if total else 0
        self.step_percent.emit(tp2_name, percent)

    def mod_finished(self, result: ModSyncResult) -> None:
        self.mod_done.emit(result)

    def rules_progress(self, done: int, total: int) -> None:
        self.rules_written.emit(done, total)
