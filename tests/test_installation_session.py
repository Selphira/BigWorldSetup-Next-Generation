"""Installation run driven sequence after sequence by the session, without any page."""

from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from pytestqt.qtbot import QtBot

from core.InstallationExecutor import InstallationExecutor
from core.InstallationSession import InstallationSession
from core.InstallationWorker import InstallationWorker
from core.weidu_types import ComponentStatus
from core.WeiDUInstallerEngine import WeiDUInstallerEngine
from tests.conftest import ModCatalogue, result, state_for


@pytest.fixture
def session(tmp_path: Path, catalogue: ModCatalogue, rules) -> InstallationSession:
    """Session over a run of two sequences, one component each."""
    (tmp_path / "weidu.exe").touch()
    state = state_for(tmp_path, catalogue, rules, {0: ["a:0"], 1: ["b:0"]}, ["a:0", "b:0"])
    session = state.services.installation
    session.executor.load()
    return session


def other_executor(session: InstallationSession) -> InstallationExecutor:
    """Executor of another application instance, on the same journal."""
    executor = session.executor
    return InstallationExecutor(executor._state, Mock(), executor.journal_path)


@pytest.fixture
def launched(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every WeiDU launch succeeds and is recorded in the log of its game."""
    names = []

    def install(
        engine, tp2, components, language, extra_args, input_lines, runner_factory, callbacks
    ):
        callbacks.before_launch()
        names.append(tp2)
        with engine.weidu_log.open("a", encoding="utf-8") as log:
            log.write(f"~{tp2}.tp2~ #0 #0\n")
        return {components[0].comp_id: result(ComponentStatus.SUCCESS)}

    monkeypatch.setattr(WeiDUInstallerEngine, "install_components", install)
    return names


def record(signal, events: list, name: str) -> None:
    signal.connect(lambda *args: events.append((name, *args)))


def test_every_sequence_runs_then_the_games_are_checked(
    qtbot: QtBot, session: InstallationSession, launched: list[str]
) -> None:
    events = []
    record(session.sequence_started, events, "started")
    record(session.sequence_completed, events, "completed")
    session.run_played.connect(lambda _report: events.append(("played",)))

    assert session.open() is not None
    session.run()
    qtbot.waitUntil(lambda: not session.is_installing)

    assert launched == ["a", "b"]
    assert [event[:2] for event in events] == [
        ("started", 0),
        ("completed", 0),
        ("started", 1),
        ("completed", 1),
        ("played",),
    ]
    assert session.executor.is_played
    assert session.worker is None
    # The run lock was released with the end of the run
    assert session.acquire_run_lock()
    session.executor.release()


def test_pause_requested_during_a_sequence_applies_to_the_next_one(
    qtbot: QtBot, session: InstallationSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    weidu_running = Event()
    release = Event()

    def install(
        engine, tp2, components, language, extra_args, input_lines, runner_factory, callbacks
    ):
        callbacks.before_launch()
        weidu_running.set()
        release.wait(5)
        return {components[0].comp_id: result(ComponentStatus.SUCCESS)}

    monkeypatch.setattr(WeiDUInstallerEngine, "install_components", install)
    paused = []
    session.installation_paused.connect(lambda *args: paused.append(session.is_paused))

    session.open()
    session.run()
    qtbot.waitUntil(weidu_running.is_set)
    session.pause()
    assert session.pause_pending and not session.is_paused
    release.set()

    qtbot.waitUntil(lambda: session.is_paused)
    assert session.current_sequence == 1
    assert paused == [True]
    assert not session.pause_pending

    session.stop()
    qtbot.waitUntil(lambda: not session.is_installing)


def test_stopped_run_stays_resumable(
    qtbot: QtBot, session: InstallationSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    weidu_running = Event()
    terminated = []

    def install(
        engine, tp2, components, language, extra_args, input_lines, runner_factory, callbacks
    ):
        callbacks.before_launch()
        weidu_running.set()
        while not terminated:
            session.worker.msleep(1)
        return {components[0].comp_id: result(ComponentStatus.UNKNOWN)}

    monkeypatch.setattr(WeiDUInstallerEngine, "install_components", install)
    monkeypatch.setattr(InstallationWorker, "force_stop", lambda worker: terminated.append(1))
    stopped = []
    session.run_stopped.connect(stopped.append)

    session.open()
    session.run()
    qtbot.waitUntil(weidu_running.is_set)
    session.stop()
    qtbot.waitUntil(lambda: not session.is_installing)

    assert stopped == [1]
    assert session.executor.is_active and not session.executor.is_played


def test_stop_before_weidu_starts_leaves_the_component_pending(
    qtbot: QtBot, session: InstallationSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    def install(
        engine, tp2, components, language, extra_args, input_lines, runner_factory, callbacks
    ):
        callbacks.before_launch()
        session.worker.stop()  # arrives between the checkpoint and the launch
        runner = runner_factory(["weidu"], engine.game_dir, input_lines)
        callbacks.runner_created(runner)
        outcome = runner.run()
        callbacks.runner_finished()
        assert outcome.exit_code is None
        return {components[0].comp_id: result(ComponentStatus.UNKNOWN)}

    monkeypatch.setattr(WeiDUInstallerEngine, "install_components", install)

    session.open()
    session.run()
    qtbot.waitUntil(lambda: not session.is_installing)

    operation = session.executor.journal.sequences[0].operations[0]
    assert operation.status is ComponentStatus.PENDING
    assert not session.executor.journal.undetermined_positions()


def test_cancel_waits_for_the_worker_before_the_run_is_closed(
    qtbot: QtBot, session: InstallationSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    weidu_running = Event()
    terminated = []

    def install(
        engine, tp2, components, language, extra_args, input_lines, runner_factory, callbacks
    ):
        callbacks.before_launch()
        weidu_running.set()
        while not terminated:
            session.worker.msleep(1)
        return {components[0].comp_id: result(ComponentStatus.UNKNOWN)}

    monkeypatch.setattr(WeiDUInstallerEngine, "install_components", install)
    monkeypatch.setattr(InstallationWorker, "force_stop", lambda worker: terminated.append(1))
    ready = []
    session.cancellation_ready.connect(lambda: ready.append(session.is_installing))

    session.open()
    session.run()
    qtbot.waitUntil(weidu_running.is_set)

    assert not session.cancel()
    qtbot.waitUntil(lambda: bool(ready))

    assert ready == [False]
    assert session.worker is None and not session.is_cancelling


def test_cancel_without_worker_can_close_the_run_at_once(session: InstallationSession) -> None:
    assert session.cancel()
    assert not session.is_cancelling


def test_run_already_locked_is_reported_and_not_started(
    session: InstallationSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    problems = []
    session.problem.connect(problems.append)
    monkeypatch.setattr(session.executor, "acquire", lambda: False)

    assert session.open() is None
    assert len(problems) == 1
    assert not session.executor.is_active


def test_run_lock_excludes_another_instance_until_released(
    session: InstallationSession,
) -> None:
    other = other_executor(session)

    assert session.executor.acquire() and session.executor.acquire()
    assert not other.acquire()

    session.executor.release()
    assert other.acquire()
    other.release()


def test_unexpected_start_failure_leaves_the_run_unlocked(
    session: InstallationSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_start(_batch_install: bool) -> None:
        raise KeyError("damaged plan")

    monkeypatch.setattr(session.executor, "start", broken_start)

    with pytest.raises(KeyError):
        session.open()

    other = other_executor(session)
    assert other.acquire()
    other.release()
