"""Installation and download pages: behaviour kept while their duplicates are merged (L10)."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtWidgets import QMessageBox, QPushButton
import pytest
from pytestqt.qtbot import QtBot

from constants import INSTALL_OUTPUT_RULE_WIDTH
from core.DownloadManager import ArchiveStatus
from core.InstallationWorker import UserDecision
from core.Mod import Mod
from core.StateManager import StateManager
from core.TranslationManager import tr
from tests.conftest import ModCatalogue
from tests.test_l4_installation import state_for
from tests.test_l5_archives import (  # noqa: F401 (fixtures)
    archive_mod,
    downloads,
    make_download_page,
    state_manager,
)
from tests.test_l12_run_lifecycle import open_page, start_run
from ui.pages.DownloadPage import DownloadPage
from ui.pages.installation.InstallationTable import RowAction
from ui.pages.InstallationPage import DecisionDialog, InstallationPage

HASH_RULE = "#" * INSTALL_OUTPUT_RULE_WIDTH
EQUAL_RULE = "=" * INSTALL_OUTPUT_RULE_WIDTH


# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def state(tmp_path: Path, catalogue: ModCatalogue, rules) -> Mock:
    (tmp_path / "weidu.exe").touch()
    state = state_for(tmp_path, catalogue, rules, {0: ["a:0"]}, ["a:0"])
    game = state.get_game_manager.return_value.get.return_value
    game.sequences = [SimpleNamespace(game="game", name="Game")]
    return state


@pytest.fixture
def page(qtbot: QtBot, state: Mock, monkeypatch: pytest.MonkeyPatch) -> InstallationPage:
    return open_page(qtbot, state, monkeypatch)


@pytest.fixture
def dialogs(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Close each decision dialog without a choice; what it offered is recorded."""
    shown = []

    def exec_(dialog: DecisionDialog) -> None:
        buttons = [button.text() for button in dialog.findChildren(QPushButton)]
        shown.append({"title": dialog.windowTitle(), "buttons": buttons})

    monkeypatch.setattr(DecisionDialog, "exec", exec_)
    return shown


@pytest.fixture
def problems(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Message boxes are not shown; their texts are recorded."""
    texts = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: texts.append(box.text()))
    return texts


def output(page: InstallationPage) -> str:
    return page._output_text.toPlainText()


# ============================================================================
# Worker questions
# ============================================================================


def test_error_question_offers_a_diagnostic_and_stops_by_default(
    page: InstallationPage, dialogs: list[dict]
) -> None:
    page._worker = Mock()

    page._on_error_occurred("a:0", ["broken"])

    assert dialogs[0]["title"] == tr("page.installation.error_title")
    assert tr("page.installation.btn_retry") in dialogs[0]["buttons"]
    assert tr("page.installation.btn_diagnostic") in dialogs[0]["buttons"]
    page._worker.set_user_decision.assert_called_once_with(UserDecision.STOP)
    page._worker = None


def test_warning_question_continues_by_default_without_diagnostic(
    page: InstallationPage, dialogs: list[dict]
) -> None:
    page._worker = Mock()

    page._on_warning_occurred("a:0", ["odd"])

    assert dialogs[0]["title"] == tr("page.installation.warning_title")
    assert tr("page.installation.btn_retry") not in dialogs[0]["buttons"]
    assert tr("page.installation.btn_diagnostic") not in dialogs[0]["buttons"]
    page._worker.set_user_decision.assert_called_once_with(UserDecision.SKIP)
    page._worker = None


def test_no_question_is_asked_while_the_page_closes(
    page: InstallationPage, dialogs: list[dict]
) -> None:
    page._worker = Mock()
    page._closing = True

    page._on_error_occurred("a:0", ["broken"])
    page._on_warning_occurred("a:0", ["odd"])

    assert dialogs == []
    page._worker.set_user_decision.assert_not_called()
    page._worker = None


# ============================================================================
# Pause preferences
# ============================================================================


def test_pause_preferences_reach_the_running_worker_and_are_saved(
    page: InstallationPage, state: Mock
) -> None:
    page._worker = Mock()
    page._worker.isRunning.return_value = True

    page._cb_pause_on_warning.setChecked(False)
    page._worker.update_pause_settings.assert_called_with(True, False)
    page._cb_pause_on_error.setChecked(False)
    page._worker.update_pause_settings.assert_called_with(False, False)

    page.save_state()
    state.set_page_option.assert_any_call("installation", "pause_on_error", False)
    state.set_page_option.assert_any_call("installation", "pause_on_warning", False)
    page._worker = None


# ============================================================================
# Log banners
# ============================================================================


def test_sequence_and_batch_banners_frame_their_text(
    page: InstallationPage, state: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    start_run(state)
    page._executor.load()
    monkeypatch.setattr(page, "start_task", Mock())

    page._start_next_sequence(0)
    page._on_batch_started(1, 2, "a")
    monkeypatch.setattr(page, "_start_next_sequence", Mock())
    page._on_sequence_complete()

    started = tr("page.installation.sequence.started", current=1, total=1)
    folder = tr(
        "page.installation.sequence.folder", folder=str(page._journal.plan.folders["game"])
    )
    batch = tr("page.installation.batch_started", current=1, total=2, mod="a")
    complete = tr("page.installation.sequence.complete", sequence=1)
    assert f"\n{HASH_RULE}\n# {started}\n# {folder}\n{HASH_RULE}\n" in output(page)
    assert f"\n{EQUAL_RULE}\n{batch}\n{EQUAL_RULE}\n" in output(page)
    assert f"\n{HASH_RULE}\n# {complete}\n{HASH_RULE}\n" in output(page)
    page._worker = None


# ============================================================================
# Plan displayed: frozen once the run started, current order before
# ============================================================================


def test_summary_and_table_follow_the_current_order_before_the_run(
    page: InstallationPage, state: Mock
) -> None:
    state.get_install_order.return_value = {0: ["a:0", "b:0"]}

    page.on_page_shown()

    assert tr("page.installation.summary.new_title") in output(page)
    assert tr("page.installation.summary.total_components", count=2) in output(page)
    assert page._table.rowCount() == 1 + 2  # sequence header and its components


def test_summary_and_table_show_the_frozen_plan_once_the_run_started(
    page: InstallationPage, state: Mock
) -> None:
    start_run(state)
    state.get_install_order.return_value = {0: ["a:0", "b:0"]}
    page.load_state()

    page.on_page_shown()

    assert tr("page.installation.summary.resume_title") in output(page)
    assert tr("page.installation.summary.total_components", count=1) in output(page)
    assert page._table.rowCount() == 1 + 1


def test_summary_without_order_says_there_is_nothing_to_install(
    page: InstallationPage, state: Mock
) -> None:
    state.get_install_order.return_value = {}

    page.on_page_shown()

    assert tr("page.installation.summary.no_data") in output(page)
    assert page._table.rowCount() == 0


# ============================================================================
# Run lock
# ============================================================================


def test_run_held_by_another_instance_cannot_be_started_edited_or_closed(
    page: InstallationPage,
    state: Mock,
    problems: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start_run(state)
    page.load_state()
    monkeypatch.setattr(page._executor, "acquire", lambda: False)
    refusal = tr("page.installation.recovery", detail=tr("page.installation.active_run"))

    page._start_installation()
    page._edit_queue(RowAction.IGNORE, 0, 0)
    closed = page._close_run(page._executor.cancel)

    assert problems == [refusal] * 3
    assert not page._is_installing and not closed
    assert page._executor.can_ignore(0, 0)


def test_unwritable_lock_is_reported_and_left_released(
    page: InstallationPage,
    state: Mock,
    problems: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start_run(state)
    page.load_state()

    def refuse() -> bool:
        raise OSError("disk full")

    monkeypatch.setattr(page._executor, "acquire", refuse)
    release = Mock()
    monkeypatch.setattr(page._executor, "release", release)

    page._edit_queue(RowAction.IGNORE, 0, 0)
    closed = page._close_run(page._executor.cancel)

    assert problems == [tr("page.installation.recovery", detail="disk full")] * 2
    assert not closed and release.call_count == 2


# ============================================================================
# Download page: archives accepted by the ignore options
# ============================================================================


@pytest.fixture
def download_page(
    qtbot: QtBot,
    state_manager: StateManager,  # noqa: F811
    downloads: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> DownloadPage:
    mods = [archive_mod(), Mod({"id": "other", "name": "Other", "links": {}})]
    return make_download_page(
        qtbot, state_manager, downloads, monkeypatch, mods, ["demo:0", "other:0"]
    )


@pytest.mark.parametrize(
    ("status", "ignore_warnings", "ignore_errors", "accepted"),
    [
        (ArchiveStatus.VALID, False, False, True),
        (ArchiveStatus.NO_REFERENCE, False, False, True),
        (ArchiveStatus.MISMATCH_ACCEPTED, False, False, True),
        (ArchiveStatus.INVALID_HASH, False, False, False),
        (ArchiveStatus.INVALID_HASH, True, False, True),
        (ArchiveStatus.INVALID_SIZE, True, False, True),
        (ArchiveStatus.MISSING, True, False, False),
        (ArchiveStatus.MISSING, False, True, True),
        (ArchiveStatus.ERROR, False, True, True),
        # Ignoring warnings takes precedence over ignoring errors.
        (ArchiveStatus.MISSING, True, True, False),
        (ArchiveStatus.UNKNOWN, False, True, False),
    ],
)
def test_ignore_options_decide_which_archives_allow_next(
    download_page: DownloadPage,
    status: ArchiveStatus,
    ignore_warnings: bool,
    ignore_errors: bool,
    accepted: bool,
) -> None:
    download_page.on_page_shown()
    download_page._archive_status = dict.fromkeys(download_page._archives, ArchiveStatus.VALID)
    download_page._archive_status["demo"] = status
    download_page._chk_ignore_warnings.setChecked(ignore_warnings)
    download_page._chk_ignore_errors.setChecked(ignore_errors)

    assert download_page.can_go_to_next_page() is accepted


def test_archive_of_a_mod_without_download_is_expected_from_the_user(
    download_page: DownloadPage,
) -> None:
    download_page.on_page_shown()

    demo, other = download_page._archives["demo"], download_page._archives["other"]

    assert (demo.filename, demo.url) == ("demo.zip", "https://example.invalid/demo.zip")
    assert demo.expected_hash and demo.file_size == archive_mod().files[0].size
    assert (other.filename, other.url, other.expected_hash) == (None, None, "")
