"""L12: lifecycle of a run on the installation page, closed only by Finish or Cancel."""

from pathlib import Path
from threading import Event
from unittest.mock import Mock

from PySide6.QtWidgets import QFileDialog, QMessageBox
import pytest
from pytestqt.qtbot import QtBot

from core.InstallationJournal import InstallationJournal, OperationDecision, RunClosure
from core.InstallationWorker import InstallationWorker
from core.TranslationManager import tr
from core.weidu_types import ComponentStatus, InstallResult
from core.WeiDUInstallerEngine import WeiDUInstallerEngine
from tests.conftest import (
    ModCatalogue,
    archived_journal,
    disk_full,
    history,
    open_page,
    result,
    start_run,
    state_for,
)
from ui.pages.installation.InstallationRunController import DecisionDialog, RunAction
from ui.pages.installation.InstallationTable import RowAction
from ui.pages.InstallationPage import InstallationPage

COMPONENT = "a:0"


# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def state(tmp_path: Path, catalogue: ModCatalogue, rules) -> Mock:
    (tmp_path / "weidu.exe").touch()
    return state_for(tmp_path, catalogue, rules, {0: [COMPONENT]}, [COMPONENT])


@pytest.fixture
def questions(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Confirm every question; the texts asked are recorded."""
    asked = []

    def question(_parent, _title, text, *_args, **_kwargs):
        asked.append(text)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", question)
    return asked


def install_successfully(monkeypatch: pytest.MonkeyPatch, launched: list[str]) -> None:
    def install(
        engine, tp2, components, language, extra_args, input_lines, runner_factory, callbacks
    ):
        callbacks.before_launch()
        launched.append(tp2)
        with engine.weidu_log.open("a", encoding="utf-8") as log:
            log.write(f"~{tp2}.tp2~ #0 #0\n")
        return {components[0].comp_id: result(ComponentStatus.SUCCESS)}

    monkeypatch.setattr(WeiDUInstallerEngine, "install_components", install)


def played_run(state: Mock, status: ComponentStatus) -> InstallationJournal:
    """Run whose only component was installed, or failed then accepted as failed."""
    journal = start_run(state)
    if status == ComponentStatus.SUCCESS:
        journal.record(0, {0: result(status)})
    else:
        journal.record(0, {0: InstallResult(status, 1, "", "", ["broken"], [])})
        journal.decide(0, 0, OperationDecision.ACCEPT_FAILURE, in_log=False)
    return journal


def closure(page: InstallationPage) -> RunClosure | None:
    """None while the run is current, then its closure as kept in the history."""
    executor = page._executor
    if executor.journal_path.exists():
        return InstallationJournal.load(executor.journal_path).lifecycle.closure
    return archived_journal(executor).lifecycle.closure


# ============================================================================
# Controls by run state
# ============================================================================


def test_without_run_the_page_offers_to_start_and_allows_going_back(
    qtbot: QtBot, state: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = open_page(qtbot, state, monkeypatch)

    assert page._run_action() == RunAction.START
    assert page._btn_run_action.text() == tr("page.installation.btn_start")
    assert not page._btn_run_action.icon().isNull()
    assert not page._btn_cancel.isEnabled() and not page._btn_stop.isEnabled()
    assert page.can_go_to_previous_page()


def test_pause_is_pending_until_the_worker_reaches_the_end_of_its_batch(
    qtbot: QtBot, state: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    start_run(state)
    page = open_page(qtbot, state, monkeypatch)
    page._session.is_installing = True
    page._session.worker = Mock()
    page._refresh_controls()
    assert page._run_action() == RunAction.PAUSE

    page._on_run_action()

    page._session.worker.pause.assert_called_once()
    assert page._btn_run_action.text() == tr("page.installation.btn_pause_pending")
    assert not page._btn_run_action.isEnabled()

    page._session.installation_paused.emit(1, "")

    assert page._btn_run_action.text() == tr("page.installation.btn_resume")
    assert page._btn_run_action.isEnabled()
    assert not page._input_text.isEnabled()

    page._on_run_action()

    page._session.worker.resume.assert_called_once()
    assert page._run_action() == RunAction.PAUSE
    page._session.worker = None


# ============================================================================
# Interrupted run
# ============================================================================


def test_crashed_run_is_resumed_from_the_installation_page_until_played(
    qtbot: QtBot, state: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    journal = start_run(state)
    # WeiDU was about to modify the game when the application crashed.
    journal.begin(0, [0])
    launched = []
    install_successfully(monkeypatch, launched)
    monkeypatch.setattr(
        DecisionDialog,
        "exec",
        lambda dialog: setattr(dialog, "decision", OperationDecision.RETRY),
    )

    page = open_page(qtbot, state, monkeypatch)

    assert page._executor.is_active
    assert page._btn_run_action.text() == tr("page.installation.btn_resume")
    assert page._btn_cancel.isEnabled()
    assert not page.can_go_to_previous_page()

    page._on_run_action()
    qtbot.waitUntil(lambda: not page._session.is_installing and page._session.worker is None)

    assert launched == ["a"]
    assert closure(page) is None
    assert page.get_next_button_config().enabled
    assert page.get_next_button_config().text == tr("page.installation.btn_finish")
    assert page._run_action() == RunAction.LAUNCH_GAME
    assert not page._btn_cancel.isEnabled()
    assert not page.can_go_to_previous_page()


def test_cancel_during_weidu_terminates_it_then_closes_the_run_as_cancelled(
    qtbot: QtBot, state: Mock, monkeypatch: pytest.MonkeyPatch, questions: list[str]
) -> None:
    weidu_running = Event()
    terminated = []
    page = open_page(qtbot, state, monkeypatch)

    def install(
        engine, tp2, components, language, extra_args, input_lines, runner_factory, callbacks
    ):
        callbacks.before_launch()
        weidu_running.set()
        while not terminated:
            page._session.worker.msleep(1)
        return {components[0].comp_id: result(ComponentStatus.UNKNOWN)}

    monkeypatch.setattr(WeiDUInstallerEngine, "install_components", install)
    monkeypatch.setattr(InstallationWorker, "force_stop", lambda worker: terminated.append(1))

    page._on_run_action()
    qtbot.waitUntil(weidu_running.is_set)
    assert page._run_action() == RunAction.PAUSE
    assert page._btn_stop.isEnabled() and page._btn_cancel.isEnabled()
    assert not page.can_go_to_previous_page()

    page._cancel_installation()
    qtbot.waitUntil(lambda: page._session.worker is None)

    assert questions == [tr("page.installation.cancel_message")]
    assert terminated == [1]
    assert closure(page) == RunClosure.CANCELLED
    state.reset_workflow.assert_called_once()
    assert page._run_action() == RunAction.START
    assert page.can_go_to_previous_page()


def test_stop_interrupts_weidu_at_once_after_a_single_question(
    qtbot: QtBot, state: Mock, monkeypatch: pytest.MonkeyPatch, questions: list[str]
) -> None:
    weidu_running = Event()
    terminated = []
    page = open_page(qtbot, state, monkeypatch)

    def install(
        engine, tp2, components, language, extra_args, input_lines, runner_factory, callbacks
    ):
        callbacks.before_launch()
        weidu_running.set()
        while not terminated:
            page._session.worker.msleep(1)
        return {components[0].comp_id: result(ComponentStatus.UNKNOWN)}

    monkeypatch.setattr(WeiDUInstallerEngine, "install_components", install)
    monkeypatch.setattr(InstallationWorker, "force_stop", lambda worker: terminated.append(1))
    information = Mock()
    monkeypatch.setattr(QMessageBox, "information", information)

    page._on_run_action()
    qtbot.waitUntil(weidu_running.is_set)
    page._stop_installation()
    qtbot.waitUntil(lambda: page._session.worker is None)

    assert questions == [tr("page.installation.stop_message")]
    assert terminated == [1]
    information.assert_not_called()
    assert tr("page.installation.stopped_message", index=1) in page._log.text()
    assert closure(page) is None
    assert page._run_action() == RunAction.RESUME


def test_running_installation_is_a_critical_task_until_its_worker_exits(
    qtbot: QtBot, state: Mock, monkeypatch: pytest.MonkeyPatch, questions: list[str]
) -> None:
    weidu_running = Event()
    terminated = []
    page = open_page(qtbot, state, monkeypatch)

    def install(
        engine, tp2, components, language, extra_args, input_lines, runner_factory, callbacks
    ):
        callbacks.before_launch()
        weidu_running.set()
        while not terminated:
            page._session.worker.msleep(1)
        return {components[0].comp_id: result(ComponentStatus.UNKNOWN)}

    monkeypatch.setattr(WeiDUInstallerEngine, "install_components", install)
    monkeypatch.setattr(InstallationWorker, "force_stop", lambda worker: terminated.append(1))
    monkeypatch.setattr(QMessageBox, "information", Mock())

    tasks = state.services.tasks
    assert not tasks.has_critical_task()
    page._on_run_action()
    qtbot.waitUntil(weidu_running.is_set)
    assert page._session.worker.parent() is tasks
    assert tasks.has_critical_task()

    page._stop_installation()
    qtbot.waitUntil(lambda: page._session.worker is None)
    qtbot.waitUntil(lambda: not tasks.has_critical_task())


# ============================================================================
# Finish
# ============================================================================


@pytest.mark.parametrize(
    ("status", "asked"),
    [
        (ComponentStatus.SUCCESS, []),
        (ComponentStatus.ERROR, [tr("page.installation.finish_incomplete_message", count=1)]),
    ],
    ids=["complete-without-question", "incomplete-after-confirmation"],
)
def test_finish_closes_the_played_run_and_goes_back_to_the_first_step(
    qtbot: QtBot,
    state: Mock,
    monkeypatch: pytest.MonkeyPatch,
    questions: list[str],
    status: ComponentStatus,
    asked: list[str],
) -> None:
    played_run(state, status)
    page = open_page(qtbot, state, monkeypatch)
    window = Mock()
    monkeypatch.setattr(page, "window", lambda: window)
    assert page.get_next_button_config().enabled
    assert not page.can_go_to_previous_page()

    assert not page.validate()

    assert questions == asked
    assert closure(page) == RunClosure.FINISHED
    state.reset_workflow.assert_called_once()
    window.close.assert_not_called()


def test_played_run_offers_to_launch_the_game_instead_of_resuming(
    qtbot: QtBot, state: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    played_run(state, ComponentStatus.SUCCESS)
    state.services.games.executable_of.return_value = Path("Baldur.exe")
    launched = []
    monkeypatch.setattr(
        "ui.pages.installation.InstallationRunController.launch_game",
        lambda _parent, executable: launched.append(executable),
    )
    page = open_page(qtbot, state, monkeypatch)

    assert page._btn_run_action.text() == tr("page.installation.btn_launch_game")
    assert page._btn_run_action.isEnabled()

    page._on_run_action()

    assert launched == [Path("Baldur.exe")]
    assert not page._session.is_installing


def test_launch_is_unavailable_when_the_game_executable_is_missing(
    qtbot: QtBot, state: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    played_run(state, ComponentStatus.SUCCESS)
    state.services.games.executable_of.return_value = None
    page = open_page(qtbot, state, monkeypatch)

    assert page._run_action() == RunAction.LAUNCH_GAME
    assert not page._btn_run_action.isEnabled()


def test_finish_waits_for_resume_after_the_queue_changed(
    qtbot: QtBot, state: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    played_run(state, ComponentStatus.ERROR)
    page = open_page(qtbot, state, monkeypatch)
    assert page.get_next_button_config().enabled

    page._perform(RowAction.REQUEUE, 0, 0)
    page._perform(RowAction.IGNORE, 0, 0)

    # Nothing is left to install, but the games were not checked since the change.
    assert page._executor.is_played
    assert not page.get_next_button_config().enabled
    assert page._run_action() == RunAction.RESUME

    page._on_run_action()
    qtbot.waitUntil(lambda: not page._session.is_installing and page._session.worker is None)
    assert page.get_next_button_config().enabled


def test_declined_finish_keeps_the_incomplete_run_open(
    qtbot: QtBot, state: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    played_run(state, ComponentStatus.ERROR)
    page = open_page(qtbot, state, monkeypatch)
    window = Mock()
    monkeypatch.setattr(page, "window", lambda: window)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args, **_kwargs: QMessageBox.StandardButton.No
    )

    page.validate()

    assert closure(page) is None
    state.reset_workflow.assert_not_called()
    window.close.assert_not_called()
    assert page.get_next_button_config().enabled


# ============================================================================
# History and export of the current run
# ============================================================================


def test_failed_archive_keeps_the_run_open_on_the_page(
    qtbot: QtBot,
    state: Mock,
    monkeypatch: pytest.MonkeyPatch,
    questions: list[str],
) -> None:
    played_run(state, ComponentStatus.SUCCESS)
    page = open_page(qtbot, state, monkeypatch)
    window = Mock()
    monkeypatch.setattr(page, "window", lambda: window)
    shown: list[str] = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: shown.append(box.windowTitle()))
    disk_full(monkeypatch)

    page.validate()

    assert shown == [tr("page.installation.close_failed_title")]
    window.close.assert_not_called()
    state.reset_workflow.assert_not_called()
    assert page.get_next_button_config().enabled
    assert page._btn_diagnostic.isEnabled()


def test_export_is_limited_to_the_current_run(
    qtbot: QtBot,
    state: Mock,
    monkeypatch: pytest.MonkeyPatch,
    questions: list[str],
) -> None:
    played_run(state, ComponentStatus.SUCCESS)
    page = open_page(qtbot, state, monkeypatch)
    monkeypatch.setattr(page, "window", Mock())
    assert page._btn_diagnostic.isEnabled()
    page.validate()
    choose = Mock(return_value=("", ""))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)

    page._refresh_controls()
    page._run.export_diagnostic()

    assert len(history(page._executor)) == 1
    assert not page._btn_diagnostic.isEnabled()
    choose.assert_not_called()
