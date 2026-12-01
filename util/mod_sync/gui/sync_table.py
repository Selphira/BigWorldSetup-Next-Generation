"""Table of the synchronization window: one row per selected mod, updated as the run goes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import html

from PySide6.QtCore import QByteArray, QPoint, Qt, QUrl
from PySide6.QtGui import QAction, QColor, QCursor, QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QSplitter,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from constants import (
    COLOR_ACCENT_FOCUS,
    COLOR_ERROR,
    COLOR_INFO,
    COLOR_STATUS_NONE,
    COLOR_STATUS_PARTIAL,
    COLOR_SUCCESS,
    COLOR_TEXT,
    COLOR_WARNING,
    MOD_SYNC_DETAILS_SPLITTER_SIZES,
    MOD_SYNC_NAME_COLUMN_WIDTH,
    MOD_SYNC_SOURCE_COLUMN_WIDTH,
    MOD_SYNC_STATUS_COLUMN_WIDTH,
    MOD_SYNC_VERSION_COLUMN_WIDTH,
    ROLE_SYNC_PROGRESS,
    SPACING_SMALL,
)
from core.TranslationManager import get_translator, tr
from ui.widgets.KeyedTableWidget import KeyedTableWidget
from ui.widgets.TableItems import apply_status
from ui.widgets.TaskTablePanel import ColumnSpec, TaskTablePanel
from util.mod_sync.gui.mod_details_panel import ModDetailsPanel
from util.mod_sync.gui.result_texts import (
    provider_text,
    reason_text,
    result_message,
    source_text,
    status_text,
    step_text,
    version_text,
)
from util.mod_sync.gui.sync_progress_delegate import SyncProgressDelegate
from util.mod_sync.models.source_check import ConsultationOutcome
from util.mod_sync.models.sync_progress import ModEntry, SyncStep
from util.mod_sync.models.sync_result import ModSyncResult, SyncStats, SyncStatus

COL_NAME = 0
COL_VERSION = 1
COL_SOURCE = 2
COL_STATUS = 3
COL_MESSAGE = 4

INTERACTIVE = QHeaderView.ResizeMode.Interactive
COLUMNS = (
    ColumnSpec("mod_sync.column.name", INTERACTIVE, MOD_SYNC_NAME_COLUMN_WIDTH),
    ColumnSpec("mod_sync.column.version", INTERACTIVE, MOD_SYNC_VERSION_COLUMN_WIDTH),
    ColumnSpec("mod_sync.column.source", INTERACTIVE, MOD_SYNC_SOURCE_COLUMN_WIDTH),
    ColumnSpec("mod_sync.column.status", INTERACTIVE, MOD_SYNC_STATUS_COLUMN_WIDTH),
    ColumnSpec("mod_sync.column.message", QHeaderView.ResizeMode.Stretch),
)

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
    ACTIVE = "active"  # waiting or in progress
    REVIEW = "review"  # results with findings to review
    NEW_VERSIONS = "new_versions"  # definitions written with a new version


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
    """What a row shows of a mod: its step while processed, then its result.

    Attributes:
        entry: Mod of the row
        step: Step in progress, None while pending or once processed
        percent: Progress of the step, None when it reports none
        mod_percent: Share of the mod processed; it never goes back when a
            step is entered again, for the next archive of the mod
        result: Result of the mod, once processed
    """

    entry: ModEntry
    step: SyncStep | None = None
    percent: int | None = None
    mod_percent: int = 0
    result: ModSyncResult | None = None

    def matches(self, table_filter: TableFilter) -> bool:
        """Whether the mod belongs to the rows a filter entry keeps."""
        if table_filter is RowFilter.ALL:
            return True
        if table_filter is RowFilter.ACTIVE:
            return self.result is None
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


class SyncTable(QWidget):
    """Selected mods of a run, the overall progress and the counters of their results.

    Rows are listed as soon as the run selects its mods, in processing order,
    then follow each mod. Every text is rebuilt from the row states, so a
    language change translates the table at once. The filter and the search
    hide the other rows as the run goes; they are kept from a run to the next.
    The selected mod is detailed below the table, and a row offers to open
    the page of its mod or to copy its message.
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._rows: dict[str, ModRow] = {}
        self._started_count = 0
        self._current_tp2: str | None = None
        self._stats: SyncStats | None = None
        self._failed = False

        self.table = KeyedTableWidget(COL_NAME)
        # Rows stay in processing order: they change while the run goes on
        self.table.setSortingEnabled(False)
        self.table.setItemDelegateForColumn(COL_MESSAGE, SyncProgressDelegate(self.table))
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.itemSelectionChanged.connect(self._show_selected_details)
        self.panel = TaskTablePanel(
            self.table,
            "mod_sync.table.title",
            COLUMNS,
            filter_label_key="mod_sync.filter.label",
        )
        self.filter_combo = self.panel.filter
        self.search_edit = QLineEdit()
        self.search_edit.setClearButtonEnabled(True)
        self.panel.add_header_widgets(self.search_edit)
        self._retranslate_filter()
        self.filter_combo.currentIndexChanged.connect(self._apply_filter)
        self.search_edit.textChanged.connect(self._apply_filter)

        self._counters_label = QLabel()
        self._counters_label.setTextFormat(Qt.TextFormat.RichText)
        self._counters_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse
        )
        self._counters_label.linkActivated.connect(self._show_filter)
        self._report_label = QLabel()
        self._report_label.setWordWrap(True)

        self.details_panel = ModDetailsPanel()
        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self.panel)
        self.splitter.addWidget(self.details_panel)
        self.splitter.setSizes(list(MOD_SYNC_DETAILS_SPLITTER_SIZES))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING_SMALL)
        layout.addWidget(self.splitter, 1)
        layout.addWidget(self._counters_label)
        layout.addWidget(self._report_label)

    # ========================================
    # RUN EVENTS
    # ========================================

    def start_run(self) -> None:
        """Empty the table while the run reads LCC and selects its mods."""
        self.table.clear_rows()
        self._rows.clear()
        self._started_count = 0
        self._current_tp2 = None
        self._stats = None
        self._failed = False
        self.details_panel.show_mod(None)
        self.panel.progress.start_busy()
        self._refresh_progress()
        self._refresh_footer()

    def show_mods(self, entries: list[ModEntry]) -> None:
        """List the mods of the run, waiting to be processed."""
        self.table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            self._rows[entry.tp2_name] = ModRow(entry)
            self.table.set_key_item(row, entry.tp2_name, QTableWidgetItem())
            for column in range(COL_VERSION, len(COLUMNS)):
                self.table.setItem(row, column, QTableWidgetItem())
            self._render_row(entry.tp2_name)

        self.panel.progress.start(len(entries))
        self._refresh_progress()
        self._refresh_footer()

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

        if row.result is None:
            self.panel.progress.advance()
        row.result = result
        row.step = None
        row.percent = None
        self._render_row(result.tp2_name)
        self._refresh_footer()
        if result.tp2_name == self._selected_tp2():
            self._show_selected_details()

    def finish_run(self, stats: SyncStats) -> None:
        """Show the end of the run and its summary."""
        self._stats = stats
        self._current_tp2 = None
        self.panel.progress.setValue(self.panel.progress.maximum())
        self._refresh_progress()
        self._refresh_footer()

    def fail_run(self) -> None:
        """Show that the run ended on an error, before or while processing the mods."""
        self._failed = True
        self._current_tp2 = None
        # A run failing while it reads LCC leaves the bar busy
        if self.panel.progress.maximum() == 0:
            self.panel.progress.setRange(0, 1)
        self._refresh_progress()

    # ========================================
    # STATE AND TRANSLATION
    # ========================================

    def save_state(self) -> QByteArray:
        """Layout of the columns: order and widths."""
        return self.table.horizontalHeader().saveState()

    def restore_state(self, state: QByteArray) -> None:
        self.table.horizontalHeader().restoreState(state)

    def save_splitter_state(self) -> QByteArray:
        """Heights of the table and of the details below it."""
        return self.splitter.saveState()

    def restore_splitter_state(self, state: QByteArray) -> None:
        self.splitter.restoreState(state)

    def retranslate_ui(self) -> None:
        self.panel.retranslate()
        self._retranslate_filter()
        for tp2_name in self._rows:
            self._render_row(tp2_name)
        self._refresh_progress()
        self._refresh_footer()
        self._show_selected_details()

    # ========================================
    # ROWS
    # ========================================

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

        self.table.item_of(tp2_name, COL_NAME).setText(entry.name_in(language))
        self.table.item_of(tp2_name, COL_VERSION).setText(version_text(entry.version, result))
        self.table.item_of(tp2_name, COL_SOURCE).setText(
            source_text(result.source if result is not None else None)
        )

        status_item = self.table.item_of(tp2_name, COL_STATUS)
        message_item = self.table.item_of(tp2_name, COL_MESSAGE)
        if result is not None:
            color = STATUS_COLORS[result.status]
            apply_status(status_item, status_text(result.status), color)
            message_item.setText(result_message(result))
            message_item.setForeground(QColor(color))
            message_item.setData(ROLE_SYNC_PROGRESS, None)
        elif mod_row.step is not None:
            apply_status(status_item, tr("mod_sync.status.running"), COLOR_TEXT)
            message_item.setText(step_text(mod_row.step, mod_row.percent))
            message_item.setData(ROLE_SYNC_PROGRESS, mod_row.mod_percent)
        else:
            apply_status(status_item, tr("mod_sync.status.pending"), COLOR_STATUS_NONE)
            message_item.setText("")
            message_item.setData(ROLE_SYNC_PROGRESS, None)

        self._apply_row_filter(tp2_name, language)

    # ========================================
    # SELECTED MOD
    # ========================================

    def _selected_tp2(self) -> str | None:
        rows = self.table.selectionModel().selectedRows()
        return self.table.key_at(rows[0].row()) if rows else None

    def _show_selected_details(self) -> None:
        """Detail the selected mod; its step is left to its row, so a step changes nothing."""
        mod_row = self._rows.get(self._selected_tp2() or "")
        if mod_row is None:
            self.details_panel.show_mod(None)
            return

        self.details_panel.show_mod(mod_row.entry, mod_row.result)

    def _show_context_menu(self, position: QPoint) -> None:
        tp2_name = self.table.key_at_pos(position)
        if tp2_name in self._rows:
            self._build_context_menu(tp2_name).exec(QCursor.pos())

    def _build_context_menu(self, tp2_name: str) -> QMenu:
        """Build the actions on a mod; those it cannot use are disabled."""
        mod_row = self._rows[tp2_name]
        homepage = mod_row.entry.homepage
        message = reason_text(mod_row.result) if mod_row.result is not None else ""

        menu = QMenu(self)

        open_page = QAction(tr("mod_sync.menu.open_page"), menu)
        open_page.setEnabled(bool(homepage))
        open_page.triggered.connect(lambda: QDesktopServices.openUrl(QUrl(homepage)))
        menu.addAction(open_page)

        copy_message = QAction(tr("mod_sync.menu.copy_message"), menu)
        copy_message.setEnabled(bool(message))
        copy_message.triggered.connect(lambda: QGuiApplication.clipboard().setText(message))
        menu.addAction(copy_message)

        return menu

    # ========================================
    # FILTER AND SEARCH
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
        """Show the rows the filter and the search keep, hide the others."""
        language = get_translator().current_language
        for tp2_name in self._rows:
            self._apply_row_filter(tp2_name, language)

    def _apply_row_filter(self, tp2_name: str, language: str) -> None:
        mod_row = self._rows[tp2_name]
        table_filter = self.filter_combo.currentData() or RowFilter.ALL
        shown = mod_row.matches(table_filter) and mod_row.matches_search(
            self.search_edit.text(), language
        )
        self.table.setRowHidden(self.table.row_of(tp2_name), not shown)

    def _show_filter(self, filter_value: str) -> None:
        """Filter the table on the mods counted by a footer link."""
        for index in range(self.filter_combo.count()):
            if self.filter_combo.itemData(index).value == filter_value:
                self.filter_combo.setCurrentIndex(index)
                return

    # ========================================
    # PROGRESS AND FOOTER
    # ========================================

    def _refresh_progress(self) -> None:
        """Show the mod in progress, or how the run ended."""
        progress = self.panel.progress
        if self._failed:
            progress.setFormat(tr("mod_sync.progress.failed"))
        elif self._stats is not None:
            progress.setFormat(
                tr("mod_sync.stop.stopped")
                if self._stats.stopped
                else tr("mod_sync.progress.done")
            )
        elif self._current_tp2 is not None:
            entry = self._rows[self._current_tp2].entry
            progress.setFormat(
                tr(
                    "mod_sync.progress.mod",
                    current=self._started_count,
                    total=len(self._rows),
                    name=entry.name_in(get_translator().current_language),
                )
            )
        elif self._rows:
            progress.setFormat(tr("mod_sync.progress.selected", total=len(self._rows)))
        else:
            progress.setFormat(tr("mod_sync.progress.loading"))

    def _refresh_footer(self) -> None:
        """Count the results by filter, as links to it, then summarize the ended run."""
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

        report_lines = self._run_report_lines()
        self._report_label.setText("\n".join(report_lines))
        self._report_label.setVisible(bool(report_lines))

    def _run_report_lines(self) -> list[str]:
        """Summary of an ended run: mods selected, source checks, limits and stop."""
        stats = self._stats
        if stats is None:
            return []

        lines = [
            tr(
                "mod_sync.summary.selected",
                selected=stats.selected_mods,
                total=stats.total_lcc_mods,
            )
        ]
        for provider in stats.checked_providers:
            lines.append(
                tr(
                    "mod_sync.summary.source_checks",
                    provider=provider_text(provider),
                    answered=stats.count_checks(provider, ConsultationOutcome.SUCCEEDED),
                    updates=stats.count_updates(provider),
                    deferred=stats.count_checks(provider, ConsultationOutcome.DEFERRED),
                    failed=stats.count_checks(provider, ConsultationOutcome.FAILED),
                )
            )
        if stats.github_rate_limited:
            lines.append(tr("mod_sync.summary.github_rate_limited"))
        if stats.stopped:
            lines.append(tr("mod_sync.stop.rules_not_resolved"))
        return lines
