"""Page following a quick installation: start, problems to settle, result."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox
import pytest
from pytestqt.qtbot import QtBot

from core.ArchiveRegistry import ArchiveRegistry
from core.DownloadManager import ArchiveInfo, ArchiveStatus, DownloadProgress
from core.File import format_size
from core.QuickInstallRunner import QuickPhase
from core.TranslationManager import tr
from core.weidu_types import ComponentStatus
from tests.conftest import ModCatalogue, archive_mod
from ui.pages.QuickInstallPage import STEP_COLORS, QuickInstallPage


@pytest.fixture
def options() -> dict[tuple[str, str], object]:
    return {}


@pytest.fixture
def state(tmp_path: Path, options: dict) -> Mock:
    state = Mock()
    state.get_mod_manager.return_value = ModCatalogue([archive_mod()])
    state.get_archive_registry.return_value = ArchiveRegistry.load(tmp_path / "archives.json")
    state.get_page_option.side_effect = lambda page, option, default: options.get(
        (page, option), default
    )
    state.set_page_option.side_effect = lambda page, option, value: options.__setitem__(
        (page, option), value
    )
    return state


@pytest.fixture
def page(qtbot: QtBot, state: Mock, monkeypatch: pytest.MonkeyPatch) -> QuickInstallPage:
    page = QuickInstallPage(state)
    qtbot.addWidget(page)
    page.retranslate_ui()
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
    page: QuickInstallPage, options: dict
) -> None:
    page.on_page_shown()
    page._runner.start.assert_not_called()
    assert page._activity_label.text() == tr("page.quick_install.resumable")
    assert page._btn_run.isEnabled()

    options[("quick_install", "start_requested")] = True
    page.on_page_shown()

    page._runner.start.assert_called_once()
    assert options[("quick_install", "start_requested")] is False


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


def test_finished_run_reports_what_the_game_lacks_and_offers_to_finish(
    page: QuickInstallPage, options: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(page._runner, "game_executable", lambda: Path("Baldur.exe"))
    run = SimpleNamespace(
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
        ]
    )
    monkeypatch.setattr(type(page._runner.installation), "journal", property(lambda _: run))
    options[("quick_install", "left_out_mods")] = ["other"]
    options[("quick_install", "set_aside_entries")] = ["gone:0"]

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
    assert page._btn_launch.isEnabled()
    config = page.get_next_button_config()
    assert config.enabled and config.text == tr("page.installation.btn_finish")
    assert not page._btn_custom.isEnabled()


def test_complete_run_lists_nothing_missing(
    page: QuickInstallPage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(page._runner, "game_executable", lambda: None)

    page._runner.finished.emit()

    assert tr("page.quick_install.report.complete") in page._done_label.text()
    assert not page._report_list.isVisibleTo(page)
    assert not page._btn_launch.isEnabled()


def test_custom_mode_carries_on_from_the_page_of_the_current_phase(
    page: QuickInstallPage, options: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    stop = Mock()
    monkeypatch.setattr(page._runner, "stop", stop)
    page._runner.phase = QuickPhase.DOWNLOAD
    page._runner.is_running = True
    requested, replaced = [], []
    page.navigation_requested.connect(requested.append)
    page.state_replaced.connect(lambda: replaced.append(True))

    page._btn_custom.click()

    stop.assert_called_once()
    assert options[("installation_type", "quick_mode")] is False
    assert replaced == [True]
    assert requested == ["download"]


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
    state.get_game_manager.return_value.get.side_effect = games.get
    page._runner.installation.current_sequence = 1
    run = SimpleNamespace(
        sequences=[
            SimpleNamespace(operations=[SimpleNamespace(is_pause=False, needs_work=True)] * 2)
        ]
    )
    monkeypatch.setattr(type(page._runner.installation), "journal", property(lambda _: run))

    page._runner.installation.component_started.emit(0, "demo:0", "Demo", "Core")

    text = tr(
        "page.quick_install.progress.installation_sequence",
        mod="Demo",
        component="Core",
        game="BG2:EE",
    )
    assert page._progress_bar.text() == f"{text} — 0/2"


def test_result_buttons_join_the_log_row_once_the_run_is_over(
    page: QuickInstallPage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(page._runner, "game_executable", lambda: None)
    assert not page._btn_launch.isVisibleTo(page)
    assert not page._btn_export_logs.isVisibleTo(page)

    page._runner.finished.emit()

    assert page._btn_launch.isVisibleTo(page)
    assert page._btn_export_logs.isVisibleTo(page)
    assert page._btn_export_logs.text() == tr("page.installation.btn_diagnostic")


def test_weidu_commands_are_written_in_the_log(page: QuickInstallPage) -> None:
    command = "setup-eefixpack.exe --language 1 --force-install-list 0"

    page._runner.installation.command_created.emit(command)

    assert command in page._log.toPlainText()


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
        page._btn_launch,
        page._btn_export_logs,
        page._log_toggle,
        *page.get_additional_buttons(),
    ]

    assert all(
        button.cursor().shape() == Qt.CursorShape.PointingHandCursor for button in buttons
    )
