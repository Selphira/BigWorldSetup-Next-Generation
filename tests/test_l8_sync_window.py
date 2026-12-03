"""L8: the synchronization window lists the mods, synchronizes the checked ones and follows them."""

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Qt, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QDialog, QMessageBox, QWidget
import pytest
from pytestqt.qtbot import QtBot

from core.TranslationManager import get_translator, tr
from tests.conftest import IdleQuotaWorker, IdleRead
from ui.ItemRoles import ROLE_SYNC_PROGRESS
from util.mod_sync.constants import MOD_SYNC_ARCHIVES_DIR, MOD_SYNC_LANGUAGE_SETTING
from util.mod_sync.gui import pin_dialog as pin_dialog_module
from util.mod_sync.gui import sync_dialog as sync_dialog_module
from util.mod_sync.gui.pin_dialog import PinDialog
from util.mod_sync.gui.result_texts import step_text, version_text
from util.mod_sync.gui.sync_dialog import ModSyncDialog
from util.mod_sync.gui.sync_settings import ToolSettings
from util.mod_sync.gui.sync_table import (
    COL_CHECK,
    COL_MESSAGE,
    COL_NAME,
    COL_SOURCE,
    COL_STATUS,
    COL_VERSION,
    MOD_SYNC_SHORT_COLUMN_MIN_WIDTH,
    RowFilter,
    TableFilter,
)
from util.mod_sync.models.sync_progress import ListStep, ModEntry, SyncStep
from util.mod_sync.models.sync_result import (
    ModSyncResult,
    ReviewFinding,
    ReviewKind,
    SourceKind,
    SyncConfig,
    SyncReason,
    SyncStats,
    SyncStatus,
)
from util.mod_sync.processors.github_processor import GitHubQuota

# ========================================
# FAKE BACKGROUND WORK
# ========================================


class IdleWorker(QObject):
    """Worker of a run whose events the test sends itself."""

    list_stepped = Signal(object, int, int)
    selection_made = Signal(object)
    mod_begun = Signal(str)
    step_changed = Signal(str, object)
    step_percent = Signal(str, int)
    mod_done = Signal(object)
    rules_written = Signal(int, int)
    completed = Signal(object)
    error = Signal(str)
    finished = Signal()

    def __init__(self, config: SyncConfig) -> None:
        super().__init__()
        self.config = config
        self.running = False
        self.stop_requested = False

    def start(self) -> None:
        self.running = True

    def isRunning(self) -> bool:
        return self.running

    def stop(self) -> None:
        self.stop_requested = True

    def end(self, stats: SyncStats) -> None:
        self.running = False
        self.completed.emit(stats)


# ========================================
# FIXTURES AND HELPERS
# ========================================


@pytest.fixture
def settings(tmp_path: Path) -> QSettings:
    return QSettings(str(tmp_path / "mod_sync.ini"), QSettings.Format.IniFormat)


@pytest.fixture
def opened_window(
    qtbot: QtBot, settings: QSettings, monkeypatch: pytest.MonkeyPatch, idle_sync_reads: None
) -> ModSyncDialog:
    """Window whose runs and reads are driven by the test, before the mods are listed."""
    monkeypatch.setattr(sync_dialog_module, "open_sync_settings", lambda: settings)
    monkeypatch.setattr(sync_dialog_module, "SyncWorker", IdleWorker)
    dialog = ModSyncDialog()
    qtbot.addWidget(dialog, before_close_func=end_run_left_going)
    dialog.show()
    return dialog


def end_run_left_going(dialog: ModSyncDialog) -> None:
    """Let the window close without asking to stop a run the test left going."""
    if dialog.worker is not None:
        dialog.worker.running = False


@pytest.fixture
def language(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Current language of the tool, restored after a test changing it."""
    translator = get_translator()
    # The translator of the tests has no application to install Qt translations in
    monkeypatch.setattr(translator, "_set_ui_language", lambda _code: None)
    current_language = translator.current_language
    yield current_language
    translator.set_language(current_language)


BRAGE_PAGE = "https://example.invalid/brage"


def brage(language: str, definition_path: Path | None = None) -> ModEntry:
    return ModEntry(
        "c#brage",
        "Brage",
        {language: "Brage le Fier"},
        version="1.0",
        homepage=BRAGE_PAGE,
        games=frozenset({"bg2ee", "eet"}),
        definition_path=definition_path,
    )


ASCENSION = ModEntry("ascension", "Ascension", games=frozenset({"bg2ee"}))
TWEAKS = ModEntry("tweaks", "Tweaks", games=frozenset({"bgee"}))


@pytest.fixture
def window(opened_window: ModSyncDialog, language: str) -> ModSyncDialog:
    """Window listing Brage, Ascension and Tweaks."""
    opened_window.list_worker.listed.emit([brage(language), ASCENSION, TWEAKS])
    return opened_window


def start_run(window: ModSyncDialog, *tp2_names: str) -> IdleWorker:
    """Check the mods and synchronize them."""
    window.sync_table.set_checked(window.sync_table.checked_mods(), checked=False)
    window.sync_table.set_checked(tp2_names, checked=True)
    window.sync_checked_button.click()
    return window.worker


def cell(window: ModSyncDialog, tp2_name: str, column: int) -> str:
    return window.sync_table.table.item_of(tp2_name, column).text()


def shown_mods(window: ModSyncDialog) -> list[str]:
    return window.sync_table.shown_mods()


# ========================================
# LISTING AND CHECKING
# ========================================


def test_mods_are_listed_at_opening_before_any_run(
    opened_window: ModSyncDialog, language: str
) -> None:
    assert not opened_window.sync_shown_button.isEnabled()
    assert opened_window.sync_table.panel.progress.format() == tr("mod_sync.progress.loading")

    opened_window.list_worker.listed.emit([brage(language), ASCENSION])

    assert cell(opened_window, "c#brage", COL_NAME) == "Brage le Fier"
    assert cell(opened_window, "c#brage", COL_VERSION) == "1.0"
    assert cell(opened_window, "c#brage", COL_STATUS) == ""
    assert opened_window.sync_shown_button.text() == tr("mod_sync.run.shown", count=2)
    assert opened_window.sync_shown_button.isEnabled()
    assert not opened_window.sync_checked_button.isEnabled()


def test_listing_failure_is_reported(
    opened_window: ModSyncDialog, monkeypatch: pytest.MonkeyPatch
) -> None:
    errors: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "critical", lambda parent, title, text, *args: errors.append(text)
    )

    opened_window.list_worker.error.emit("LCC unreachable")

    assert errors == [tr("mod_sync.error.list_failed", error="LCC unreachable")]
    assert opened_window.sync_table.panel.progress.format() == tr(
        "mod_sync.progress.list_failed"
    )
    assert not opened_window.sync_shown_button.isEnabled()


def click_row(
    window: ModSyncDialog,
    qtbot: QtBot,
    tp2_name: str,
    button: Qt.MouseButton = Qt.MouseButton.LeftButton,
    modifier: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> None:
    table = window.sync_table.table
    rect = table.visualRect(table.model().index(table.row_of(tp2_name), COL_NAME))
    qtbot.mouseClick(table.viewport(), button, modifier, rect.center())


def selected_mods(window: ModSyncDialog) -> list[str]:
    table = window.sync_table.table
    return [table.key_at(index.row()) for index in table.selectionModel().selectedRows()]


def test_click_on_a_row_toggles_its_check_shown_as_a_selection(
    window: ModSyncDialog, qtbot: QtBot
) -> None:
    click_row(window, qtbot, "tweaks")

    assert window.sync_table.checked_mods() == ["tweaks"]
    assert selected_mods(window) == ["tweaks"]
    assert window.sync_checked_button.text() == tr("mod_sync.run.checked", count=1)
    assert window.sync_checked_button.isEnabled()

    click_row(window, qtbot, "tweaks")

    assert window.sync_table.checked_mods() == []
    assert selected_mods(window) == []


def test_shift_click_gives_the_rows_between_the_state_of_the_clicked_one(
    window: ModSyncDialog, qtbot: QtBot
) -> None:
    click_row(window, qtbot, "c#brage")

    click_row(window, qtbot, "tweaks", modifier=Qt.KeyboardModifier.ShiftModifier)

    assert window.sync_table.checked_mods() == ["c#brage", "ascension", "tweaks"]


def test_space_toggles_the_current_row(window: ModSyncDialog, qtbot: QtBot) -> None:
    click_row(window, qtbot, "ascension")

    qtbot.keyClick(window.sync_table.table, Qt.Key.Key_Space)

    assert window.sync_table.checked_mods() == []


def test_right_click_leaves_the_checks_alone(window: ModSyncDialog, qtbot: QtBot) -> None:
    click_row(window, qtbot, "ascension", button=Qt.MouseButton.RightButton)

    assert window.sync_table.checked_mods() == []


def test_header_of_the_check_column_checks_then_unchecks_the_shown_mods(
    window: ModSyncDialog,
) -> None:
    window.sync_table.search_edit.setText("asc")
    header = window.sync_table.table.horizontalHeader()

    header.sectionClicked.emit(COL_CHECK)
    assert window.sync_table.checked_mods() == ["ascension"]

    header.sectionClicked.emit(COL_CHECK)
    assert window.sync_table.checked_mods() == []


def test_select_all_shortcut_checks_the_shown_mods(window: ModSyncDialog, qtbot: QtBot) -> None:
    window.sync_table.games_filter.set_selected_keys(["bg2ee"])

    qtbot.keyClick(window.sync_table.table, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)

    assert window.sync_table.checked_mods() == ["c#brage", "ascension"]


def test_checked_only_shows_the_checked_mods_as_they_change(window: ModSyncDialog) -> None:
    window.sync_table.set_checked(["c#brage", "tweaks"], checked=True)

    window.sync_table.checked_only_button.setChecked(True)
    assert shown_mods(window) == ["c#brage", "tweaks"]

    window.sync_table.set_checked(["tweaks"], checked=False)
    assert shown_mods(window) == ["c#brage"]
    assert window.sync_shown_button.text() == tr("mod_sync.run.shown", count=1)


def test_checked_mods_are_synchronized(window: ModSyncDialog) -> None:
    worker = start_run(window, "ascension", "tweaks")

    assert worker.config.mod_filter.tp2_names == {"ascension", "tweaks"}


def test_shown_mods_are_synchronized_with_the_games_filter(window: ModSyncDialog) -> None:
    window.sync_table.games_filter.set_selected_keys(["bgee"])
    assert shown_mods(window) == ["tweaks"]

    window.sync_shown_button.click()

    assert window.worker.config.mod_filter.tp2_names == {"tweaks"}


def test_run_uses_the_settings_of_the_tool(window: ModSyncDialog, tmp_path: Path) -> None:
    window.tool_settings = ToolSettings(archives_dir=str(tmp_path), create_new=False)

    worker = start_run(window, "tweaks")

    assert worker.config.archives_dir == tmp_path
    assert not worker.config.create_new


def test_empty_archives_directory_stands_for_the_default_one() -> None:
    assert ToolSettings(archives_dir="  ").build_config().archives_dir == MOD_SYNC_ARCHIVES_DIR


def test_chosen_suggestion_checks_the_mod_shows_it_and_empties_the_search(
    window: ModSyncDialog, qtbot: QtBot, language: str
) -> None:
    table = window.sync_table
    table.games_filter.set_selected_keys(["bgee"])
    table.search_edit.setText("brage")

    table._completer.activated.emit("Brage le Fier (c#brage)")

    qtbot.waitUntil(lambda: table.search_edit.text() == "")
    assert table.checked_mods() == ["c#brage"]
    # The games filter would have hidden Brage: every mod is shown again
    assert shown_mods(window) == ["c#brage", "ascension", "tweaks"]
    qtbot.waitUntil(lambda: not table.checks._flash_timer.isActive(), timeout=3000)
    assert selected_mods(window) == ["c#brage"]


def test_enter_in_the_search_chooses_the_only_mod_shown(
    window: ModSyncDialog, qtbot: QtBot
) -> None:
    window.sync_table.search_edit.setText("twe")

    window.sync_table.search_edit.returnPressed.emit()

    assert window.sync_table.checked_mods() == ["tweaks"]
    qtbot.waitUntil(lambda: window.sync_table.search_edit.text() == "")


def test_columns_cannot_be_narrowed_until_they_disappear(window: ModSyncDialog) -> None:
    header = window.sync_table.table.horizontalHeader()

    header.resizeSection(COL_VERSION, 5)

    assert header.sectionSize(COL_VERSION) == MOD_SYNC_SHORT_COLUMN_MIN_WIDTH


# ========================================
# RUN
# ========================================


def test_starting_a_run_locks_the_settings_until_it_ends(window: ModSyncDialog) -> None:
    worker = start_run(window, "tweaks")

    assert not window.settings_button.isEnabled()
    assert not window.language_selector.isEnabled()
    assert not window.sync_checked_button.isEnabled()
    assert not window.sync_shown_button.isEnabled()

    worker.end(SyncStats())

    assert window.settings_button.isEnabled()
    assert window.language_selector.isEnabled()
    assert window.sync_checked_button.isEnabled()


def test_run_follows_its_mods_and_leaves_the_others_untouched(
    window: ModSyncDialog, language: str
) -> None:
    worker = start_run(window, "c#brage")
    worker.selection_made.emit([brage(language)])

    assert cell(window, "c#brage", COL_STATUS) == tr("mod_sync.status.pending")
    assert cell(window, "ascension", COL_STATUS) == ""

    worker.mod_begun.emit("c#brage")
    worker.step_changed.emit("c#brage", SyncStep.DOWNLOAD)
    worker.step_percent.emit("c#brage", 42)

    assert cell(window, "c#brage", COL_STATUS) == tr("mod_sync.status.running")
    assert cell(window, "c#brage", COL_MESSAGE) == step_text(SyncStep.DOWNLOAD, 42)

    worker.mod_done.emit(
        ModSyncResult(
            "c#brage",
            SyncStatus.UPDATED,
            previous_version="1.0",
            version="2.0",
            source=SourceKind.RELEASE,
        )
    )

    assert cell(window, "c#brage", COL_STATUS) == tr("mod_sync.status.updated")
    assert cell(window, "c#brage", COL_VERSION) == tr(
        "mod_sync.version.changed", previous="1.0", version="2.0"
    )
    assert cell(window, "c#brage", COL_SOURCE) == tr("mod_sync.source.release")
    assert window.sync_table.panel.progress.value() == 1
    assert tr("mod_sync.summary.updated", count=1) in window.sync_table._counters_label.text()


def test_next_run_keeps_the_results_of_the_mods_it_does_not_process(
    window: ModSyncDialog, language: str
) -> None:
    first = start_run(window, "c#brage")
    first.selection_made.emit([brage(language)])
    first.mod_done.emit(ModSyncResult("c#brage", SyncStatus.UNCHANGED))
    first.end(SyncStats())

    second = start_run(window, "ascension")
    second.selection_made.emit([ASCENSION])

    assert cell(window, "c#brage", COL_STATUS) == tr("mod_sync.status.unchanged")
    assert cell(window, "ascension", COL_STATUS) == tr("mod_sync.status.pending")


def mod_percent(window: ModSyncDialog, tp2_name: str) -> int | None:
    return window.sync_table.table.item_of(tp2_name, COL_MESSAGE).data(ROLE_SYNC_PROGRESS)


def test_mod_in_progress_shows_a_bar_that_never_goes_back_then_its_message(
    window: ModSyncDialog, language: str
) -> None:
    worker = start_run(window, "c#brage")
    worker.selection_made.emit([brage(language)])
    assert mod_percent(window, "c#brage") is None

    worker.mod_begun.emit("c#brage")
    worker.step_changed.emit("c#brage", SyncStep.DOWNLOAD)
    worker.step_percent.emit("c#brage", 50)
    worker.step_changed.emit("c#brage", SyncStep.HASH)
    hashing_percent = mod_percent(window, "c#brage")
    # The second archive of the mod downloads again: the bar keeps its fill
    worker.step_changed.emit("c#brage", SyncStep.DOWNLOAD)

    assert hashing_percent == SyncStep.HASH.mod_percent()
    assert mod_percent(window, "c#brage") == hashing_percent
    window.sync_table.table.viewport().grab()  # The bar paints without error

    worker.mod_done.emit(ModSyncResult("c#brage", SyncStatus.UNCHANGED))

    assert mod_percent(window, "c#brage") is None
    assert cell(window, "c#brage", COL_MESSAGE) == ""


def failed_brage() -> ModSyncResult:
    """Brage whose new archive could not be downloaded."""
    return ModSyncResult(
        "c#brage",
        SyncStatus.ERROR,
        reason=SyncReason.ARCHIVE_NOT_OBTAINED,
        reason_arguments={"archive": "brage.zip"},
        detail="HTTP 404",
        previous_version="1.0",
        version="2.0",
        source=SourceKind.RELEASE,
    )


def test_failed_mod_shows_its_translated_reason_in_its_row(
    window: ModSyncDialog, language: str
) -> None:
    worker = start_run(window, "c#brage")
    worker.selection_made.emit([brage(language)])

    worker.mod_done.emit(failed_brage())

    reason = tr("mod_sync.reason.archive_not_obtained", archive="brage.zip")
    assert cell(window, "c#brage", COL_MESSAGE) == f"{reason}{tr('mod_sync.separator')}HTTP 404"
    # The new version was not applied: the stored one is still shown
    assert cell(window, "c#brage", COL_VERSION) == "1.0"


def test_result_of_the_rules_pass_replaces_the_first_one_without_counting_the_mod_twice(
    window: ModSyncDialog, language: str
) -> None:
    worker = start_run(window, "c#brage")
    worker.selection_made.emit([brage(language)])

    worker.mod_done.emit(ModSyncResult("c#brage", SyncStatus.UNCHANGED))
    worker.mod_done.emit(ModSyncResult("c#brage", SyncStatus.UPDATED))

    counters = window.sync_table._counters_label.text()
    assert window.sync_table.panel.progress.value() == 1
    assert tr("mod_sync.summary.updated", count=1) in counters
    assert tr("mod_sync.summary.unchanged", count=1) not in counters


def test_ended_run_is_summed_up_with_a_link_to_its_errors(
    window: ModSyncDialog, language: str
) -> None:
    worker = start_run(window, "c#brage", "ascension")
    worker.selection_made.emit([brage(language), ASCENSION])
    results = [failed_brage(), ModSyncResult("ascension", SyncStatus.UPDATED)]
    for result in results:
        worker.mod_done.emit(result)

    worker.end(SyncStats(results=results))

    banner = window.sync_table.banner
    summary = " · ".join(
        [tr("mod_sync.summary.updated", count=1), tr("mod_sync.summary.error", count=1)]
    )
    assert banner.isVisible()
    assert banner._text_label.text() == tr("mod_sync.banner.done", summary=summary)

    banner.errors_button.click()

    assert shown_mods(window) == ["c#brage"]


def test_run_reminds_that_rules_are_written_at_its_end(window: ModSyncDialog) -> None:
    start_run(window, "tweaks").end(SyncStats())

    start_run(window, "tweaks")

    banner = window.sync_table.banner
    assert banner.isVisible()
    assert banner._text_label.text() == tr("mod_sync.banner.rules_notice")
    assert not banner.errors_button.isVisible()


def test_rules_pass_is_shown_in_the_progress_bar(window: ModSyncDialog) -> None:
    worker = start_run(window, "tweaks")
    worker.selection_made.emit([TWEAKS])
    worker.mod_done.emit(ModSyncResult("tweaks", SyncStatus.UPDATED))

    worker.rules_written.emit(0, 1)

    progress = window.sync_table.panel.progress
    assert progress.format() == tr("mod_sync.progress.rules", done=0, total=1)

    worker.end(SyncStats())

    assert progress.format() == tr("mod_sync.progress.done")


def test_stopped_run_is_shown_in_the_progress_bar(window: ModSyncDialog, language: str) -> None:
    worker = start_run(window, "c#brage")
    worker.selection_made.emit([brage(language)])
    worker.mod_done.emit(ModSyncResult("c#brage", SyncStatus.CANCELLED))

    worker.end(SyncStats(stopped=True))

    assert window.sync_table.panel.progress.format() == tr("mod_sync.stop.stopped")
    assert window.sync_table.banner._text_label.text() == tr(
        "mod_sync.banner.stopped", summary=tr("mod_sync.banner.nothing_processed")
    )


def test_run_failure_is_reported_and_unlocks_the_window(
    window: ModSyncDialog, monkeypatch: pytest.MonkeyPatch
) -> None:
    errors: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "critical", lambda parent, title, text, *args: errors.append(text)
    )
    worker = start_run(window, "tweaks")
    worker.running = False

    worker.error.emit("LCC unreachable")

    assert errors == [tr("mod_sync.error.failed", error="LCC unreachable")]
    assert window.sync_checked_button.isEnabled()
    assert window.sync_table.panel.progress.format() == tr("mod_sync.progress.failed")


# ========================================
# CONTEXT MENU
# ========================================


def menu_actions(window: ModSyncDialog, tp2_name: str) -> dict[str, QAction]:
    menu = window.sync_table._build_context_menu(tp2_name)
    return {action.text(): action for action in menu.actions()}


def test_menu_opens_the_page_and_definition_of_the_mod_and_copies_its_message(
    opened_window: ModSyncDialog,
    tmp_path: Path,
    language: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    definition_path = tmp_path / "c#brage.json"
    definition_path.write_text("{}", encoding="utf-8")
    opened_window.list_worker.listed.emit([brage(language, definition_path)])
    worker = start_run(opened_window, "c#brage")
    worker.selection_made.emit([brage(language, definition_path)])
    worker.mod_done.emit(failed_brage())
    actions = menu_actions(opened_window, "c#brage")

    actions[tr("mod_sync.menu.open_page")].trigger()
    actions[tr("mod_sync.menu.open_definition")].trigger()
    actions[tr("mod_sync.menu.copy_message")].trigger()

    assert opened == [
        QUrl(BRAGE_PAGE).toString(),
        QUrl.fromLocalFile(str(definition_path)).toString(),
    ]
    reason = tr("mod_sync.reason.archive_not_obtained", archive="brage.zip")
    assert QGuiApplication.clipboard().text() == f"{reason}{tr('mod_sync.separator')}HTTP 404"


def test_menu_disables_what_a_mod_without_page_definition_or_message_cannot_use(
    window: ModSyncDialog,
) -> None:
    actions = menu_actions(window, "ascension")

    assert not actions[tr("mod_sync.menu.open_page")].isEnabled()
    assert not actions[tr("mod_sync.menu.open_definition")].isEnabled()
    assert not actions[tr("mod_sync.menu.copy_message")].isEnabled()


def test_menu_synchronizes_one_mod_unless_a_run_goes_on(window: ModSyncDialog) -> None:
    menu_actions(window, "ascension")[tr("mod_sync.menu.sync_mod")].trigger()

    assert window.worker.config.mod_filter.tp2_names == {"ascension"}
    assert not menu_actions(window, "tweaks")[tr("mod_sync.menu.sync_mod")].isEnabled()


def test_deferred_mod_offers_to_copy_its_reason(window: ModSyncDialog) -> None:
    worker = start_run(window, "tweaks")
    worker.selection_made.emit([TWEAKS])
    worker.mod_done.emit(
        ModSyncResult("tweaks", SyncStatus.DEFERRED, reason=SyncReason.SOURCE_CHECK_DEFERRED)
    )

    assert menu_actions(window, "tweaks")[tr("mod_sync.menu.copy_message")].isEnabled()


COMPARE_PAGE = "https://github.com/author/tweaks/compare/v2...HEAD"
BRANCH_AHEAD = ReviewFinding(
    ReviewKind.BRANCH_AHEAD_OF_RELEASE,
    {"release": "v2", "commits": "64", "link": COMPARE_PAGE},
)


def finish_tweaks(window: ModSyncDialog, result: ModSyncResult) -> None:
    worker = start_run(window, "tweaks")
    worker.selection_made.emit([TWEAKS])
    worker.mod_done.emit(result)


def test_unchanged_mod_shows_its_finding_and_its_page_in_the_tooltip(
    window: ModSyncDialog,
) -> None:
    finish_tweaks(
        window, ModSyncResult("tweaks", SyncStatus.UNCHANGED, review_findings=[BRANCH_AHEAD])
    )

    finding = tr("mod_sync.review.branch_ahead_of_release", release="v2", commits="64")
    message_item = window.sync_table.table.item_of("tweaks", COL_MESSAGE)
    assert cell(window, "tweaks", COL_STATUS) == tr("mod_sync.status.unchanged")
    assert message_item.text() == finding
    assert message_item.toolTip() == f"{finding}\n{COMPARE_PAGE}"


def test_findings_follow_the_reason_of_the_mod(window: ModSyncDialog) -> None:
    finish_tweaks(
        window,
        ModSyncResult(
            "tweaks",
            SyncStatus.DEFERRED,
            reason=SyncReason.SOURCE_CHECK_DEFERRED,
            review_findings=[
                ReviewFinding(ReviewKind.OUTDATED, {"current": "1", "latest": "v2"}),
                BRANCH_AHEAD,
            ],
        ),
    )

    assert cell(window, "tweaks", COL_MESSAGE).split("; ") == [
        tr("mod_sync.reason.source_check_deferred"),
        tr("mod_sync.review.outdated", current="1", latest="v2"),
        tr("mod_sync.review.branch_ahead_of_release", release="v2", commits="64"),
    ]


def test_menu_opens_the_page_of_a_finding(
    window: ModSyncDialog, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    assert not menu_actions(window, "tweaks")[tr("mod_sync.menu.open_review_pages")].isEnabled()

    finish_tweaks(
        window, ModSyncResult("tweaks", SyncStatus.UNCHANGED, review_findings=[BRANCH_AHEAD])
    )
    menu_actions(window, "tweaks")[tr("mod_sync.menu.open_review_pages")].trigger()

    assert opened == [QUrl(COMPARE_PAGE).toString()]


# ========================================
# SETTINGS, GITHUB AND LANGUAGE
# ========================================


@pytest.mark.parametrize(
    ("quota", "key"),
    [
        (GitHubQuota(4812, 5000, authenticated=True), "mod_sync.github.quota"),
        (GitHubQuota(52, 60, authenticated=False), "mod_sync.github.anonymous"),
    ],
)
def test_github_quota_is_shown_beside_the_settings(
    window: ModSyncDialog, quota: GitHubQuota, key: str
) -> None:
    assert window.github_label.text() == tr("mod_sync.github.checking")

    window.quota_worker.checked.emit(quota)

    assert window.github_label.text() == tr(key, remaining=quota.remaining, limit=quota.limit)


@pytest.mark.parametrize(
    ("rejected", "key"),
    [(True, "mod_sync.github.rejected"), (False, "mod_sync.github.unreachable")],
)
def test_github_failure_tells_a_rejected_token_apart(
    window: ModSyncDialog, rejected: bool, key: str
) -> None:
    window.quota_worker.failed.emit(rejected)

    assert window.github_label.text() == tr(key)


def test_github_quota_is_read_again_after_each_run(window: ModSyncDialog) -> None:
    start_run(window, "tweaks").end(SyncStats())

    assert len(IdleQuotaWorker.started_tokens) == 2


def accept_settings(monkeypatch: pytest.MonkeyPatch, tool_settings: ToolSettings) -> None:
    """The settings dialog is accepted with these settings."""
    monkeypatch.setattr(
        sync_dialog_module.SyncSettingsDialog, "exec", lambda self: QDialog.DialogCode.Accepted
    )
    monkeypatch.setattr(
        sync_dialog_module.SyncSettingsDialog, "tool_settings", lambda self: tool_settings
    )


def test_changed_token_is_saved_and_checked_at_once(
    window: ModSyncDialog, settings: QSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    accept_settings(monkeypatch, ToolSettings(github_token="ghp_new"))

    window.settings_button.click()

    assert ToolSettings.load(settings).github_token == "ghp_new"
    assert IdleQuotaWorker.started_tokens[-1] == "ghp_new"


def test_unchanged_token_is_not_checked_again(
    window: ModSyncDialog, monkeypatch: pytest.MonkeyPatch
) -> None:
    accept_settings(monkeypatch, ToolSettings(create_new=False))

    window.settings_button.click()

    assert IdleQuotaWorker.started_tokens == [None]
    assert not window.tool_settings.create_new


def test_language_change_translates_the_window_and_is_remembered(
    window: ModSyncDialog, settings: QSettings, language: str
) -> None:
    other_language = "en_US" if language != "en_US" else "fr_FR"

    window.language_selector.select_language(other_language)

    assert settings.value(MOD_SYNC_LANGUAGE_SETTING) == other_language
    assert window.windowTitle() == tr("mod_sync.title")
    header = window.sync_table.table.horizontalHeaderItem(COL_STATUS).text()
    assert header == tr("mod_sync.column.status")
    assert window.sync_shown_button.text() == tr("mod_sync.run.shown", count=3)
    # The name of the mod follows the language as well
    assert cell(window, "c#brage", COL_NAME) == "Brage"


# ========================================
# VERSIONS
# ========================================


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (None, "1.0"),
        (
            ModSyncResult("m", SyncStatus.UNCHANGED, previous_version="1.0", version="1.0"),
            "1.0",
        ),
        (ModSyncResult("m", SyncStatus.SKIPPED, previous_version="1.0", version="2.0"), "1.0"),
    ],
)
def test_version_column_keeps_the_stored_version_unless_a_new_one_is_applied(
    result: ModSyncResult | None, expected: str
) -> None:
    assert version_text("1.0", result) == expected


def test_created_mod_shows_its_first_version() -> None:
    result = ModSyncResult("m", SyncStatus.CREATED, version="2.0")

    assert version_text(None, result) == tr("mod_sync.version.created", version="2.0")


# ========================================
# FILTER AND SEARCH
# ========================================


def choose_filter(window: ModSyncDialog, table_filter: TableFilter) -> None:
    combo = window.sync_table.filter_combo
    combo.setCurrentIndex(
        next(index for index in range(combo.count()) if combo.itemData(index) == table_filter)
    )


@pytest.fixture
def run_of_three_mods(window: ModSyncDialog, language: str) -> IdleWorker:
    """Run where Brage got a new version to review, Ascension is unchanged, Tweaks waits."""
    worker = start_run(window, "c#brage", "ascension", "tweaks")
    worker.selection_made.emit([brage(language), ASCENSION, TWEAKS])
    worker.mod_done.emit(
        ModSyncResult(
            "c#brage",
            SyncStatus.UPDATED,
            previous_version="1.0",
            version="2.0",
            review_findings=[ReviewFinding(ReviewKind.BRANCH_MOVED)],
        )
    )
    worker.mod_done.emit(ModSyncResult("ascension", SyncStatus.UNCHANGED))
    return worker


@pytest.mark.parametrize(
    ("table_filter", "expected"),
    [
        (RowFilter.ALL, ["c#brage", "ascension", "tweaks"]),
        (RowFilter.ACTIVE, ["tweaks"]),
        (SyncStatus.UNCHANGED, ["ascension"]),
        (SyncStatus.ERROR, []),
        (RowFilter.REVIEW, ["c#brage"]),
        (RowFilter.NEW_VERSIONS, ["c#brage"]),
    ],
)
def test_filter_keeps_only_the_mods_of_its_entry(
    window: ModSyncDialog,
    run_of_three_mods: IdleWorker,
    table_filter: TableFilter,
    expected: list[str],
) -> None:
    choose_filter(window, table_filter)

    assert shown_mods(window) == expected


def test_filter_follows_the_mods_while_the_run_goes(
    window: ModSyncDialog, run_of_three_mods: IdleWorker
) -> None:
    choose_filter(window, SyncStatus.ERROR)

    run_of_three_mods.mod_done.emit(ModSyncResult("tweaks", SyncStatus.ERROR))

    assert shown_mods(window) == ["tweaks"]


@pytest.mark.parametrize("search_text", ["le fier", "BRAGE", "c#br"])
def test_search_matches_the_localized_name_the_english_name_or_the_tp2(
    window: ModSyncDialog, search_text: str
) -> None:
    window.sync_table.search_edit.setText(search_text)

    assert shown_mods(window) == ["c#brage"]


def test_games_filter_keeps_the_mods_supporting_a_chosen_game(window: ModSyncDialog) -> None:
    window.sync_table.games_filter.set_selected_keys(["eet", "bgee"])

    assert shown_mods(window) == ["c#brage", "tweaks"]
    assert window.sync_shown_button.text() == tr("mod_sync.run.shown", count=2)


def test_footer_counter_shows_the_mods_it_counts(
    window: ModSyncDialog, run_of_three_mods: IdleWorker
) -> None:
    counters = window.sync_table._counters_label
    assert tr("mod_sync.summary.review", count=1) in counters.text()
    assert tr("mod_sync.summary.new_versions", count=1) in counters.text()

    counters.linkActivated.emit(RowFilter.NEW_VERSIONS.value)

    assert window.sync_table.filter_combo.currentData() is RowFilter.NEW_VERSIONS
    assert shown_mods(window) == ["c#brage"]


def test_chosen_suggestion_is_scrolled_to_the_middle_and_becomes_the_current_row(
    opened_window: ModSyncDialog, qtbot: QtBot
) -> None:
    mods = [ModEntry(f"mod{number:03}", f"Mod {number:03}") for number in range(200)]
    opened_window.list_worker.listed.emit(mods)
    table = opened_window.sync_table
    table.search_edit.setText("mod150")

    table._completer.activated.emit("Mod 150 (mod150)")

    qtbot.waitUntil(lambda: table.search_edit.text() == "")
    row_rect = table.table.visualRect(table.table.model().index(150, COL_NAME))
    viewport_height = table.table.viewport().height()
    # The table scrolls by whole rows: the row lands in the middle third of the view
    assert viewport_height / 3 < row_rect.center().y() < viewport_height * 2 / 3
    assert table.table.currentRow() == 150


# ========================================
# SORT
# ========================================


def table_order(window: ModSyncDialog) -> list[str]:
    table = window.sync_table.table
    return [table.key_at(row) for row in range(table.rowCount())]


def click_header(window: ModSyncDialog, column: int) -> None:
    window.sync_table.table.horizontalHeader().sectionClicked.emit(column)


def test_name_header_sorts_ascending_descending_then_back_in_lcc_order(
    window: ModSyncDialog,
) -> None:
    header = window.sync_table.table.horizontalHeader()

    click_header(window, COL_NAME)
    assert table_order(window) == ["ascension", "c#brage", "tweaks"]
    assert header.isSortIndicatorShown()

    click_header(window, COL_NAME)
    assert table_order(window) == ["tweaks", "c#brage", "ascension"]

    click_header(window, COL_NAME)
    assert table_order(window) == ["c#brage", "ascension", "tweaks"]
    assert not header.isSortIndicatorShown()


def test_status_header_sorts_problems_first_and_never_processed_mods_last(
    window: ModSyncDialog, language: str
) -> None:
    worker = start_run(window, "c#brage", "tweaks")
    worker.selection_made.emit([brage(language), TWEAKS])
    worker.mod_done.emit(ModSyncResult("c#brage", SyncStatus.UPDATED))
    worker.mod_done.emit(ModSyncResult("tweaks", SyncStatus.ERROR))

    click_header(window, COL_STATUS)

    assert table_order(window) == ["tweaks", "c#brage", "ascension"]


def test_message_header_sorts_by_the_message_shown(window: ModSyncDialog) -> None:
    worker = start_run(window, "c#brage", "tweaks")
    worker.selection_made.emit([TWEAKS])
    worker.mod_done.emit(
        ModSyncResult("tweaks", SyncStatus.SKIPPED, reason=SyncReason.NO_FILES)
    )

    click_header(window, COL_MESSAGE)
    click_header(window, COL_MESSAGE)

    assert table_order(window)[0] == "tweaks"


def test_sorted_rows_keep_their_place_while_a_run_updates_them(
    window: ModSyncDialog, language: str
) -> None:
    click_header(window, COL_STATUS)
    worker = start_run(window, "tweaks")
    worker.selection_made.emit([TWEAKS])

    worker.mod_done.emit(ModSyncResult("tweaks", SyncStatus.ERROR))

    assert table_order(window) == ["c#brage", "ascension", "tweaks"]
    assert cell(window, "tweaks", COL_STATUS) == tr("mod_sync.status.error")


def test_sort_keeps_the_checks_and_the_filters(window: ModSyncDialog, qtbot: QtBot) -> None:
    window.sync_table.set_checked(["tweaks"], checked=True)
    window.sync_table.games_filter.set_selected_keys(["bg2ee"])

    click_header(window, COL_NAME)

    assert shown_mods(window) == ["ascension", "c#brage"]
    assert selected_mods(window) == ["tweaks"]


def test_check_column_header_does_not_sort(window: ModSyncDialog) -> None:
    click_header(window, COL_CHECK)

    assert table_order(window) == ["c#brage", "ascension", "tweaks"]
    assert not window.sync_table.table.horizontalHeader().isSortIndicatorShown()


def test_listing_shows_the_reading_in_progress(opened_window: ModSyncDialog) -> None:
    progress = opened_window.sync_table.panel.progress
    list_worker = opened_window.list_worker

    list_worker.stepped.emit(ListStep.LCC_DOWNLOAD, 1, 4)

    assert progress.format() == tr("mod_sync.listing.lcc_download", done=1, total=4)
    assert (progress.value(), progress.maximum()) == (1, 4)

    list_worker.stepped.emit(ListStep.DEFINITIONS, 2, 3)

    assert progress.format() == tr("mod_sync.listing.definitions", done=2, total=3)

    list_worker.listed.emit([ASCENSION, TWEAKS])

    assert progress.format() == tr("mod_sync.progress.listed", total=2)


def test_run_shows_its_readings_until_the_mods_are_selected(window: ModSyncDialog) -> None:
    worker = start_run(window, "tweaks")
    progress = window.sync_table.panel.progress

    worker.list_stepped.emit(ListStep.CATALOGUE, 0, 0)

    assert progress.format() == tr("mod_sync.listing.catalogue", done=0, total=0)
    assert progress.is_busy()

    worker.selection_made.emit([TWEAKS])

    assert progress.format() == tr("mod_sync.progress.selected", total=1)


# ========================================
# PINS
# ========================================


class IdlePinWorker(IdleRead):
    """Pin or unpin of a mod, answered with `done` or `failed`."""

    done = Signal()
    failed = Signal(str)

    def __init__(self, config: SyncConfig, tp2_name: str, reference: str | None) -> None:
        super().__init__()
        self.config = config
        self.tp2_name = tp2_name
        self.reference = reference


@pytest.fixture
def pin_workers(monkeypatch: pytest.MonkeyPatch) -> list[IdlePinWorker]:
    """Pins and unpins started by the window or the pin dialog, in order."""
    started: list[IdlePinWorker] = []

    def start_pin(config: SyncConfig, tp2_name: str, reference: str | None) -> IdlePinWorker:
        started.append(IdlePinWorker(config, tp2_name, reference))
        return started[-1]

    monkeypatch.setattr(pin_dialog_module, "PinWorker", start_pin)
    monkeypatch.setattr(sync_dialog_module, "PinWorker", start_pin)
    return started


@pytest.fixture
def pinned_window(opened_window: ModSyncDialog, tmp_path: Path, language: str) -> ModSyncDialog:
    """Window listing Brage, stored and pinned on master, and Ascension, never stored."""
    definition_path = tmp_path / "c#brage.json"
    definition_path.write_text("{}", encoding="utf-8")
    opened_window.list_worker.listed.emit(
        [replace(brage(language, definition_path), pin="master"), ASCENSION]
    )
    return opened_window


def pinned_brage(window: ModSyncDialog) -> ModEntry:
    return window.sync_table._rows["c#brage"].entry


def test_menu_pins_a_stored_mod_and_unpins_a_pinned_one_unless_a_run_goes_on(
    pinned_window: ModSyncDialog,
) -> None:
    brage_actions = menu_actions(pinned_window, "c#brage")
    ascension_actions = menu_actions(pinned_window, "ascension")

    assert brage_actions[tr("mod_sync.menu.pin")].isEnabled()
    assert brage_actions[tr("mod_sync.menu.unpin")].isEnabled()
    assert not ascension_actions[tr("mod_sync.menu.pin")].isEnabled()
    assert not ascension_actions[tr("mod_sync.menu.unpin")].isEnabled()

    start_run(pinned_window, "ascension")
    running_actions = menu_actions(pinned_window, "c#brage")

    assert not running_actions[tr("mod_sync.menu.pin")].isEnabled()
    assert not running_actions[tr("mod_sync.menu.unpin")].isEnabled()


def test_pinned_mod_shows_a_pin_with_its_reference(pinned_window: ModSyncDialog) -> None:
    brage_item = pinned_window.sync_table.table.item_of("c#brage", COL_NAME)
    ascension_item = pinned_window.sync_table.table.item_of("ascension", COL_NAME)

    assert not brage_item.icon().isNull()
    assert brage_item.toolTip() == tr("mod_sync.pin.tooltip", reference="master")
    assert ascension_item.icon().isNull()
    assert ascension_item.toolTip() == ""


@pytest.mark.parametrize(
    ("answer", "synchronized"),
    [(QDialog.DialogCode.Accepted, {"c#brage"}), (QDialog.DialogCode.Rejected, None)],
)
def test_mod_is_synchronized_once_pinned(
    pinned_window: ModSyncDialog,
    monkeypatch: pytest.MonkeyPatch,
    answer: QDialog.DialogCode,
    synchronized: set[str] | None,
) -> None:
    asked: list[ModEntry] = []

    class AnsweredPinDialog:
        def __init__(self, config: SyncConfig, entry: ModEntry, parent: QWidget) -> None:
            asked.append(entry)

        def exec(self) -> QDialog.DialogCode:
            return answer

    monkeypatch.setattr(sync_dialog_module, "PinDialog", AnsweredPinDialog)

    menu_actions(pinned_window, "c#brage")[tr("mod_sync.menu.pin")].trigger()

    assert asked == [pinned_brage(pinned_window)]
    worker = pinned_window.worker
    assert (worker.config.mod_filter.tp2_names if worker else None) == synchronized


def test_mod_is_synchronized_once_unpinned(
    pinned_window: ModSyncDialog, pin_workers: list[IdlePinWorker]
) -> None:
    menu_actions(pinned_window, "c#brage")[tr("mod_sync.menu.unpin")].trigger()

    assert [(worker.tp2_name, worker.reference) for worker in pin_workers] == [
        ("c#brage", None)
    ]
    assert pinned_window.worker is None

    pin_workers[0].done.emit()

    assert pinned_window.worker.config.mod_filter.tp2_names == {"c#brage"}


def test_unpin_failure_is_reported_without_synchronizing(
    pinned_window: ModSyncDialog,
    pin_workers: list[IdlePinWorker],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    errors: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "critical", lambda parent, title, text, *args: errors.append(text)
    )

    menu_actions(pinned_window, "c#brage")[tr("mod_sync.menu.unpin")].trigger()
    pin_workers[0].failed.emit("Disk full")

    assert errors == [tr("mod_sync.pin.unpin_failed", error="Disk full")]
    assert pinned_window.worker is None


@pytest.fixture
def pin_dialog(
    qtbot: QtBot, pinned_window: ModSyncDialog, pin_workers: list[IdlePinWorker]
) -> PinDialog:
    """Pin dialog of Brage, pinned on master."""
    dialog = PinDialog(SyncConfig(), pinned_brage(pinned_window), pinned_window)
    qtbot.addWidget(dialog)
    dialog.show()
    return dialog


def test_pin_dialog_shows_the_reference_of_the_pinned_mod(pin_dialog: PinDialog) -> None:
    assert pin_dialog.windowTitle() == tr("mod_sync.pin.title", name="Brage le Fier")
    assert pin_dialog.reference_edit.text() == "master"


def test_empty_reference_pins_nothing(pin_dialog: PinDialog) -> None:
    pin_dialog.reference_edit.setText("   ")

    assert not pin_dialog.pin_button.isEnabled()


def test_recorded_pin_accepts_the_dialog(
    pin_dialog: PinDialog, pin_workers: list[IdlePinWorker]
) -> None:
    pin_dialog.reference_edit.setText(" dev@a1b2c3d ")
    pin_dialog.pin_button.click()

    assert [(worker.tp2_name, worker.reference) for worker in pin_workers] == [
        ("c#brage", "dev@a1b2c3d")
    ]

    pin_workers[0].done.emit()

    assert pin_dialog.result() == QDialog.DialogCode.Accepted


def test_pin_failure_keeps_the_dialog_open_to_correct_the_reference(
    pin_dialog: PinDialog, pin_workers: list[IdlePinWorker]
) -> None:
    pin_dialog.reference_edit.setText("missing")
    pin_dialog.pin_button.click()

    assert not pin_dialog.reference_edit.isEnabled()
    assert pin_dialog.status_label.text() == tr("mod_sync.pin.resolving")

    # The pin being recorded cannot be cancelled
    pin_dialog.reject()
    assert pin_dialog.isVisible()

    pin_workers[0].failed.emit("Reference missing not found")

    assert pin_dialog.isVisible()
    assert pin_dialog.status_label.text() == tr(
        "mod_sync.pin.failed", error="Reference missing not found"
    )
    assert pin_dialog.reference_edit.isEnabled()
    assert pin_dialog.reference_edit.text() == "missing"
    assert pin_dialog.pin_button.isEnabled()
