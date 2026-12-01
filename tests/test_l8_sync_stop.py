"""L8: a mod_sync run stops cleanly: nothing of the mod in progress is recorded."""

from email.message import Message
import json
from pathlib import Path
import signal
import sys
import threading
import urllib.error

from PySide6.QtCore import QObject, QSettings, Signal
from PySide6.QtWidgets import QMessageBox
import pytest
from pytestqt.qtbot import QtBot

from constants import MOD_SYNC_STOPPED_EXIT_CODE
from core.TranslationManager import tr
from tests.conftest import OfflineLCCSource, RecordingSyncObserver
from util.mod_sync import __main__ as mod_sync_main
from util.mod_sync import orchestrator as orchestrator_module
from util.mod_sync.gui import sync_dialog as sync_dialog_module
from util.mod_sync.gui.sync_dialog import ModSyncDialog
from util.mod_sync.models.sync_progress import ModProgress, SyncCancelled, SyncStep
from util.mod_sync.models.sync_result import ModSyncResult, SyncConfig, SyncStats, SyncStatus
from util.mod_sync.orchestrator import ModSyncOrchestrator
from util.mod_sync.sources.archive_source import ArchiveSource

PLATFORM = "windows"
# Several download blocks, so a stop can come between two of them
ARCHIVE_CONTENT = b"x" * (ArchiveSource.CHUNK_SIZE * 3)

LCC_MODS = {
    "alpha": {"name": "Alpha", "tp2": "alpha", "games": ["bg2ee"]},
    "beta": {"name": "Beta", "tp2": "beta", "games": ["bg2ee"]},
}


class StoppingObserver(RecordingSyncObserver):
    """Records the run and asks it to stop at the first event matching `stops_at`."""

    def __init__(self, cancel_event: threading.Event, stops_at: tuple) -> None:
        super().__init__()
        self.cancel_event = cancel_event
        self.stops_at = stops_at

    def step_started(self, tp2_name: str, step: SyncStep) -> None:
        super().step_started(tp2_name, step)
        self._stop_on(("step", tp2_name, step))

    def step_progress(self, tp2_name: str, done: int, total: int) -> None:
        super().step_progress(tp2_name, done, total)
        self._stop_on(("progress", tp2_name))

    def mod_finished(self, result: ModSyncResult) -> None:
        super().mod_finished(result)
        self._stop_on(("finished", result.tp2_name))

    def _stop_on(self, event: tuple) -> None:
        if event == self.stops_at:
            self.cancel_event.set()


@pytest.fixture
def lcc(monkeypatch: pytest.MonkeyPatch, offline_lcc: type[OfflineLCCSource]) -> None:
    monkeypatch.setattr(offline_lcc, "MODS", LCC_MODS)


@pytest.fixture
def sync_dirs(tmp_path: Path, lcc: None) -> tuple[Path, Path]:
    """Definitions and archives directories of a run."""
    definitions_dir = tmp_path / "mods"
    archives_dir = tmp_path / "archives"
    definitions_dir.mkdir()
    archives_dir.mkdir()
    return definitions_dir, archives_dir


def store_definition_served_at(definitions_dir: Path, tmp_path: Path, tp2_name: str) -> Path:
    """Store a definition whose archive is not described yet, served through a file:// URL."""
    served_path = tmp_path / "server" / f"{tp2_name}.zip"
    served_path.parent.mkdir(exist_ok=True)
    served_path.write_bytes(ARCHIVE_CONTENT)
    definition_path = definitions_dir / f"{tp2_name}.json"
    definition_path.write_text(
        json.dumps(
            {
                "tp2": tp2_name,
                "games": ["bg2ee"],
                "files": [{"filename": f"{tp2_name}.zip", "download": served_path.as_uri()}],
            }
        ),
        encoding="utf-8",
    )
    return definition_path


def synchronizer(definitions_dir: Path, archives_dir: Path) -> ModSyncOrchestrator:
    config = SyncConfig(
        definitions_dir=definitions_dir,
        archives_dir=archives_dir,
        extract_tp2=False,
        extract_ini=False,
        # LCC alone creates a new mod
        skip_new_without_files=False,
        rule_report_file=definitions_dir.parent / "rules_report.json",
    )
    orchestrator = ModSyncOrchestrator(config)
    orchestrator.archive_source = ArchiveSource(archives_dir, PLATFORM)
    return orchestrator


# ----------------------------------------------------------------------
# Orchestrator
# ----------------------------------------------------------------------


def test_stop_during_a_download_cancels_the_mod_in_progress_and_the_remaining_ones(
    tmp_path: Path, sync_dirs: tuple[Path, Path]
) -> None:
    definitions_dir, archives_dir = sync_dirs
    alpha_path = store_definition_served_at(definitions_dir, tmp_path, "alpha")
    stored_alpha = alpha_path.read_text(encoding="utf-8")
    cancel_event = threading.Event()
    observer = StoppingObserver(cancel_event, ("progress", "alpha"))

    stats = synchronizer(definitions_dir, archives_dir).run(observer, cancel_event)

    # Beta never started: it is only reported cancelled
    assert observer.finished() == [
        ("finished", "alpha", SyncStatus.CANCELLED),
        ("finished", "beta", SyncStatus.CANCELLED),
    ]
    assert ("started", "beta") not in observer.events
    assert (stats.stopped, stats.cancelled) == (True, 2)
    # Definition intact, no partial file, no TP2 rules pass, nothing created
    assert alpha_path.read_text(encoding="utf-8") == stored_alpha
    assert list(archives_dir.iterdir()) == []
    assert not (tmp_path / "rules_report.json").exists()
    assert not (definitions_dir / "beta.json").exists()


def test_mod_saved_before_the_stop_keeps_its_result_without_rules_pass(
    tmp_path: Path, sync_dirs: tuple[Path, Path]
) -> None:
    definitions_dir, archives_dir = sync_dirs
    cancel_event = threading.Event()
    observer = StoppingObserver(cancel_event, ("finished", "alpha"))

    stats = synchronizer(definitions_dir, archives_dir).run(observer, cancel_event)

    assert [(result.tp2_name, result.status) for result in stats.results] == [
        ("alpha", SyncStatus.CREATED),
        ("beta", SyncStatus.CANCELLED),
    ]
    assert (definitions_dir / "alpha.json").exists()
    assert not (definitions_dir / "beta.json").exists()
    assert not (tmp_path / "rules_report.json").exists()
    assert "Cancelled: 1" in stats.get_summary()
    assert "Synchronization stopped" in stats.get_summary()


def test_archive_downloaded_before_the_stop_is_kept_but_not_recorded(
    tmp_path: Path, sync_dirs: tuple[Path, Path]
) -> None:
    definitions_dir, archives_dir = sync_dirs
    alpha_path = store_definition_served_at(definitions_dir, tmp_path, "alpha")
    stored_alpha = alpha_path.read_text(encoding="utf-8")
    cancel_event = threading.Event()
    observer = StoppingObserver(cancel_event, ("step", "alpha", SyncStep.HASH))

    stats = synchronizer(definitions_dir, archives_dir).run(observer, cancel_event)

    assert stats.results[0].status is SyncStatus.CANCELLED
    assert alpha_path.read_text(encoding="utf-8") == stored_alpha
    assert (archives_dir / "alpha.zip").read_bytes() == ARCHIVE_CONTENT


def test_cancelled_mod_keeps_its_stored_version(sync_dirs: tuple[Path, Path]) -> None:
    definitions_dir, archives_dir = sync_dirs
    (definitions_dir / "alpha.json").write_text(
        json.dumps({"tp2": "alpha", "version": "v3", "games": ["bg2ee"]}), encoding="utf-8"
    )
    cancel_event = threading.Event()
    cancel_event.set()

    stats = synchronizer(definitions_dir, archives_dir).run(cancel_event=cancel_event)

    alpha = stats.results[0]
    assert (alpha.status, alpha.previous_version, alpha.version) == (
        SyncStatus.CANCELLED,
        "v3",
        "v3",
    )
    assert alpha.message == "Synchronization stopped"


# ----------------------------------------------------------------------
# Archive source
# ----------------------------------------------------------------------


class FailingOnceArchiveSource(ArchiveSource):
    """Archive source whose first attempt fails transiently while the run is asked to stop."""

    def __init__(self, archives_dir: Path, cancel_event: threading.Event):
        super().__init__(archives_dir, PLATFORM)
        self.cancel_event = cancel_event
        self.attempts = 0

    def _fetch(self, url: str, target_path: Path, progress: ModProgress) -> str | None:
        self.attempts += 1
        target_path.write_bytes(ARCHIVE_CONTENT[:3])
        self.cancel_event.set()
        raise urllib.error.HTTPError(url, 503, "Service Unavailable", Message(), None)


def test_stop_gives_up_the_retries_and_leaves_no_partial_file(tmp_path: Path) -> None:
    archives_dir = tmp_path / "archives"
    cancel_event = threading.Event()
    source = FailingOnceArchiveSource(archives_dir, cancel_event)
    progress = ModProgress(RecordingSyncObserver(), "alpha", cancel_event)

    with pytest.raises(SyncCancelled):
        source.process(
            {"filename": "alpha.zip", "download": "https://example.org/alpha.zip"},
            progress=progress,
        )

    assert source.attempts == 1
    assert list(archives_dir.iterdir()) == []


# ----------------------------------------------------------------------
# Command line
# ----------------------------------------------------------------------


def test_first_interrupt_stops_the_run_and_the_second_one_quits_at_once() -> None:
    cancel_event = threading.Event()
    previous_handler = signal.getsignal(signal.SIGINT)

    with mod_sync_main.InterruptStopsRun(cancel_event):
        signal.raise_signal(signal.SIGINT)
        assert cancel_event.is_set()
        with pytest.raises(KeyboardInterrupt):
            signal.raise_signal(signal.SIGINT)

    assert signal.getsignal(signal.SIGINT) == previous_handler


class StoppedOrchestrator:
    """Orchestrator whose run is stopped at once."""

    def __init__(self, config: SyncConfig) -> None:
        self.config = config

    def run(self, observer: object, cancel_event: threading.Event) -> SyncStats:
        return SyncStats(selected_mods=2, cancelled=2, stopped=True)


def test_stopped_command_line_run_prints_its_summary_and_exits_as_interrupted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(orchestrator_module, "ModSyncOrchestrator", StoppedOrchestrator)
    monkeypatch.setattr(
        sys, "argv", ["mod_sync", "--cli", "--archives-dir", str(tmp_path / "archives")]
    )

    with pytest.raises(SystemExit) as exit_info:
        mod_sync_main.main()

    assert exit_info.value.code == MOD_SYNC_STOPPED_EXIT_CODE
    assert "Cancelled: 2" in capsys.readouterr().out


# ----------------------------------------------------------------------
# Dialog
# ----------------------------------------------------------------------


class RunningWorker(QObject):
    """Worker of a synchronization in progress, until `end` is called."""

    finished = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.running = True
        self.stop_requested = False

    def isRunning(self) -> bool:
        return self.running

    def stop(self) -> None:
        self.stop_requested = True

    def end(self) -> None:
        self.running = False
        self.finished.emit()


@pytest.fixture
def dialog(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModSyncDialog:
    """Dialog of a running synchronization, its settings kept in a temporary file."""
    settings = QSettings(str(tmp_path / "mod_sync.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(sync_dialog_module, "open_sync_settings", lambda: settings)
    sync_dialog = ModSyncDialog()
    qtbot.addWidget(sync_dialog)
    sync_dialog.show()
    sync_dialog.worker = RunningWorker()
    sync_dialog._set_ui_enabled(False)
    return sync_dialog


def answer_confirmation(
    monkeypatch: pytest.MonkeyPatch, answer: QMessageBox.StandardButton
) -> list[str]:
    """Answer the stop confirmations; return the questions asked."""
    questions: list[str] = []

    def question(parent: object, title: str, text: str, *args: object) -> object:
        questions.append(text)
        return answer

    monkeypatch.setattr(QMessageBox, "question", question)
    return questions


def test_stop_button_stops_the_run_once_confirmed(
    dialog: ModSyncDialog, monkeypatch: pytest.MonkeyPatch
) -> None:
    questions = answer_confirmation(monkeypatch, QMessageBox.StandardButton.Yes)

    dialog.stop_button.click()

    assert questions == [tr("mod_sync.stop.confirm")]
    assert dialog.worker.stop_requested
    assert not dialog.stop_button.isEnabled()
    assert dialog.stop_button.text() == tr("mod_sync.stop.stopping")


def test_refused_stop_lets_the_run_go_on(
    dialog: ModSyncDialog, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer_confirmation(monkeypatch, QMessageBox.StandardButton.No)

    dialog.stop_button.click()

    assert not dialog.worker.stop_requested
    assert dialog.stop_button.isEnabled()


def test_closing_during_a_run_stops_it_then_closes_once_it_ends(
    dialog: ModSyncDialog, monkeypatch: pytest.MonkeyPatch
) -> None:
    questions = answer_confirmation(monkeypatch, QMessageBox.StandardButton.Yes)
    worker = dialog.worker

    dialog.close()

    assert questions == [tr("mod_sync.stop.confirm_close")]
    assert worker.stop_requested
    assert dialog.isVisible()

    worker.end()

    assert not dialog.isVisible()


def test_refused_close_during_a_run_keeps_the_dialog_open(
    dialog: ModSyncDialog, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer_confirmation(monkeypatch, QMessageBox.StandardButton.No)

    dialog.close()

    assert not dialog.worker.stop_requested
    assert dialog.isVisible()


def test_closing_after_a_stop_does_not_ask_again(
    dialog: ModSyncDialog, monkeypatch: pytest.MonkeyPatch
) -> None:
    questions = answer_confirmation(monkeypatch, QMessageBox.StandardButton.Yes)
    dialog.stop_button.click()

    dialog.close()
    dialog.worker.end()

    assert questions == [tr("mod_sync.stop.confirm")]
    assert not dialog.isVisible()
