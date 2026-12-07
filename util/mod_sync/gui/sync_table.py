"""Table of the synchronization window: every mod a run may process, checked to be synchronized."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
import html

from PySide6.QtCore import (
    QByteArray,
    QPoint,
    QSignalBlocker,
    QStringListModel,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QAction, QColor, QCursor, QDesktopServices, QGuiApplication, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCompleter,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from constants import SUPPORTED_GAMES
from core.TranslationManager import get_translator, tr
from ui.ButtonIcons import button_icon
from ui.ItemRoles import ROLE_SYNC_PROGRESS
from ui.Stylesheet import (
    COLOR_ACCENT_FOCUS,
    COLOR_ERROR,
    COLOR_INFO,
    COLOR_STATUS_NONE,
    COLOR_STATUS_PARTIAL,
    COLOR_SUCCESS,
    COLOR_TEXT,
    COLOR_WARNING,
    ICON_MOD_PINNED,
    SPACING_SMALL,
)
from ui.widgets.KeyedTableWidget import KeyedTableWidget
from ui.widgets.MultiSelectComboBox import MultiSelectComboBox
from ui.widgets.TableItems import apply_status
from ui.widgets.TaskTablePanel import ColumnSpec, TaskTablePanel
from util.mod_sync.gui.checkable_rows import CheckableRows
from util.mod_sync.gui.result_texts import (
    reason_text,
    result_message,
    result_tooltip,
    source_text,
    status_text,
    step_text,
    version_text,
)
from util.mod_sync.gui.run_summary_banner import RunSummaryBanner
from util.mod_sync.gui.sync_progress_delegate import KeptColorDelegate, SyncProgressDelegate
from util.mod_sync.models.sync_progress import ListStep, ModEntry, SyncStep
from util.mod_sync.models.sync_result import ModSyncResult, SyncStats, SyncStatus

# Width of the games filter
MOD_SYNC_GAME_FILTER_WIDTH = 220

# Default widths of the mod table columns but the last one, which stretches
MOD_SYNC_CHECK_COLUMN_WIDTH = 32
MOD_SYNC_NAME_COLUMN_WIDTH = 280
MOD_SYNC_VERSION_COLUMN_WIDTH = 180
MOD_SYNC_SOURCE_COLUMN_WIDTH = 130
MOD_SYNC_STATUS_COLUMN_WIDTH = 110

# Widths under which the columns cannot be narrowed: name, short columns, message
MOD_SYNC_NAME_COLUMN_MIN_WIDTH = 120
MOD_SYNC_SHORT_COLUMN_MIN_WIDTH = 70
MOD_SYNC_MESSAGE_COLUMN_MIN_WIDTH = 120


COL_CHECK = 0
COL_NAME = 1
COL_VERSION = 2
COL_SOURCE = 3
COL_STATUS = 4
COL_MESSAGE = 5

INTERACTIVE = QHeaderView.ResizeMode.Interactive
COLUMNS = (
    ColumnSpec(
        "mod_sync.column.check", QHeaderView.ResizeMode.Fixed, MOD_SYNC_CHECK_COLUMN_WIDTH
    ),
    ColumnSpec("mod_sync.column.name", INTERACTIVE, MOD_SYNC_NAME_COLUMN_WIDTH),
    ColumnSpec("mod_sync.column.version", INTERACTIVE, MOD_SYNC_VERSION_COLUMN_WIDTH),
    ColumnSpec("mod_sync.column.source", INTERACTIVE, MOD_SYNC_SOURCE_COLUMN_WIDTH),
    ColumnSpec("mod_sync.column.status", INTERACTIVE, MOD_SYNC_STATUS_COLUMN_WIDTH),
    ColumnSpec("mod_sync.column.message", QHeaderView.ResizeMode.Stretch),
)

# Width under which a column cannot be narrowed, lest it disappear
COLUMN_MIN_WIDTHS: dict[int, int] = {
    COL_NAME: MOD_SYNC_NAME_COLUMN_MIN_WIDTH,
    COL_VERSION: MOD_SYNC_SHORT_COLUMN_MIN_WIDTH,
    COL_SOURCE: MOD_SYNC_SHORT_COLUMN_MIN_WIDTH,
    COL_STATUS: MOD_SYNC_SHORT_COLUMN_MIN_WIDTH,
    COL_MESSAGE: MOD_SYNC_MESSAGE_COLUMN_MIN_WIDTH,
}

# Colour of each final status, in the table and in the footer counters
STATUS_COLORS: dict[SyncStatus, str] = {
    SyncStatus.CREATED: COLOR_SUCCESS,
    SyncStatus.UPDATED: COLOR_INFO,
    SyncStatus.UNCHANGED: COLOR_STATUS_NONE,
    SyncStatus.SKIPPED: COLOR_WARNING,
    SyncStatus.DEFERRED: COLOR_STATUS_PARTIAL,
    SyncStatus.ERROR: COLOR_ERROR,
    SyncStatus.CANCELLED: COLOR_STATUS_NONE,
}


class RowFilter(Enum):
    """Entry of the table filter besides the final statuses.

    The value suffixes the i18n key ``mod_sync.filter.<value>``.
    """

    ALL = "all"
    ACTIVE = "active"  # waiting or in progress in the current run
    REVIEW = "review"  # results with findings to review
    NEW_VERSIONS = "new_versions"  # definitions written with a new version


# Rank of each final status when the table is sorted by status: problems first
STATUS_SORT_RANKS: dict[SyncStatus, int] = {
    status: rank
    for rank, status in enumerate(
        (
            SyncStatus.ERROR,
            SyncStatus.DEFERRED,
            SyncStatus.SKIPPED,
            SyncStatus.CANCELLED,
            SyncStatus.CREATED,
            SyncStatus.UPDATED,
            SyncStatus.UNCHANGED,
        )
    )
}
# Then the mods in progress, those waiting in the run, and those never processed
RUNNING_SORT_RANK = len(STATUS_SORT_RANKS)
QUEUED_SORT_RANK = RUNNING_SORT_RANK + 1
IDLE_SORT_RANK = QUEUED_SORT_RANK + 1

# Columns sorted by a click on their header
SORTABLE_COLUMNS = (COL_NAME, COL_STATUS, COL_MESSAGE)


# A filter entry: one of the above, or the mods ending with a final status
type TableFilter = RowFilter | SyncStatus

FILTER_ENTRIES: tuple[TableFilter, ...] = (
    RowFilter.ALL,
    RowFilter.ACTIVE,
    *STATUS_COLORS,
    RowFilter.REVIEW,
    RowFilter.NEW_VERSIONS,
)

# Footer counters, as links to their filter, with their colour
COUNTER_COLORS: dict[TableFilter, str] = {
    **STATUS_COLORS,
    RowFilter.REVIEW: COLOR_ACCENT_FOCUS,
    RowFilter.NEW_VERSIONS: COLOR_INFO,
}


@dataclass
class ModRow:
    """What a row shows of a mod: its last result of the session, or its step in a run.

    Attributes:
        entry: Mod of the row
        queued: Whether the current run still has to process the mod
        step: Step in progress, None while pending or once processed
        percent: Progress of the step, None when it reports none
        mod_percent: Share of the mod processed; it never goes back when a
            step is entered again, for the next archive of the mod
        result: Last result of the mod in the session, None until processed
    """

    entry: ModEntry
    queued: bool = False
    step: SyncStep | None = None
    percent: int | None = None
    mod_percent: int = 0
    result: ModSyncResult | None = None

    def queue(self, entry: ModEntry) -> None:
        """Wait for the current run, forgetting the previous result."""
        self.entry = entry
        self.queued = True
        self.step = None
        self.percent = None
        self.mod_percent = 0
        self.result = None

    @property
    def status_rank(self) -> int:
        """Place of the row when sorted by status, problems first."""
        if self.result is not None:
            return STATUS_SORT_RANKS[self.result.status]
        if self.step is not None:
            return RUNNING_SORT_RANK
        return QUEUED_SORT_RANK if self.queued else IDLE_SORT_RANK

    def matches(self, table_filter: TableFilter) -> bool:
        """Whether the mod belongs to the rows a filter entry keeps."""
        if table_filter is RowFilter.ALL:
            return True
        if table_filter is RowFilter.ACTIVE:
            return self.queued
        if self.result is None:
            return False
        if table_filter is RowFilter.REVIEW:
            return self.result.needs_review
        if table_filter is RowFilter.NEW_VERSIONS:
            return self.result.new_version_applied
        return self.result.status is table_filter

    def matches_search(self, search_text: str, language: str) -> bool:
        """Whether the localized name, the English name or the tp2 contains a text."""
        needle = search_text.strip().casefold()
        names = (self.entry.name_in(language), self.entry.name, self.entry.tp2_name)
        return not needle or any(needle in name.casefold() for name in names)

    def matches_games(self, games: Iterable[str]) -> bool:
        """Whether the mod supports one of the games; no game keeps every mod."""
        wanted = set(games)
        return not wanted or bool(wanted & self.entry.games)


class SyncTable(QWidget):
    """Every mod a run may process, its last result of the session and the run progress.

    The mods are listed once read, then checked to be synchronized. A run
    resets only the rows of the mods it processes: the others keep their
    last result. Every text is rebuilt from the row states, so a language
    change translates the table at once. A click on a row checks it (see
    CheckableRows). A click on the header of the name, status or message
    column sorts the rows ascending, then descending, then back in LCC
    order; the rows then keep their place until the next sort, so they do
    not move while a run updates them. The status filter, the games, the search and the
    "checked only" button hide the other rows; choosing a suggested mod in
    the search checks it, shows it and empties the search for the next one.
    A row offers to synchronize its mod, to pin or unpin it, to open its page
    or definition, or to copy its message. A pinned mod shows a pin beside
    its name, with its reference in the tooltip.

    Signals:
        checks_changed: The checked or the shown mods changed
        sync_requested: A mod is to be synchronized on its own (list[str] of tp2)
        pin_requested: A mod is to be pinned, then synchronized (ModEntry)
        unpin_requested: A mod is to be unpinned, then synchronized (tp2)
    """

    checks_changed = Signal()
    sync_requested = Signal(list)
    pin_requested = Signal(object)
    unpin_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._rows: dict[str, ModRow] = {}
        self._running = False
        self._run_total = 0
        self._started_count = 0
        self._current_tp2: str | None = None
        self._stats: SyncStats | None = None
        self._failed = False
        self._list_failed = False
        # Reading done before the mods are listed or selected, None outside it
        self._list_step: tuple[ListStep, int, int] | None = None
        # Progress of the rules pass (mods done, mods in the pass), None outside it
        self._rules_progress: tuple[int, int] | None = None
        self._completions: dict[str, str] = {}
        # LCC order of the rows, given back by the third click on a sorted header
        self._lcc_order: list[str] = []
        self._sort_column: int | None = None
        self._sort_order = Qt.SortOrder.AscendingOrder
        self._pin_icon = button_icon(ICON_MOD_PINNED)

        self.table = KeyedTableWidget(COL_NAME)
        # Rows stay in LCC order: they change while the run goes on
        self.table.setSortingEnabled(False)
        self.table.setItemDelegate(KeptColorDelegate(self.table))
        self.table.setItemDelegateForColumn(COL_MESSAGE, SyncProgressDelegate(self.table))
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.checks = CheckableRows(self.table, COL_CHECK)
        self.checks.changed.connect(self._on_checks_changed)
        self.panel = TaskTablePanel(
            self.table,
            "mod_sync.table.title",
            COLUMNS,
            filter_label_key="mod_sync.filter.label",
        )
        self.table.horizontalHeader().sectionResized.connect(self._keep_minimum_width)
        self.table.horizontalHeader().sectionClicked.connect(self._on_header_clicked)
        self.filter_combo = self.panel.filter
        self.checked_only_button = QPushButton()
        self.checked_only_button.setCheckable(True)
        self.checked_only_button.toggled.connect(self._apply_filter)
        self.games_filter = MultiSelectComboBox(
            min_selection_count=0,
            show_icon_selection=False,
            placeholder_key="mod_sync.games.all",
        )
        # Game identifiers, as written in the definitions: not translated
        self.games_filter.set_items({game_id: game_id for game_id in SUPPORTED_GAMES})
        self.games_filter.setFixedWidth(MOD_SYNC_GAME_FILTER_WIDTH)
        self.search_edit = QLineEdit()
        self.search_edit.setClearButtonEnabled(True)
        self._create_completer()
        self.panel.add_header_widgets(
            self.checked_only_button, self.games_filter, self.search_edit
        )
        self._retranslate_filter()
        self.filter_combo.currentIndexChanged.connect(self._apply_filter)
        self.games_filter.selection_changed.connect(self._apply_filter)
        self.search_edit.textChanged.connect(self._apply_filter)
        self.search_edit.returnPressed.connect(self._choose_single_shown_mod)

        self.banner = RunSummaryBanner()
        self.banner.errors_requested.connect(lambda: self._show_filter(SyncStatus.ERROR.value))
        self.panel.add_above_table(self.banner)

        self._counters_label = QLabel()
        self._counters_label.setTextFormat(Qt.TextFormat.RichText)
        self._counters_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse
        )
        self._counters_label.linkActivated.connect(self._show_filter)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING_SMALL)
        layout.addWidget(self.panel, 1)
        layout.addWidget(self._counters_label)

        self.panel.progress.start_busy()
        self._refresh_progress()

    # ========================================
    # MODS AND CHECKS
    # ========================================

    def set_mods(self, entries: list[ModEntry]) -> None:
        """List the mods a run may process, keeping the checks of those still listed."""
        checked = set(self.checked_mods())
        self.table.clear_rows()
        self._rows.clear()
        self._lcc_order.clear()
        with QSignalBlocker(self.table):
            for entry in entries:
                self._add_row(entry, checked=entry.tp2_name in checked)
        self._sort_rows()

        self._list_step = None
        self.panel.progress.setRange(0, 1)
        self.panel.progress.setValue(0)
        self._refresh_completer()
        self._refresh_progress()
        self._refresh_footer()
        self.checks_changed.emit()

    def list_failed(self) -> None:
        """Show that the mods could not be listed."""
        self._list_failed = True
        self._list_step = None
        self.panel.progress.setRange(0, 1)
        self._refresh_progress()

    def checked_mods(self) -> list[str]:
        """Checked mods, shown or not, in table order."""
        return [
            tp2_name for tp2_name in self._table_order() if self.checks.is_checked(tp2_name)
        ]

    def shown_mods(self) -> list[str]:
        """Mods the filters keep, in table order."""
        return [
            tp2_name
            for tp2_name in self._table_order()
            if not self.table.isRowHidden(self.table.row_of(tp2_name))
        ]

    def _table_order(self) -> list[str]:
        """Mods as the rows show them, sorted or not."""
        return [self.table.key_at(row) for row in range(self.table.rowCount())]

    def set_checked(self, tp2_names: Iterable[str], checked: bool) -> None:
        """Check or uncheck mods, then notify once."""
        self.checks.set_checked(tp2_names, checked)

    def set_running(self, running: bool) -> None:
        """A running synchronization forbids starting another from a row."""
        self._running = running

    # ========================================
    # RUN EVENTS
    # ========================================

    def start_run(self) -> None:
        """Wait for the run to read LCC and select its mods; previous results stay."""
        self._run_total = 0
        self._started_count = 0
        self._current_tp2 = None
        self._stats = None
        self._failed = False
        self._rules_progress = None
        self._list_step = None
        self.banner.show_notice()
        self.panel.progress.start_busy()
        self._refresh_progress()

    def show_mods(self, entries: list[ModEntry]) -> None:
        """Queue the mods of the run; a mod no longer listed gets its own row."""
        with QSignalBlocker(self.table):
            for entry in entries:
                if entry.tp2_name not in self._rows:
                    self._add_row(entry, checked=False)
                self._rows[entry.tp2_name].queue(entry)
                self._render_row(entry.tp2_name)
        self.checks.refresh()

        self._list_step = None
        self._run_total = len(entries)
        self.panel.progress.start(len(entries))
        self._refresh_progress()
        self._refresh_footer()

    def list_progress(self, step: ListStep, done: int, total: int) -> None:
        """Show the reading done before the mods are listed, counted when its total is known."""
        self._list_step = (step, done, total)
        if total:
            self.panel.progress.setRange(0, total)
            self.panel.progress.setValue(done)
        else:
            self.panel.progress.start_busy()
        self._refresh_progress()

    def mod_started(self, tp2_name: str) -> None:
        self._started_count += 1
        self._current_tp2 = tp2_name
        self._refresh_progress()
        self.table.scroll_to(tp2_name)

    def step_started(self, tp2_name: str, step: SyncStep) -> None:
        self._update_row(tp2_name, step=step, percent=None)

    def step_progress(self, tp2_name: str, percent: int) -> None:
        self._update_row(tp2_name, percent=percent)

    def mod_finished(self, result: ModSyncResult) -> None:
        """Show the result of a mod; the rules pass may send it a second time."""
        row = self._rows.get(result.tp2_name)
        if row is None:
            return

        if row.queued:
            self.panel.progress.advance()
        row.queued = False
        row.result = result
        row.step = None
        row.percent = None
        self._render_row(result.tp2_name)
        self._refresh_footer()

    def rules_progress(self, done: int, total: int) -> None:
        """Follow the rules pass, once every mod is processed."""
        self._rules_progress = (done, total)
        self._current_tp2 = None
        self.panel.progress.setRange(0, max(total, 1))
        self.panel.progress.setValue(done)
        self._refresh_progress()

    def finish_run(self, stats: SyncStats) -> None:
        """Show how the run ended, and sum it up above the table."""
        self._stats = stats
        self._current_tp2 = None
        self.panel.progress.setValue(self.panel.progress.maximum())
        self.banner.show_summary(stats)
        self._refresh_progress()
        self._refresh_footer()

    def fail_run(self) -> None:
        """Show that the run ended on an error, before or while processing the mods."""
        self._failed = True
        self._current_tp2 = None
        for tp2_name, row in self._rows.items():
            if row.queued:
                row.queued = False
                row.step = None
                self._render_row(tp2_name)
        # A run failing while it reads LCC leaves the bar busy
        if self.panel.progress.maximum() == 0:
            self.panel.progress.setRange(0, 1)
        self._refresh_progress()
        self._refresh_footer()

    # ========================================
    # STATE AND TRANSLATION
    # ========================================

    def save_state(self) -> QByteArray:
        """Layout of the columns: order and widths."""
        return self.table.horizontalHeader().saveState()

    def restore_state(self, state: QByteArray) -> None:
        header = self.table.horizontalHeader()
        header.restoreState(state)
        for column in COLUMN_MIN_WIDTHS:
            self._keep_minimum_width(column, 0, header.sectionSize(column))

    def retranslate_ui(self) -> None:
        self.panel.retranslate()
        self.table.horizontalHeaderItem(COL_CHECK).setToolTip(
            tr("mod_sync.column.check_tooltip")
        )
        self.checked_only_button.setText(tr("mod_sync.filter.checked_only"))
        self.games_filter.retranslate_ui()
        self.banner.retranslate_ui()
        self._retranslate_filter()
        for tp2_name in self._rows:
            self._render_row(tp2_name)
        self._refresh_completer()
        self._refresh_progress()
        self._refresh_footer()

    # ========================================
    # ROWS
    # ========================================

    def _add_row(self, entry: ModEntry, checked: bool) -> None:
        """Append the row of a mod, never processed in this session."""
        row = self.table.rowCount()
        self.table.insertRow(row)
        self._rows[entry.tp2_name] = ModRow(entry)
        self._lcc_order.append(entry.tp2_name)

        self.table.setItem(row, COL_CHECK, CheckableRows.check_item(checked))
        self.table.set_key_item(row, entry.tp2_name, QTableWidgetItem())
        for column in range(COL_VERSION, len(COLUMNS)):
            self.table.setItem(row, column, QTableWidgetItem())
        self._render_row(entry.tp2_name)

    def _update_row(
        self, tp2_name: str, step: SyncStep | None = None, percent: int | None = None
    ) -> None:
        row = self._rows.get(tp2_name)
        if row is None:
            return

        if step is not None:
            row.step = step
        row.percent = percent
        if row.step is not None:
            row.mod_percent = max(row.mod_percent, row.step.mod_percent(percent))
        self._render_row(tp2_name)

    def _render_row(self, tp2_name: str) -> None:
        """Write every cell of a row from the state of its mod."""
        mod_row = self._rows[tp2_name]
        entry, result = mod_row.entry, mod_row.result
        language = get_translator().current_language

        with QSignalBlocker(self.table):
            name_item = self.table.item_of(tp2_name, COL_NAME)
            name_item.setText(entry.name_in(language))
            name_item.setIcon(self._pin_icon if entry.pin else QIcon())
            name_item.setToolTip(
                tr("mod_sync.pin.tooltip", reference=entry.pin) if entry.pin else ""
            )
            self.table.item_of(tp2_name, COL_VERSION).setText(
                version_text(entry.version, result)
            )
            self.table.item_of(tp2_name, COL_SOURCE).setText(
                source_text(result.source if result is not None else None)
            )

            status_item = self.table.item_of(tp2_name, COL_STATUS)
            message_item = self.table.item_of(tp2_name, COL_MESSAGE)
            if result is not None:
                color = STATUS_COLORS[result.status]
                apply_status(status_item, status_text(result.status), color)
                message_item.setText(result_message(result))
                message_item.setToolTip(result_tooltip(result))
                message_item.setForeground(QColor(color))
                message_item.setData(ROLE_SYNC_PROGRESS, None)
            elif mod_row.step is not None:
                apply_status(status_item, tr("mod_sync.status.running"), COLOR_TEXT)
                message_item.setText(step_text(mod_row.step, mod_row.percent))
                message_item.setToolTip("")
                message_item.setData(ROLE_SYNC_PROGRESS, mod_row.mod_percent)
            else:
                pending = tr("mod_sync.status.pending") if mod_row.queued else ""
                apply_status(status_item, pending, COLOR_STATUS_NONE)
                message_item.setText("")
                message_item.setToolTip("")
                message_item.setData(ROLE_SYNC_PROGRESS, None)

        self._apply_row_filter(tp2_name, language)

    def _on_checks_changed(self) -> None:
        """A checked-only table follows the checks; the buttons count them either way."""
        if self.checked_only_button.isChecked():
            self._apply_filter()
        else:
            self.checks_changed.emit()

    # ========================================
    # SORT
    # ========================================

    def _on_header_clicked(self, column: int) -> None:
        """Sort ascending, then descending, then back in LCC order."""
        if column in SORTABLE_COLUMNS:
            if column != self._sort_column:
                self._sort_column, self._sort_order = column, Qt.SortOrder.AscendingOrder
            elif self._sort_order == Qt.SortOrder.AscendingOrder:
                self._sort_order = Qt.SortOrder.DescendingOrder
            else:
                self._sort_column = None
            self._sort_rows()
        # The header moves its indicator on any click: it shows the sort again
        self._show_sort_indicator()

    def _sort_rows(self) -> None:
        """Arrange the rows by the sorted column, or in LCC order; filters and checks follow."""
        ordered = list(self._lcc_order)
        if self._sort_column is not None:
            ordered.sort(
                key=self._sort_key(self._sort_column),
                reverse=self._sort_order == Qt.SortOrder.DescendingOrder,
            )

        with QSignalBlocker(self.table):
            self.table.arrange_rows(ordered)
        self._show_sort_indicator()
        self._apply_filter()
        self.checks.refresh()

    def _sort_key(self, column: int) -> Callable[[str], tuple]:
        """Key of a mod in a sorted column, as shown; equal keys keep the LCC order."""
        if column == COL_STATUS:
            return lambda tp2_name: (self._rows[tp2_name].status_rank,)
        return lambda tp2_name: (self.table.item_of(tp2_name, column).text().casefold(),)

    def _show_sort_indicator(self) -> None:
        header = self.table.horizontalHeader()
        header.setSortIndicatorShown(self._sort_column is not None)
        if self._sort_column is not None:
            header.setSortIndicator(self._sort_column, self._sort_order)

    def _keep_minimum_width(self, column: int, _old_width: int, new_width: int) -> None:
        minimum = COLUMN_MIN_WIDTHS.get(column, 0)
        if new_width < minimum:
            self.table.horizontalHeader().resizeSection(column, minimum)

    # ========================================
    # CONTEXT MENU
    # ========================================

    def _show_context_menu(self, position: QPoint) -> None:
        tp2_name = self.table.key_at_pos(position)
        if tp2_name in self._rows:
            self._build_context_menu(tp2_name).exec(QCursor.pos())

    def _build_context_menu(self, tp2_name: str) -> QMenu:
        """Build the actions on a mod; those it cannot use are disabled."""
        mod_row = self._rows[tp2_name]
        entry = mod_row.entry
        homepage = entry.homepage
        definition_path = entry.definition_path
        has_definition = definition_path is not None and definition_path.is_file()
        message = reason_text(mod_row.result) if mod_row.result is not None else ""
        review_links = (
            [finding.link for finding in mod_row.result.review_findings if finding.link]
            if mod_row.result is not None
            else []
        )

        menu = QMenu(self)

        sync_mod = QAction(tr("mod_sync.menu.sync_mod"), menu)
        sync_mod.setEnabled(not self._running)
        sync_mod.triggered.connect(lambda: self.sync_requested.emit([tp2_name]))
        menu.addAction(sync_mod)

        # Only a stored definition can be pinned; the run writes the pin file
        pin_mod = QAction(tr("mod_sync.menu.pin"), menu)
        pin_mod.setEnabled(not self._running and has_definition)
        pin_mod.triggered.connect(lambda: self.pin_requested.emit(entry))
        menu.addAction(pin_mod)

        unpin_mod = QAction(tr("mod_sync.menu.unpin"), menu)
        unpin_mod.setEnabled(not self._running and entry.pin is not None)
        unpin_mod.triggered.connect(lambda: self.unpin_requested.emit(tp2_name))
        menu.addAction(unpin_mod)
        menu.addSeparator()

        open_page = QAction(tr("mod_sync.menu.open_page"), menu)
        open_page.setEnabled(bool(homepage))
        open_page.triggered.connect(lambda: QDesktopServices.openUrl(QUrl(homepage)))
        menu.addAction(open_page)

        open_review_pages = QAction(tr("mod_sync.menu.open_review_pages"), menu)
        open_review_pages.setEnabled(bool(review_links))
        open_review_pages.triggered.connect(lambda: self._open_pages(review_links))
        menu.addAction(open_review_pages)

        open_definition = QAction(tr("mod_sync.menu.open_definition"), menu)
        open_definition.setEnabled(has_definition)
        open_definition.triggered.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(definition_path)))
        )
        menu.addAction(open_definition)

        copy_message = QAction(tr("mod_sync.menu.copy_message"), menu)
        copy_message.setEnabled(bool(message))
        copy_message.triggered.connect(lambda: QGuiApplication.clipboard().setText(message))
        menu.addAction(copy_message)

        return menu

    @staticmethod
    def _open_pages(links: list[str]) -> None:
        for link in links:
            QDesktopServices.openUrl(QUrl(link))

    # ========================================
    # FILTER, SEARCH AND COMPLETION
    # ========================================

    def _retranslate_filter(self) -> None:
        """Fill the filter with translated entries, keeping the current one."""
        self.filter_combo.set_entries(
            (self._filter_label(table_filter), table_filter) for table_filter in FILTER_ENTRIES
        )
        self.search_edit.setPlaceholderText(tr("mod_sync.filter.search_placeholder"))

    @staticmethod
    def _filter_label(table_filter: TableFilter) -> str:
        if isinstance(table_filter, SyncStatus):
            return status_text(table_filter)
        return tr(f"mod_sync.filter.{table_filter.value}")

    def _apply_filter(self) -> None:
        """Show the rows the filters keep, hide the others."""
        language = get_translator().current_language
        for tp2_name in self._rows:
            self._apply_row_filter(tp2_name, language)
        self.checks_changed.emit()

    def _apply_row_filter(self, tp2_name: str, language: str) -> None:
        mod_row = self._rows[tp2_name]
        table_filter = self.filter_combo.currentData() or RowFilter.ALL
        shown = (
            mod_row.matches(table_filter)
            and mod_row.matches_search(self.search_edit.text(), language)
            and mod_row.matches_games(self.games_filter.selected_keys())
            and (not self.checked_only_button.isChecked() or self.checks.is_checked(tp2_name))
        )
        self.table.setRowHidden(self.table.row_of(tp2_name), not shown)

    def _show_filter(self, filter_value: str) -> None:
        """Filter the table on the mods counted by a footer link."""
        for index in range(self.filter_combo.count()):
            if self.filter_combo.itemData(index).value == filter_value:
                self.filter_combo.setCurrentIndex(index)
                return

    def _create_completer(self) -> None:
        """Suggest the mods by name or tp2 as the search is typed."""
        self._completion_model = QStringListModel(self)
        self._completer = QCompleter(self._completion_model, self.search_edit)
        self._completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self._completer.activated.connect(self._on_completion_chosen)
        self.search_edit.setCompleter(self._completer)

    def _refresh_completer(self) -> None:
        """Offer every listed mod, under its name in the window language."""
        language = get_translator().current_language
        self._completions = {
            f"{row.entry.name_in(language)} ({tp2_name})": tp2_name
            for tp2_name, row in self._rows.items()
        }
        self._completion_model.setStringList(sorted(self._completions, key=str.casefold))

    def _on_completion_chosen(self, completion: str) -> None:
        tp2_name = self._completions.get(completion)
        if tp2_name is not None:
            self._check_and_reveal(tp2_name)

    def _choose_single_shown_mod(self) -> None:
        """Enter in the search chooses the mod it leaves alone, like its suggestion."""
        shown = self.shown_mods()
        if len(shown) == 1:
            self._check_and_reveal(shown[0])

    def _check_and_reveal(self, tp2_name: str) -> None:
        """Check a mod, then show it among all the mods and empty the search for the next one.

        The status and games filters are reset so the mod is shown; the
        completer writes its suggestion in the search once its signal is
        handled, hence the search is emptied afterwards. The rows shown
        again only count in the scroll range once the table is laid out:
        it is laid out before scrolling, which would otherwise stop short.
        """
        self.filter_combo.setCurrentIndex(0)
        self.games_filter.set_selected_keys([])
        self.set_checked([tp2_name], checked=True)

        def reveal() -> None:
            self.search_edit.clear()
            self.table.doItemsLayout()
            self.table.scroll_to(tp2_name, QAbstractItemView.ScrollHint.PositionAtCenter)
            self.checks.make_current(tp2_name)
            self.checks.flash(tp2_name)

        QTimer.singleShot(0, reveal)

    # ========================================
    # PROGRESS AND FOOTER
    # ========================================

    def _refresh_progress(self) -> None:
        """Show the mod in progress, how the run ended, or how many mods are listed."""
        progress = self.panel.progress
        if self._list_failed:
            progress.setFormat(tr("mod_sync.progress.list_failed"))
        elif self._failed:
            progress.setFormat(tr("mod_sync.progress.failed"))
        elif self._stats is not None:
            progress.setFormat(
                tr("mod_sync.stop.stopped")
                if self._stats.stopped
                else tr("mod_sync.progress.done")
            )
        elif self._rules_progress is not None:
            done, total = self._rules_progress
            progress.setFormat(tr("mod_sync.progress.rules", done=done, total=total))
        elif self._current_tp2 is not None:
            entry = self._rows[self._current_tp2].entry
            progress.setFormat(
                tr(
                    "mod_sync.progress.mod",
                    current=self._started_count,
                    total=self._run_total,
                    name=entry.name_in(get_translator().current_language),
                )
            )
        elif self._list_step is not None:
            step, done, total = self._list_step
            progress.setFormat(tr(f"mod_sync.listing.{step.value}", done=done, total=total))
        elif self._run_total:
            progress.setFormat(tr("mod_sync.progress.selected", total=self._run_total))
        elif self._rows and progress.maximum() != 0:
            progress.setFormat(tr("mod_sync.progress.listed", total=len(self._rows)))
        else:
            progress.setFormat(tr("mod_sync.progress.loading"))

    def _refresh_footer(self) -> None:
        """Count the results of the session by filter, as links to it."""
        counters = []
        for table_filter, color in COUNTER_COLORS.items():
            count = sum(1 for row in self._rows.values() if row.matches(table_filter))
            if count:
                text = html.escape(tr(f"mod_sync.summary.{table_filter.value}", count=count))
                counters.append(
                    f'<a href="{table_filter.value}" '
                    f'style="color: {color}; text-decoration: none;">{text}</a>'
                )
        self._counters_label.setText(" · ".join(counters))
