"""Installation table: per-component durations, displayed statuses and uninstallation."""

from functools import partial
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtGui import QFont, QFontMetrics
import pytest
from pytestqt.qtbot import QtBot

from core import InstallationUninstaller as uninstaller_module
from core import InstallationWorker as worker_module
from core.BatchTimer import BatchTimer
from core.InstallationJournal import (
    InstallationJournal,
    Operation,
    OperationDecision,
    RunPlan,
    RunSequence,
)
from core.InstallationRows import InstallationRows, RowKind, RowStatus
from core.InstallationUninstaller import InstallationUninstaller, UninstallWorker
from core.InstallationWorker import InstallationWorker
from core.TranslationManager import tr
from core.weidu_types import AttemptEvidence, ComponentInfo, ComponentStatus, InstallResult
from core.WeiDUInstallerEngine import WeiDUInstallerEngine
from tests.conftest import ModCatalogue
from ui.pages.installation.InstallationTable import (
    COL_DURATION,
    COL_ORDER,
    COL_STATUS,
    InstallationTable,
    format_duration,
)

# ============================================================================
# Fixtures
# ============================================================================


def fake_clock(*instants: float):
    values = iter(instants)
    return lambda: next(values)


def success(in_log: bool = True) -> InstallResult:
    return InstallResult(
        ComponentStatus.SUCCESS,
        0,
        "",
        "",
        [],
        [],
        evidence=AttemptEvidence(0, ComponentStatus.SUCCESS, in_log),
    )


@pytest.fixture
def run(tmp_path: Path) -> InstallationJournal:
    """Run of four demo components and a pause, the first three installed in that order."""
    references = ["demo:0", "demo:1", "pause:1::Check", "demo:2", "demo:3"]
    plan = RunPlan(
        "eet", {"sod": str(tmp_path)}, {0: references}, references, "fr_FR", ["fr_FR"], True
    )
    operations = [
        Operation(ref, "demo", 0, n, [], [], [], "std") for n, ref in enumerate(references)
    ]
    for position in (0, 1, 3):
        operations[position].status = ComponentStatus.SUCCESS
        operations[position].evidence = AttemptEvidence(0, ComponentStatus.SUCCESS, True)
    operations[2].status = ComponentStatus.SKIPPED
    journal = InstallationJournal(
        tmp_path / "run.json",
        plan,
        [RunSequence(str(tmp_path), RunSequence.identify(tmp_path), operations)],
    )
    journal.save()
    (tmp_path / "WeiDU.log").write_text(
        "~DEMO/DEMO.TP2~ #0 #0 // Zero\n"
        "~DEMO/DEMO.TP2~ #0 #1 // One\n"
        "~OTHER/OTHER.TP2~ #0 #5 // Not in the run\n"
        "~DEMO/DEMO.TP2~ #0 #2 // Two\n",
        encoding="utf-8",
    )
    return journal


# ============================================================================
# Durations
# ============================================================================


def test_batch_time_is_split_at_each_detected_component_start() -> None:
    timer = BatchTimer(3, clock=fake_clock(10.0, 25.0, 40.0, 100.0))
    for index in range(3):
        timer.start(index)
    timer.stop()
    assert timer.durations() == [15.0, 15.0, 60.0]


def test_undetected_start_leaves_both_neighbouring_durations_unknown() -> None:
    timer = BatchTimer(3, clock=fake_clock(10.0, 40.0, 100.0))
    timer.start(0)
    timer.start(2)
    timer.stop()
    assert timer.durations() == [None, None, 60.0]


def test_worker_records_the_share_of_each_component_of_a_batch(
    catalogue: ModCatalogue,
    run: InstallationJournal,
    no_rules: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for op in run.sequences[0].operations:
        op.status, op.evidence = ComponentStatus.PENDING, None
    mod = catalogue.get_mod_by_id("a")
    batch = [
        ComponentInfo(f"demo:{n}", mod, mod.get_component("0"), "demo", n) for n in range(2)
    ]
    engine = WeiDUInstallerEngine(run.path.parent)
    engine.weidu_log.write_text("", encoding="utf-8")

    def install(**kwargs) -> dict[str, InstallResult]:
        callbacks = kwargs["callbacks"]
        callbacks.before_launch()
        callbacks.component_reached(0)
        callbacks.component_reached(1)
        return {"demo:0": success(), "demo:1": success()}

    monkeypatch.setattr(engine, "install_components", install)
    monkeypatch.setattr(
        worker_module, "BatchTimer", partial(BatchTimer, clock=fake_clock(0.0, 12.0, 20.0))
    )
    worker = InstallationWorker(engine, [batch], run, no_rules)
    started = []
    worker.component_started.connect(lambda position, *_: started.append(position))
    worker.run()

    saved = InstallationJournal.load(run.path).sequences[0].operations
    assert [(op.duration, op.attempts) for op in saved[:2]] == [(12.0, 1), (8.0, 1)]
    assert started == [0, 1]


def test_retry_shows_the_duration_of_the_last_attempt_only(run: InstallationJournal) -> None:
    op = run.sequences[0].operations[0]
    op.duration, op.attempts = 30.0, 1
    run.begin(0, [0])
    assert (op.duration, op.attempts) == (None, 2)


def test_journal_without_durations_is_still_readable(run: InstallationJournal) -> None:
    document = run.to_document()
    for op in document["sequences"][0]["operations"]:
        del op["duration"], op["attempts"]
    run.path.write_text(json.dumps(document), encoding="utf-8")
    loaded = InstallationJournal.load(run.path).sequences[0].operations[0]
    assert (loaded.duration, loaded.attempts) == (None, 0)


def test_duration_format() -> None:
    assert [format_duration(v) for v in (None, 5.9, 75, 3725)] == [
        "—",
        "0:05",
        "1:15",
        "1:02:05",
    ]


# ============================================================================
# Rows
# ============================================================================


def rows_for(journal: InstallationJournal | None, running: bool = False) -> list:
    game = SimpleNamespace(
        sequence_count=1, get_sequence=lambda _: SimpleNamespace(name="SoD", game="sod")
    )
    orders = journal.plan.orders if journal else {0: ["demo:0", "pause:1::Check"]}
    return InstallationRows(ModCatalogue([])).build(
        game, orders, {"sod": "C:/SoD"}, journal, running
    )


def test_rows_before_the_run_show_the_planned_order_as_queued() -> None:
    rows = rows_for(None)
    assert [(row.kind, row.status) for row in rows] == [
        (RowKind.SEQUENCE, None),
        (RowKind.COMPONENT, RowStatus.QUEUED),
        (RowKind.PAUSE, RowStatus.QUEUED),
    ]
    assert (rows[0].title, rows[0].detail, rows[2].title) == ("SoD", "C:/SoD", "Check")


def test_running_operation_is_interrupted_once_no_weidu_runs(run: InstallationJournal) -> None:
    run.sequences[0].operations[4].status = ComponentStatus.RUNNING
    assert rows_for(run, running=True)[5].status == RowStatus.INSTALLING
    assert rows_for(run, running=False)[5].status == RowStatus.INTERRUPTED
    assert rows_for(run)[3].status == RowStatus.PAUSE_PASSED


def test_table_shows_reached_components_of_the_batch_as_installing(
    qtbot: QtBot, run: InstallationJournal
) -> None:
    for position in (3, 4):
        run.sequences[0].operations[position].status = ComponentStatus.RUNNING
    table = InstallationTable(lambda *_: False)
    qtbot.addWidget(table)
    table.retranslate()
    table.set_rows(rows_for(run, running=True))
    queued = table.item(5, COL_STATUS).text()

    table.component_started((0, 3))
    assert table.item(4, COL_STATUS).text() != queued
    assert table.item(5, COL_STATUS).text() == queued

    table.component_started((0, 4))
    assert table.item(5, COL_STATUS).text() == table.item(4, COL_STATUS).text()
    table.batch_finished()
    assert table.item(4, COL_DURATION).text() == "—"


def test_first_component_of_a_batch_is_installing_before_the_journal_records_it(
    qtbot: QtBot, run: InstallationJournal
) -> None:
    table = InstallationTable(lambda *_: False)
    qtbot.addWidget(table)
    table.retranslate()
    table.set_rows(rows_for(run, running=True))
    queued = table.item(5, COL_STATUS).text()

    # Announced before journal.begin(): the row still comes from a pending operation.
    table.component_started((0, 4))

    assert table.item(5, COL_STATUS).text() == tr("page.installation.row_status.installing")
    assert table.item(5, COL_STATUS).text() != queued


def test_live_durations_keep_the_columns_fitted_to_their_widest_text(
    qtbot: QtBot, run: InstallationJournal
) -> None:
    table = InstallationTable(lambda *_: False)
    qtbot.addWidget(table)
    table.retranslate()
    table.set_rows(rows_for(run, running=True))
    fitted = (COL_ORDER, COL_STATUS, COL_DURATION)
    widths = [table.columnWidth(column) for column in fitted]

    table.component_started((0, 4))
    table._refresh_live_durations()

    assert [table.columnWidth(column) for column in fitted] == widths
    bold = QFont(table.font())
    bold.setBold(True)
    metrics = QFontMetrics(bold)
    statuses = [tr(f"page.installation.row_status.{status.value}") for status in RowStatus]
    assert widths[1] > max(metrics.horizontalAdvance(status) for status in statuses)
    assert widths[2] > metrics.horizontalAdvance(format_duration(10 * 3600))


def test_a_finished_component_only_fills_its_own_row_again(
    qtbot: QtBot, run: InstallationJournal, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = InstallationTable(lambda *_: False)
    qtbot.addWidget(table)
    table.retranslate()
    table.set_rows(rows_for(run, running=True))
    filled = []
    fill_row = table._fill_row
    monkeypatch.setattr(
        table, "_fill_row", lambda index: (filled.append(index), fill_row(index))
    )

    run.sequences[0].operations[4].status = ComponentStatus.SUCCESS
    table.set_rows(rows_for(run, running=True))

    assert filled == [5]
    assert table.item(5, COL_STATUS).text() == tr("page.installation.row_status.installed")


# ============================================================================
# Uninstallation
# ============================================================================


def test_uninstall_plan_removes_the_log_from_its_end_down_to_the_component(
    run: InstallationJournal, no_rules: Mock
) -> None:
    plan = InstallationUninstaller().plan(run, 0, 1)
    assert [(step.tp2_path, step.numbers) for step in plan.steps] == [
        ("DEMO/DEMO.TP2", ("2",)),
        ("OTHER/OTHER.TP2", ("5",)),
        ("DEMO/DEMO.TP2", ("1",)),
    ]
    assert plan.reinstalled == ["demo:1", "demo:2"]
    assert plan.outside_run == ["~OTHER/OTHER.TP2~ #0 #5 // Not in the run"]
    assert plan.target == (0, 1)


def test_consecutive_entries_of_a_tp2_share_one_weidu_process(
    run: InstallationJournal, no_rules: Mock
) -> None:
    (run.path.parent / "WeiDU.log").write_text(
        "~DEMO/DEMO.TP2~ #0 #0\n~DEMO/DEMO.TP2~ #0 #1\n~DEMO/DEMO.TP2~ #0 #2\n",
        encoding="utf-8",
    )
    plan = InstallationUninstaller().plan(run, 0, 0)
    assert [step.numbers for step in plan.steps] == [("2", "1", "0")]


def test_only_installed_components_of_the_last_started_sequence_are_uninstallable(
    run: InstallationJournal,
) -> None:
    first = RunSequence(run.sequences[0].folder, run.sequences[0].base, [])
    first.operations = [Operation("demo:0", "demo", 0, 0, [], [], [], "std")]
    first.operations[0].status = ComponentStatus.SUCCESS
    run.sequences.insert(0, first)
    assert not InstallationUninstaller.can_uninstall(run, 0, 0)
    assert InstallationUninstaller.can_uninstall(run, 1, 0)
    assert not InstallationUninstaller.can_uninstall(run, 1, 2)
    assert not InstallationUninstaller.can_uninstall(run, 1, 4)


class FakeRunner:
    """WeiDU process removing the last log entries named by the command."""

    commands: list[list[str]] = []

    def __init__(self, cmd: list[str], cwd: Path, **_callbacks: object):
        self.cmd, self.cwd, self.process = cmd, cwd, None

    def run(self) -> None:
        FakeRunner.commands.append(self.cmd)
        log = self.cwd / "WeiDU.log"
        lines = log.read_text(encoding="utf-8").splitlines()
        count = len(self.cmd) - self.cmd.index("--force-uninstall-list") - 1
        log.write_text("\n".join(lines[:-count]) + "\n", encoding="utf-8")


def test_uninstall_puts_the_component_and_later_ones_back_in_the_queue(
    run: InstallationJournal, no_rules: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    FakeRunner.commands = []
    monkeypatch.setattr(uninstaller_module, "ProcessRunner", FakeRunner)
    engine = WeiDUInstallerEngine(run.path.parent)
    engine.weidu_exe = Path("weidu.exe")
    plan = InstallationUninstaller().plan(run, 0, 1)
    failures = []
    worker = UninstallWorker(engine, plan, run)
    worker.failed.connect(failures.append)

    worker.run()

    assert failures == []
    assert len(FakeRunner.commands) == 3
    statuses = [op.status for op in InstallationJournal.load(run.path).sequences[0].operations]
    assert statuses == [
        ComponentStatus.SUCCESS,
        ComponentStatus.PENDING,
        ComponentStatus.SKIPPED,
        ComponentStatus.PENDING,
        ComponentStatus.PENDING,
    ]
    assert (run.path.parent / "WeiDU.log").read_text(encoding="utf-8").strip() == (
        "~DEMO/DEMO.TP2~ #0 #0 // Zero"
    )


def test_uninstall_command_shown_quotes_paths_with_spaces(
    run: InstallationJournal, no_rules: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    FakeRunner.commands = []
    monkeypatch.setattr(uninstaller_module, "ProcessRunner", FakeRunner)
    engine = WeiDUInstallerEngine(run.path.parent)
    engine.weidu_exe = Path("Baldur's Gate II") / "weidu.exe"
    plan = InstallationUninstaller().plan(run, 0, 1)
    shown: list[str] = []
    worker = UninstallWorker(engine, plan, run)
    worker.command_created.connect(shown.append)

    worker.run()

    assert shown[0].startswith(f'"{engine.weidu_exe}" ')
    assert FakeRunner.commands[0][0] == str(engine.weidu_exe)


class StoppableRunner(FakeRunner):
    """Fake WeiDU process that removes nothing once stopped before it starts."""

    stopped = False

    def stop(self) -> None:
        self.stopped = True

    def run(self) -> None:
        if not self.stopped:
            super().run()


def test_uninstall_stop_requested_before_the_process_starts_removes_nothing(
    run: InstallationJournal, no_rules: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    FakeRunner.commands = []
    monkeypatch.setattr(uninstaller_module, "ProcessRunner", StoppableRunner)
    engine = WeiDUInstallerEngine(run.path.parent)
    engine.weidu_exe = Path("weidu.exe")
    log = (run.path.parent / "WeiDU.log").read_text(encoding="utf-8")
    plan = InstallationUninstaller().plan(run, 0, 1)
    failures = []
    worker = UninstallWorker(engine, plan, run)
    worker.failed.connect(failures.append)
    worker.step_started.connect(lambda *_: worker.stop())

    worker.run()

    assert failures == [] and FakeRunner.commands == []
    assert (run.path.parent / "WeiDU.log").read_text(encoding="utf-8") == log
    assert run.sequences[0].operations[1].status == ComponentStatus.SUCCESS


def test_uninstall_stops_when_the_log_changed_since_it_was_planned(
    run: InstallationJournal, no_rules: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    FakeRunner.commands = []
    monkeypatch.setattr(uninstaller_module, "ProcessRunner", FakeRunner)
    engine = WeiDUInstallerEngine(run.path.parent)
    engine.weidu_exe = Path("weidu.exe")
    plan = InstallationUninstaller().plan(run, 0, 1)
    with (run.path.parent / "WeiDU.log").open("a", encoding="utf-8") as log:
        log.write("~LATE/LATE.TP2~ #0 #0\n")
    failures = []
    worker = UninstallWorker(engine, plan, run)
    worker.failed.connect(failures.append)

    worker.run()

    assert len(failures) == 1 and FakeRunner.commands == []
    assert run.sequences[0].operations[1].status == ComponentStatus.SUCCESS


def test_uninstall_reports_an_unexpected_error_instead_of_dying_silently(
    run: InstallationJournal, no_rules: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = WeiDUInstallerEngine(run.path.parent)
    engine.weidu_exe = Path("weidu.exe")
    plan = InstallationUninstaller().plan(run, 0, 1)
    worker = UninstallWorker(engine, plan, run)

    def broken_step(_step: object) -> None:
        raise KeyError("unexpected")

    monkeypatch.setattr(worker, "_run_step", broken_step)
    failures = []
    worker.failed.connect(failures.append)

    worker.run()

    assert len(failures) == 1


# ============================================================================
# Ignore and requeue
# ============================================================================


def test_ignored_component_can_be_put_back_in_the_queue(
    run: InstallationJournal, no_rules: Mock
) -> None:
    assert run.can_ignore(0, 4) and not run.can_ignore(0, 3) and not run.can_ignore(0, 2)

    run.ignore(0, 4)
    saved = InstallationJournal.load(run.path)
    assert saved.sequences[0].operations[4].status == ComponentStatus.SKIPPED
    assert saved.can_requeue(0, 4)

    assert saved.requeue(no_rules, 0, 4) == []
    assert InstallationJournal.load(run.path).sequences[0].operations[4].needs_work


def test_requeue_is_refused_when_a_later_component_is_installed(
    run: InstallationJournal,
) -> None:
    run.sequences[0].operations[1].status = ComponentStatus.ERROR
    run.sequences[0].operations[1].decision = OperationDecision.ACCEPT_FAILURE
    run.sequences[0].operations[4].status = ComponentStatus.ERROR
    run.sequences[0].operations[4].decision = OperationDecision.ACCEPT_FAILURE

    # demo:2 is installed after demo:1: WeiDU would install demo:1 out of order.
    assert not run.can_requeue(0, 1)
    assert run.can_requeue(0, 4)


def test_weidu_skipped_component_is_not_offered_back_to_the_queue(
    run: InstallationJournal,
) -> None:
    run.sequences[0].operations[4].status = ComponentStatus.SKIPPED
    assert not run.can_requeue(0, 4)


def test_requeue_releases_the_components_it_blocked(run: InstallationJournal) -> None:
    run.sequences[0].operations[3].status = ComponentStatus.PENDING
    run.ignore(0, 3)
    run.sequences[0].operations[4].status = ComponentStatus.BLOCKED
    rules = Mock()
    # demo:3 stays blocked while demo:2 is unavailable.
    rules.blocked_positions.side_effect = lambda _orders, unavailable, *_: (
        {(0, 4)} if (0, 3) in unavailable else set()
    )

    assert run.requeue(rules, 0, 3) == ["demo:3"]
    statuses = [op.status for op in run.sequences[0].operations[3:]]
    assert statuses == [ComponentStatus.PENDING, ComponentStatus.PENDING]
