"""Page following a quick installation: start, problems to settle, result."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox
import pytest
from pytestqt.qtbot import QtBot

from core.ArchiveStatus import ArchiveInfo, ArchiveStatus
from core.DownloadManager import DownloadProgress
from core.File import format_size
from core.InstallationConfig import InstallationConfig
from core.InstallationJournal import RunOutcome
from core.QuickInstallRunner import QuickPhase
from core.TranslationManager import tr
from core.weidu_types import ComponentStatus
from tests.conftest import ModCatalogue, archive_mod, services_for
from ui.pages.QuickInstallPage import STEP_COLORS, QuickInstallPage


@pytest.fixture
def options() -> InstallationConfig:
    return InstallationConfig()


@pytest.fixture
def state(options: InstallationConfig) -> Mock:
    state = Mock()
    state.config = options
    return state


@pytest.fixture
def page(
    qtbot: QtBot, state: Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> QuickInstallPage:
    services = services_for(state, tmp_path, mods=ModCatalogue([archive_mod()]), games=Mock())
    page = QuickInstallPage(state, services)
    qtbot.addWidget(page)
    page.retranslate_ui()
    # On screen, the page follows the shared sessions
    page._follow_sessions(True)
    # As the main window does once the run is closed
    page.workflow_reset_requested.connect(state.reset_workflow)
    monkeypatch.setattr(page._runner, "start", Mock())
    return page


@pytest.fixture
def confirmed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked = []

    def question(_parent, _title, text, *_args, **_kwargs):
        asked.append(text)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", question)
    return asked


def test_run_starts_only_when_the_user_asked_to_install(
    page: QuickInstallPage, options: InstallationConfig
) -> None:
    page.on_page_shown()
    page._runner.start.assert_not_called()
    assert tr("page.quick_install.resumable") in page._log.text()
    assert page._btn_run.isEnabled()

    options.quick_install.start_requested = True
    page.on_page_shown()

    page._runner.start.assert_called_once()
    assert options.quick_install.start_requested is False


def test_download_issues_offer_to_provide_an_archive_or_leave_the_mod_out(
    page: QuickInstallPage, confirmed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = page._runner.downloads
    downloads.archives = {"demo": ArchiveInfo("demo", "demo.zip", None, "")}
    downloads.statuses = {"demo": ArchiveStatus.ERROR}
    downloads.messages = {"demo": "connection lost"}
    ignore = Mock()
    monkeypatch.setattr(page._runner, "ignore", ignore)

    page._runner.issues_found.emit(QuickPhase.DOWNLOAD, ["demo"])

    assert page._issues_panel.isVisibleTo(page)
    assert page._btn_provide.isVisibleTo(page)
    assert "connection lost" in page._issues_list.item(0).text()
    assert page._step_states[QuickPhase.DOWNLOAD] == "waiting"

    page._btn_ignore.click()

    assert len(confirmed) == 1
    ignore.assert_called_once_with(["demo"])
    assert not page._issues_panel.isVisibleTo(page)


def test_extraction_issues_cannot_be_settled_by_another_archive(page: QuickInstallPage) -> None:
    page._runner.issues_found.emit(QuickPhase.EXTRACTION, ["demo"])

    assert page._issues_panel.isVisibleTo(page)
    assert not page._btn_provide.isVisibleTo(page)


def test_waiting_run_is_announced_once_however_often_the_page_is_shown(
    page: QuickInstallPage,
) -> None:
    page.on_page_shown()
    page.on_page_shown()

    assert page._log.text().count(tr("page.quick_install.resumable")) == 1


def test_finished_run_reports_what_the_game_lacks_and_offers_to_finish(
    page: QuickInstallPage, options: InstallationConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    page.services.games.executable_of.return_value = Path("Baldur.exe")
    run = SimpleNamespace(
        active=True,
        played=True,
        sequences=[
            SimpleNamespace(
                operations=[
                    SimpleNamespace(reference=ref, status=status, is_pause=False)
                    for ref, status in (
                        ("demo:0", ComponentStatus.SUCCESS),
                        ("demo:1", ComponentStatus.ERROR),
                    )
                ]
            )
        ],
    )
    monkeypatch.setattr(page._runner.installation.executor, "journal", run)
    options.quick_install.left_out_mods = ["other"]
    options.quick_install.set_aside_entries = ["gone:0"]

    page._runner.finished.emit()

    assert page._done_panel.isVisibleTo(page)
    assert tr("page.quick_install.report.incomplete") in page._done_label.text()
    assert tr("page.quick_install.report.failed", count=1) in page._done_label.text()
    items = [page._report_list.item(row).text() for row in range(page._report_list.count())]
    assert items == [
        tr("page.quick_install.report.item.failed", component="demo:1"),
        tr("page.quick_install.report.item.left_out", mod="other"),
        tr("page.quick_install.report.item.set_aside", entry="gone:0"),
    ]
    assert page._thanks_label.text() == tr("page.quick_install.thanks")
    assert page._btn_run.text() == tr("page.installation.btn_launch_game")
    assert page._btn_run.isEnabled()
    config = page.get_next_button_config()
    assert config.enabled and config.text == tr("page.installation.btn_finish")
    assert not page._btn_custom.isEnabled()


def test_complete_run_lists_nothing_missing(
    page: QuickInstallPage, monkeypatch: pytest.MonkeyPatch
) -> None:
    page.services.games.executable_of.return_value = None

    page._runner.finished.emit()

    assert tr("page.quick_install.report.complete") in page._done_label.text()
    assert not page._report_list.isVisibleTo(page)
    assert page._btn_run.text() == tr("page.installation.btn_launch_game")
    assert not page._btn_run.isEnabled()


def test_custom_mode_carries_on_from_the_page_of_the_current_phase(
    page: QuickInstallPage, options: InstallationConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    options.quick_install.enabled = True
    stop = Mock()
    monkeypatch.setattr(page._runner, "stop", stop)
    page._runner.phase = QuickPhase.DOWNLOAD
    page._runner.is_running = True
    requested, replaced = [], []
    page.navigation_requested.connect(requested.append)
    page.state_replaced.connect(lambda: replaced.append(True))

    page._btn_custom.click()

    stop.assert_called_once()
    assert options.quick_install.enabled is False
    assert replaced == [True]
    assert requested == ["download"]


def test_custom_mode_carries_on_from_the_installation_of_a_run_reopened_at_startup(
    page: QuickInstallPage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(type(page._runner), "is_resumable", property(lambda _: True))
    assert page._runner.phase is None
    requested = []
    page.navigation_requested.connect(requested.append)

    page._btn_custom.click()

    assert requested == ["installation"]


def test_phases_read_as_a_breadcrumb_without_numbers(page: QuickInstallPage) -> None:
    names = [label.text() for label in page._step_labels.values()]

    assert names == [tr(f"page.quick_install.step.{phase.value}") for phase in QuickPhase]
    assert not any(name[0].isdigit() for name in names)


def test_bar_tells_what_is_being_done_and_keeps_it_until_the_next_item(
    page: QuickInstallPage,
) -> None:
    page._runner.progress.emit(2, 10, "Extraction de 100% Mod.zip")
    page._runner.progress.emit(3, 10, "")

    assert page._progress_bar.text() == "Extraction de 100% Mod.zip — 3/10"


def test_each_running_download_has_its_row_until_it_ends(page: QuickInstallPage) -> None:
    downloads = page._runner.downloads.downloads
    archive = ArchiveInfo("demo", "demo.zip", "https://example.org/demo.zip", "")

    downloads.download_progress.emit("demo", DownloadProgress(archive, 512, 2048, 1024.0))

    assert page._transfers.isVisibleTo(page)
    name, bar, detail = page._transfers._rows["demo"]
    assert name.text() == "demo.zip"
    assert bar.value() == 25
    assert detail.text() == tr(
        "page.quick_install.transfer",
        received=format_size(512),
        total=format_size(2048),
        speed=format_size(1024),
    )

    downloads.download_finished.emit("demo")

    assert not page._transfers.isVisibleTo(page)


def test_installed_component_is_named_with_its_game_when_the_game_has_several(
    page: QuickInstallPage, state: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    eet = SimpleNamespace(
        has_multiple_sequences=True,
        sequences=[SimpleNamespace(game="sod"), SimpleNamespace(game="bg2ee")],
    )
    games = {"eet": eet, "bg2ee": SimpleNamespace(name="BG2:EE")}
    state.get_selected_game.return_value = "eet"
    page.services.games.get.side_effect = games.get
    page._runner.installation.current_sequence = 1
    run = SimpleNamespace(
        active=True,
        played=False,
        sequences=[
            SimpleNamespace(operations=[SimpleNamespace(is_pause=False, needs_work=True)] * 2)
        ],
        progress=lambda: (0, 2),
    )
    monkeypatch.setattr(page._runner.installation.executor, "journal", run)

    page._runner.installation.component_started.emit(0, "demo:0", "Demo", "Core")

    text = tr(
        "page.quick_install.progress.installation_sequence",
        mod="Demo",
        component="Core",
        game="BG2:EE",
    )
    assert page._progress_bar.text() == f"{text} — 0/2"


def played_journal(statuses: list[ComponentStatus]) -> SimpleNamespace:
    """Journal of a played run whose operations ended with these statuses."""
    complete = all(status == ComponentStatus.SUCCESS for status in statuses)
    operations = [
        SimpleNamespace(reference=f"demo:{index}", status=status, is_pause=False)
        for index, status in enumerate(statuses)
    ]
    return SimpleNamespace(
        active=True,
        played=True,
        sequences=[SimpleNamespace(operations=operations)],
        outcome=lambda: RunOutcome.COMPLETE if complete else RunOutcome.INCOMPLETE,
        left_out_count=lambda: None if complete else len(statuses),
    )


@pytest.mark.parametrize(
    ("statuses", "answer", "finished"),
    [
        ([ComponentStatus.SUCCESS], None, True),
        ([ComponentStatus.ERROR], QMessageBox.StandardButton.Yes, True),
        ([ComponentStatus.ERROR], QMessageBox.StandardButton.No, False),
    ],
    ids=["complete-without-question", "incomplete-confirmed", "incomplete-declined"],
)
def test_finish_asks_only_when_the_run_leaves_components_out(
    page: QuickInstallPage,
    monkeypatch: pytest.MonkeyPatch,
    statuses: list[ComponentStatus],
    answer: QMessageBox.StandardButton | None,
    finished: bool,
) -> None:
    installation = page._runner.installation
    monkeypatch.setattr(installation.executor, "journal", played_journal(statuses))
    finish = Mock()
    monkeypatch.setattr(installation.executor, "finish", finish)
    asked = []

    def question(_parent, _title, text, *_args, **_kwargs):
        asked.append(text)
        return answer

    monkeypatch.setattr(QMessageBox, "question", question)
    page.services.games.executable_of.return_value = None
    page._runner.finished.emit()

    page.validate()

    expected = (
        [] if answer is None else [tr("page.installation.finish_incomplete_message", count=1)]
    )
    assert asked == expected
    assert finish.called is finished
    assert page.state_manager.reset_workflow.called is finished


def test_finish_closes_the_run_only_under_its_lock(
    page: QuickInstallPage, monkeypatch: pytest.MonkeyPatch
) -> None:
    executor = page._runner.installation.executor
    monkeypatch.setattr(executor, "journal", played_journal([ComponentStatus.SUCCESS]))
    finish = Mock()
    monkeypatch.setattr(executor, "finish", finish)
    # Another instance of the application holds the run
    monkeypatch.setattr(executor, "acquire", Mock(return_value=False))
    monkeypatch.setattr(executor, "release", Mock())
    shown: list[str] = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: shown.append(box.text()))
    page.services.games.executable_of.return_value = None
    page._runner.finished.emit()

    page.validate()

    finish.assert_not_called()
    assert not page.state_manager.reset_workflow.called
    assert shown == [
        tr("page.installation.recovery", detail=tr("page.installation.active_run"))
    ]
    assert page.get_next_button_config().enabled


@pytest.mark.parametrize("following", [True, False])
def test_closing_stops_weidu_and_only_the_page_on_screen_offers_to_force_it(
    page: QuickInstallPage, monkeypatch: pytest.MonkeyPatch, qtbot: QtBot, following: bool
) -> None:
    monkeypatch.setattr(
        "ui.pages.installation.InstallationRunController.PROCESS_STOP_GRACE_MS", 0
    )
    worker = Mock()
    worker.isRunning.return_value = True
    worker.has_live_process.return_value = True
    page._runner.installation.worker = worker
    page._follow_sessions(following)
    asked: list[str] = []

    def question(_parent, _title, text, *_args, **_kwargs):
        asked.append(text)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", question)

    page.request_shutdown()
    qtbot.wait(20)

    worker.stop.assert_called_once()
    assert asked == ([tr("page.installation.force_stop")] if following else [])
    assert worker.force_stop.called is following


def test_finished_run_launches_the_game_from_the_main_button(
    page: QuickInstallPage, monkeypatch: pytest.MonkeyPatch
) -> None:
    page.services.games.executable_of.return_value = Path("Baldur.exe")
    launched = []
    monkeypatch.setattr(
        "ui.pages.installation.InstallationRunController.launch_game",
        lambda _parent, executable: launched.append(executable),
    )
    page._runner.finished.emit()

    page._btn_run.click()

    assert launched == [Path("Baldur.exe")]
    page._runner.start.assert_not_called()


def test_export_of_the_logs_is_a_footer_button_like_on_the_custom_page(
    page: QuickInstallPage,
) -> None:
    buttons = page.get_additional_buttons()

    assert buttons[-1] is page._btn_export_logs
    assert page._btn_export_logs.text() == tr("page.installation.btn_diagnostic")
    assert not page._btn_export_logs.icon().isNull()


def test_log_is_always_shown_and_written_as_weidu_runs(page: QuickInstallPage) -> None:
    page.show()

    page._runner.installation.output_received.emit("Installing [Core]\n", "stdout")

    assert page._log.isVisible()
    assert "Installing [Core]" in page._log.text()


def test_weidu_commands_are_written_in_the_log(page: QuickInstallPage) -> None:
    command = "setup-eefixpack.exe --language 1 --force-install-list 0"

    page._runner.installation.command_created.emit(command)

    assert command in page._log.text()


def test_new_run_starts_with_every_step_pending(page: QuickInstallPage) -> None:
    page._runner.phase_started.emit(QuickPhase.DOWNLOAD)
    page._runner.phase = QuickPhase.DOWNLOAD
    page._runner.stopped.emit()
    assert page._step_states[QuickPhase.DOWNLOAD] == "stopped"

    page._btn_run.click()

    assert set(page._step_states.values()) == {"pending"}
    label = page._step_labels[QuickPhase.DOWNLOAD]
    assert label.styleSheet() == f"color: {STEP_COLORS['pending']};"


def test_every_button_of_the_page_shows_it_can_be_clicked(page: QuickInstallPage) -> None:
    buttons = [
        page._btn_retry,
        page._btn_provide,
        page._btn_ignore,
        *page.get_additional_buttons(),
    ]

    assert all(
        button.cursor().shape() == Qt.CursorShape.PointingHandCursor for button in buttons
    )
