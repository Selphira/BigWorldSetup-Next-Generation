"""L8: the synchronization window lists the selected mods and follows each of them."""

from collections.abc import Iterator
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QMessageBox
import pytest
from pytestqt.qtbot import QtBot

from constants import (
    MOD_SYNC_DETAILS_SPLITTER_SETTING,
    MOD_SYNC_LANGUAGE_SETTING,
    ROLE_SYNC_PROGRESS,
)
from core.TranslationManager import get_translator, tr
from util.mod_sync.gui import sync_dialog as sync_dialog_module
from util.mod_sync.gui.result_texts import step_text, version_text
from util.mod_sync.gui.sync_dialog import ModSyncDialog
from util.mod_sync.gui.sync_table import (
    COL_MESSAGE,
    COL_NAME,
    COL_SOURCE,
    COL_STATUS,
    COL_VERSION,
    RowFilter,
    TableFilter,
)
from util.mod_sync.models.source_check import (
    Acquisition,
    ConsultationOutcome,
    SourceCheck,
    SourceIdentity,
    SourceProvider,
    UpdateFinding,
)
from util.mod_sync.models.sync_progress import ModEntry, SyncStep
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


class IdleWorker(QObject):
    """Worker of a run whose events the test sends itself."""

    selection_made = Signal(object)
    mod_begun = Signal(str)
    step_changed = Signal(str, object)
    step_percent = Signal(str, int)
    mod_done = Signal(object)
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


@pytest.fixture
def settings(tmp_path: Path) -> QSettings:
    return QSettings(str(tmp_path / "mod_sync.ini"), QSettings.Format.IniFormat)


@pytest.fixture
def window(qtbot: QtBot, settings: QSettings, monkeypatch: pytest.MonkeyPatch) -> ModSyncDialog:
    """Window whose runs are driven by the test, its settings kept in a temporary file."""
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


def start_run(window: ModSyncDialog, tmp_path: Path) -> IdleWorker:
    definitions_dir = tmp_path / "mods"
    definitions_dir.mkdir(exist_ok=True)
    window.options_panel.definitions_row.edit.setText(str(definitions_dir))
    window.options_panel.archives_row.edit.setText(str(tmp_path / "archives"))

    window.start_button.click()
    return window.worker


BRAGE_PAGE = "https://example.invalid/brage"


def brage(language: str) -> ModEntry:
    return ModEntry(
        "c#brage", "Brage", {language: "Brage le Fier"}, version="1.0", homepage=BRAGE_PAGE
    )


def cell(window: ModSyncDialog, tp2_name: str, column: int) -> str:
    return window.sync_table.table.item_of(tp2_name, column).text()


def test_starting_a_run_folds_the_options_and_locks_them_until_it_ends(
    window: ModSyncDialog, tmp_path: Path
) -> None:
    worker = start_run(window, tmp_path)

    assert window.options_panel.is_collapsed()
    assert not window.options_panel.force_lcc_checkbox.isEnabled()
    assert not window.language_selector.isEnabled()
    assert not window.start_button.isEnabled()

    worker.end(SyncStats())

    assert window.options_panel.is_collapsed()
    assert window.options_panel.force_lcc_checkbox.isEnabled()
    assert window.language_selector.isEnabled()
    assert window.start_button.isEnabled()


def test_run_without_archives_directory_does_not_start(
    window: ModSyncDialog, monkeypatch: pytest.MonkeyPatch
) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "warning", lambda parent, title, text, *args: warnings.append(text)
    )
    window.options_panel.archives_row.edit.setText("")

    window.start_button.click()

    assert warnings == [tr("mod_sync.error.archives_dir_required")]
    assert window.worker is None
    assert not window.options_panel.is_collapsed()


def test_selected_mods_are_listed_waiting_then_follow_their_step_and_result(
    window: ModSyncDialog, tmp_path: Path, language: str
) -> None:
    worker = start_run(window, tmp_path)

    worker.selection_made.emit([brage(language), ModEntry("ascension", "Ascension")])

    assert window.sync_table.table.rowCount() == 2
    assert cell(window, "c#brage", COL_NAME) == "Brage le Fier"
    assert cell(window, "c#brage", COL_VERSION) == "1.0"
    assert cell(window, "ascension", COL_STATUS) == tr("mod_sync.status.pending")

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


def mod_percent(window: ModSyncDialog, tp2_name: str) -> int | None:
    return window.sync_table.table.item_of(tp2_name, COL_MESSAGE).data(ROLE_SYNC_PROGRESS)


def test_mod_in_progress_shows_a_bar_that_never_goes_back_then_its_message(
    window: ModSyncDialog, tmp_path: Path, language: str
) -> None:
    worker = start_run(window, tmp_path)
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
    """Brage whose new archive could not be downloaded, its check of GitHub answered."""
    return ModSyncResult(
        "c#brage",
        SyncStatus.ERROR,
        reason=SyncReason.ARCHIVE_NOT_OBTAINED,
        reason_arguments={"archive": "brage.zip"},
        detail="HTTP 404",
        previous_version="1.0",
        version="2.0",
        source=SourceKind.RELEASE,
        source_check=SourceCheck(
            SourceIdentity(SourceProvider.GITHUB, "owner/brage"),
            ConsultationOutcome.SUCCEEDED,
            UpdateFinding.UNDETERMINED,
            Acquisition.AUTOMATIC,
            explanation="Release v2.0 found",
        ),
        review_findings=[
            ReviewFinding(ReviewKind.OUTDATED, {"current": "1.0", "latest": "2.0"})
        ],
        sources_used=["lcc", "github"],
    )


def details_text(window: ModSyncDialog) -> str:
    return window.sync_table.details_panel.toPlainText()


def select_mod(window: ModSyncDialog, tp2_name: str) -> None:
    window.sync_table.table.selectRow(window.sync_table.table.row_of(tp2_name))


def test_failed_mod_shows_its_translated_reason_in_its_row(
    window: ModSyncDialog, tmp_path: Path, language: str
) -> None:
    worker = start_run(window, tmp_path)
    worker.selection_made.emit([brage(language)])

    worker.mod_done.emit(failed_brage())

    reason = tr("mod_sync.reason.archive_not_obtained", archive="brage.zip")
    assert cell(window, "c#brage", COL_MESSAGE) == f"{reason}{tr('mod_sync.separator')}HTTP 404"
    # The new version was not applied: the stored one is still shown
    assert cell(window, "c#brage", COL_VERSION) == "1.0"
    assert window.sync_table.table.item_of("c#brage", COL_NAME).toolTip() == ""


def test_details_invite_to_select_a_mod_then_follow_the_selected_one(
    window: ModSyncDialog, tmp_path: Path, language: str
) -> None:
    worker = start_run(window, tmp_path)
    worker.selection_made.emit([brage(language), ModEntry("ascension", "Ascension")])
    assert details_text(window) == tr("mod_sync.details.placeholder")

    select_mod(window, "c#brage")

    assert "c#brage" in details_text(window)
    assert BRAGE_PAGE in details_text(window)
    assert tr("mod_sync.status.error") not in details_text(window)

    worker.mod_done.emit(failed_brage())

    details = details_text(window)
    assert (
        tr(
            "mod_sync.details.status_reason",
            status=tr("mod_sync.status.error"),
            reason=(
                f"{tr('mod_sync.reason.archive_not_obtained', archive='brage.zip')}"
                f"{tr('mod_sync.separator')}HTTP 404"
            ),
        )
        in details
    )
    assert tr("mod_sync.details.sources_used", sources="lcc, github") in details
    assert "owner/brage" in details
    assert "Release v2.0 found" in details
    assert tr("mod_sync.review.outdated", current="1.0", latest="2.0") in details

    select_mod(window, "ascension")

    assert "c#brage" not in details_text(window)


def test_details_are_emptied_when_a_new_run_starts(
    window: ModSyncDialog, tmp_path: Path, language: str
) -> None:
    worker = start_run(window, tmp_path)
    worker.selection_made.emit([brage(language)])
    select_mod(window, "c#brage")
    worker.end(SyncStats())

    start_run(window, tmp_path)

    assert details_text(window) == tr("mod_sync.details.placeholder")


def menu_actions(window: ModSyncDialog, tp2_name: str) -> dict[str, QAction]:
    menu = window.sync_table._build_context_menu(tp2_name)
    return {action.text(): action for action in menu.actions()}


def test_menu_opens_the_page_of_the_mod_and_copies_its_message(
    window: ModSyncDialog, tmp_path: Path, language: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    worker = start_run(window, tmp_path)
    worker.selection_made.emit([brage(language)])
    worker.mod_done.emit(failed_brage())
    actions = menu_actions(window, "c#brage")

    actions[tr("mod_sync.menu.open_page")].trigger()
    actions[tr("mod_sync.menu.copy_message")].trigger()

    assert opened == [QUrl(BRAGE_PAGE).toString()]
    reason = tr("mod_sync.reason.archive_not_obtained", archive="brage.zip")
    assert QGuiApplication.clipboard().text() == f"{reason}{tr('mod_sync.separator')}HTTP 404"


def test_menu_disables_what_a_mod_without_page_or_message_cannot_use(
    window: ModSyncDialog, tmp_path: Path
) -> None:
    worker = start_run(window, tmp_path)
    worker.selection_made.emit([ModEntry("ascension", "Ascension")])
    worker.mod_done.emit(ModSyncResult("ascension", SyncStatus.UNCHANGED))

    actions = menu_actions(window, "ascension")

    assert not actions[tr("mod_sync.menu.open_page")].isEnabled()
    assert not actions[tr("mod_sync.menu.copy_message")].isEnabled()


def test_deferred_mod_offers_to_copy_its_reason(window: ModSyncDialog, tmp_path: Path) -> None:
    worker = start_run(window, tmp_path)
    worker.selection_made.emit([ModEntry("tweaks", "Tweaks")])
    worker.mod_done.emit(
        ModSyncResult("tweaks", SyncStatus.DEFERRED, reason=SyncReason.SOURCE_CHECK_DEFERRED)
    )

    assert menu_actions(window, "tweaks")[tr("mod_sync.menu.copy_message")].isEnabled()


def test_result_of_the_rules_pass_replaces_the_first_one_without_counting_the_mod_twice(
    window: ModSyncDialog, tmp_path: Path, language: str
) -> None:
    worker = start_run(window, tmp_path)
    worker.selection_made.emit([brage(language)])

    worker.mod_done.emit(ModSyncResult("c#brage", SyncStatus.UNCHANGED))
    worker.mod_done.emit(ModSyncResult("c#brage", SyncStatus.UPDATED))

    counters = window.sync_table._counters_label.text()
    assert window.sync_table.panel.progress.value() == 1
    assert tr("mod_sync.summary.updated", count=1) in counters
    assert tr("mod_sync.summary.unchanged", count=1) not in counters


def test_stopped_run_tells_the_rules_were_not_resolved(
    window: ModSyncDialog, tmp_path: Path, language: str
) -> None:
    worker = start_run(window, tmp_path)
    worker.selection_made.emit([brage(language)])
    worker.mod_done.emit(ModSyncResult("c#brage", SyncStatus.CANCELLED))

    worker.end(
        SyncStats(total_lcc_mods=10, selected_mods=1, github_rate_limited=True, stopped=True)
    )

    report = window.sync_table._report_label.text()
    assert tr("mod_sync.summary.selected", selected=1, total=10) in report
    assert tr("mod_sync.summary.github_rate_limited") in report
    assert tr("mod_sync.stop.rules_not_resolved") in report
    assert window.sync_table.panel.progress.format() == tr("mod_sync.stop.stopped")


def test_run_failure_is_reported_and_unlocks_the_options(
    window: ModSyncDialog, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    errors: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "critical", lambda parent, title, text, *args: errors.append(text)
    )
    worker = start_run(window, tmp_path)
    worker.running = False

    worker.error.emit("LCC unreachable")

    assert errors == [tr("mod_sync.error.failed", error="LCC unreachable")]
    assert window.start_button.isEnabled()
    assert window.sync_table.panel.progress.format() == tr("mod_sync.progress.failed")


def test_language_change_translates_the_window_and_is_remembered(
    window: ModSyncDialog, tmp_path: Path, settings: QSettings, language: str
) -> None:
    other_language = "en_US" if language != "en_US" else "fr_FR"
    worker = start_run(window, tmp_path)
    worker.selection_made.emit([brage(language)])
    worker.end(SyncStats())

    window.language_selector.select_language(other_language)

    assert settings.value(MOD_SYNC_LANGUAGE_SETTING) == other_language
    assert window.windowTitle() == tr("mod_sync.title")
    header = window.sync_table.table.horizontalHeaderItem(COL_STATUS).text()
    assert header == tr("mod_sync.column.status")
    assert cell(window, "c#brage", COL_STATUS) == tr("mod_sync.status.pending")
    # The name of the mod follows the language as well
    assert cell(window, "c#brage", COL_NAME) == "Brage"


def test_folded_options_stay_folded_at_next_opening(
    window: ModSyncDialog, qtbot: QtBot
) -> None:
    window.options_panel.set_collapsed(True)
    window.close()

    reopened = ModSyncDialog()
    qtbot.addWidget(reopened)

    assert reopened.options_panel.is_collapsed()


def test_height_of_the_details_is_kept_at_next_opening(
    window: ModSyncDialog, qtbot: QtBot, settings: QSettings
) -> None:
    window.sync_table.splitter.setSizes([300, 250])
    sizes = window.sync_table.splitter.sizes()
    window.close()
    assert settings.value(MOD_SYNC_DETAILS_SPLITTER_SETTING) is not None

    reopened = ModSyncDialog()
    qtbot.addWidget(reopened)
    reopened.resize(window.size())
    reopened.show()

    assert reopened.sync_table.splitter.sizes() == sizes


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


def shown_mods(window: ModSyncDialog) -> list[str]:
    table = window.sync_table.table
    return [table.key_at(row) for row in range(table.rowCount()) if not table.isRowHidden(row)]


def choose_filter(window: ModSyncDialog, table_filter: TableFilter) -> None:
    combo = window.sync_table.filter_combo
    combo.setCurrentIndex(
        next(index for index in range(combo.count()) if combo.itemData(index) == table_filter)
    )


@pytest.fixture
def run_of_three_mods(window: ModSyncDialog, tmp_path: Path, language: str) -> IdleWorker:
    """Run where Brage got a new version to review, Ascension is unchanged, Tweaks waits."""
    worker = start_run(window, tmp_path)
    worker.selection_made.emit(
        [brage(language), ModEntry("ascension", "Ascension"), ModEntry("tweaks", "Tweaks")]
    )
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
    window: ModSyncDialog, run_of_three_mods: IdleWorker, search_text: str
) -> None:
    window.sync_table.search_edit.setText(search_text)

    assert shown_mods(window) == ["c#brage"]


def test_footer_counter_shows_the_mods_it_counts(
    window: ModSyncDialog, run_of_three_mods: IdleWorker
) -> None:
    counters = window.sync_table._counters_label
    assert tr("mod_sync.summary.review", count=1) in counters.text()
    assert tr("mod_sync.summary.new_versions", count=1) in counters.text()

    counters.linkActivated.emit(RowFilter.NEW_VERSIONS.value)

    assert window.sync_table.filter_combo.currentData() is RowFilter.NEW_VERSIONS
    assert shown_mods(window) == ["c#brage"]


def test_filter_and_search_are_kept_for_the_next_run(
    window: ModSyncDialog, run_of_three_mods: IdleWorker, tmp_path: Path, language: str
) -> None:
    choose_filter(window, RowFilter.ACTIVE)
    window.sync_table.search_edit.setText("asc")
    run_of_three_mods.end(SyncStats())

    worker = start_run(window, tmp_path)
    worker.selection_made.emit([brage(language), ModEntry("ascension", "Ascension")])

    assert window.sync_table.filter_combo.currentData() is RowFilter.ACTIVE
    assert shown_mods(window) == ["ascension"]
