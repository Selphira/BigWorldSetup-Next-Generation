"""Table of the installation page: every planned operation, in order, with its state."""

from collections.abc import Callable
from enum import Enum
import time

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QMenu,
    QStyle,
    QStyleOptionViewItem,
    QTableWidgetItem,
)

from core.InstallationRows import InstallationRow, RowKind, RowStatus
from core.TranslationManager import tr
from ui.Stylesheet import (
    COLOR_BACKGROUND_ACCENTED,
    COLOR_ERROR,
    COLOR_INFO,
    COLOR_STATUS_COMPLETE,
    COLOR_STATUS_NONE,
    COLOR_WARNING,
)
from ui.widgets.HoverTableWidget import HoverTableWidget

# Refresh of the live duration of the component being installed
INSTALL_TABLE_TICK_MS = 1000


COL_ORDER = 0
COL_MOD = 1
COL_COMPONENT = 2
COL_STATUS = 3
COL_DURATION = 4
COLUMN_COUNT = 5

# Widest duration shown, for a column sized once: a column sized to its contents
# would measure its rows again at each change of a cell, every second while installing
DURATION_WIDTH_SAMPLE = "00:00:00"

STATUS_COLORS: dict[RowStatus, str] = {
    RowStatus.QUEUED: COLOR_STATUS_NONE,
    RowStatus.INSTALLING: COLOR_INFO,
    RowStatus.INSTALLED: COLOR_STATUS_COMPLETE,
    RowStatus.WARNING: COLOR_WARNING,
    RowStatus.FAILED: COLOR_ERROR,
    RowStatus.SKIPPED: COLOR_STATUS_NONE,
    RowStatus.BLOCKED: COLOR_WARNING,
    RowStatus.ALREADY_INSTALLED: COLOR_STATUS_COMPLETE,
    RowStatus.INTERRUPTED: COLOR_ERROR,
    RowStatus.UNINSTALLING: COLOR_INFO,
    RowStatus.PAUSE_PASSED: COLOR_STATUS_NONE,
}

Key = tuple[int, int]


class RowAction(Enum):
    """Actions offered by the context menu of a component row."""

    UNINSTALL = "uninstall"
    IGNORE = "ignore"
    REQUEUE = "requeue"


# Label of each action, in menu order
ROW_ACTION_LABELS: dict[RowAction, str] = {
    RowAction.UNINSTALL: "page.installation.uninstall.action",
    RowAction.IGNORE: "page.installation.queue.ignore",
    RowAction.REQUEUE: "page.installation.queue.requeue",
}


def format_duration(seconds: float | None) -> str:
    """Duration as m:ss, or h:mm:ss beyond an hour; a dash when unknown."""
    if seconds is None:
        return "—"
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


class InstallationTable(HoverTableWidget):
    """Unsortable table of the installation order, following the component being installed.

    The rows come from the journal; the table only adds what the journal cannot
    know yet: when WeiDU reached each component of the running batch, and which
    components are being uninstalled.

    Signals:
        action_requested: (RowAction, sequence, position) chosen in the context menu
        log_requested: (sequence, position) whose WeiDU output should be shown
    """

    action_requested = Signal(object, int, int)
    log_requested = Signal(int, int)

    def __init__(self, can_perform: Callable[[RowAction, int, int], bool], parent=None):
        """
        Args:
            can_perform: Whether an action applies now to the component at (sequence, position)
        """
        super().__init__(parent)
        self._can_perform = can_perform
        self._rows: list[InstallationRow] = []
        self._row_of: dict[Key, int] = {}
        # Start and end (monotonic seconds) of the components reached by the running batch
        self._live: dict[Key, list[float | None]] = {}
        self._uninstalling: set[Key] = set()
        self._current: Key | None = None
        self._follow = True
        self._scrolling = False

        self._setup()

    def _setup(self) -> None:
        self.setSortingEnabled(False)
        self.setColumnCount(COLUMN_COUNT)
        self.setWordWrap(False)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)
        self.itemDoubleClicked.connect(self._on_double_click)
        self.verticalScrollBar().valueChanged.connect(self._on_user_scroll)

        header = self.horizontalHeader()
        header.setSectionsClickable(False)
        header.setSectionResizeMode(COL_ORDER, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(COL_MOD, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(COL_COMPONENT, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(COL_STATUS, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(COL_DURATION, QHeaderView.ResizeMode.Fixed)

        self._tick = QTimer(self)
        self._tick.setInterval(INSTALL_TABLE_TICK_MS)
        self._tick.timeout.connect(self._refresh_live_durations)

    # ========================================
    # Content
    # ========================================

    def set_rows(self, rows: list[InstallationRow]) -> None:
        """Show these rows; with the same structure, only the changed rows are filled again."""
        previous = self._rows
        self._rows = rows
        if [(r.kind, r.key) for r in rows] == [(r.kind, r.key) for r in previous]:
            for index, (row, shown) in enumerate(zip(rows, previous, strict=True)):
                if row != shown:
                    self._fill_row(index)
            return

        self._scrolling = True
        try:
            self._fit_columns()
            self.clearSpans()
            self.setRowCount(len(rows))
            self._row_of = {row.key: index for index, row in enumerate(rows)}
            for index in range(len(rows)):
                self._fill_row(index)
        finally:
            self._scrolling = False

    def retranslate(self) -> None:
        self.setHorizontalHeaderLabels(
            [
                tr("page.installation.table.order"),
                tr("page.installation.table.mod"),
                tr("page.installation.table.component"),
                tr("page.installation.table.status"),
                tr("page.installation.table.duration"),
            ]
        )
        self._fit_columns()
        for index in range(len(self._rows)):
            self._fill_row(index)

    # ========================================
    # Live state
    # ========================================

    def component_started(self, key: Key) -> None:
        """WeiDU reached this component: the previous one of the batch is over."""
        now = time.monotonic()
        for start_end in self._live.values():
            if start_end[1] is None:
                start_end[1] = now
        self._live[key] = [now, None]
        self._current = key
        self._follow = True
        if not self._tick.isActive():
            self._tick.start()
        for live_key in self._live:
            self._fill_key(live_key)
        self._scroll_to_current()

    def batch_finished(self) -> None:
        """The batch results are recorded: durations now come from the journal."""
        keys = list(self._live)
        self._live.clear()
        self._current = None
        self._tick.stop()
        for key in keys:
            self._fill_key(key)

    def set_uninstalling(self, keys: list[Key]) -> None:
        """Show these components as being uninstalled, until set_rows refreshes them."""
        self._uninstalling = set(keys)
        for key in keys:
            self._fill_key(key)

    def clear_uninstalling(self) -> None:
        keys = list(self._uninstalling)
        self._uninstalling.clear()
        for key in keys:
            self._fill_key(key)

    def _refresh_live_durations(self) -> None:
        for key, (_start, end) in self._live.items():
            if end is None:
                self._fill_key(key)

    # ========================================
    # Rendering
    # ========================================

    def _fill_key(self, key: Key) -> None:
        index = self._row_of.get(key)
        if index is not None:
            self._fill_row(index)

    def _fill_row(self, index: int) -> None:
        row = self._rows[index]
        if row.kind == RowKind.SEQUENCE:
            self._fill_sequence(index, row)
            return

        status, duration = self._displayed_state(row)
        bold = row.key == self._current

        self._set_cell(
            index, COL_ORDER, str(row.position + 1), bold, align=Qt.AlignmentFlag.AlignCenter
        )
        if row.kind == RowKind.PAUSE:
            label = tr("page.installation.table.pause", description=row.title or "—")
            self._set_cell(index, COL_MOD, label, bold, italic=True)
            self._set_span(index, COL_MOD, 2)
        else:
            self._set_cell(index, COL_MOD, row.title, bold)
            self._set_cell(index, COL_COMPONENT, row.detail, bold)

        status_item = self._set_cell(
            index, COL_STATUS, tr(f"page.installation.row_status.{status.value}"), bold
        )
        status_item.setForeground(QColor(STATUS_COLORS[status]))
        self._set_cell(
            index,
            COL_DURATION,
            "" if row.kind == RowKind.PAUSE else format_duration(duration),
            bold,
            align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
        )

        tooltip = self._tooltip(row)
        for column in range(COLUMN_COUNT):
            item = self.item(index, column)
            if item:
                item.setToolTip(tooltip)

    def _fill_sequence(self, index: int, row: InstallationRow) -> None:
        text = tr(
            "page.installation.table.sequence",
            number=row.sequence + 1,
            name=row.title,
            folder=row.detail,
        )
        item = self._set_cell(index, COL_ORDER, text, bold=True)
        item.setBackground(QColor(COLOR_BACKGROUND_ACCENTED))
        self._set_span(index, COL_ORDER, COLUMN_COUNT)

    def _displayed_state(self, row: InstallationRow) -> tuple[RowStatus, float | None]:
        """Status and duration, completed by what the running batch already showed."""
        if row.key in self._uninstalling:
            return RowStatus.UNINSTALLING, None
        live = self._live.get(row.key)
        if live is not None:
            # Reached by WeiDU: the journal may not even record the launch yet,
            # as the first component of a batch is announced before it.
            start, end = live
            return RowStatus.INSTALLING, (end or time.monotonic()) - start
        if row.status == RowStatus.INSTALLING:
            # Launched in the batch, but WeiDU has not reached it yet
            return RowStatus.QUEUED, None
        return row.status, row.duration

    @staticmethod
    def _tooltip(row: InstallationRow) -> str:
        lines = list(row.messages)
        if row.attempts > 1:
            lines.append(tr("page.installation.table.attempts", count=row.attempts))
        return "\n".join(lines)

    def _set_cell(
        self,
        row: int,
        column: int,
        text: str,
        bold: bool = False,
        italic: bool = False,
        align: Qt.AlignmentFlag | None = None,
    ) -> QTableWidgetItem:
        item = self.item(row, column)
        if item is None:
            item = QTableWidgetItem()
            self.setItem(row, column, item)
        item.setText(text)
        font = item.font()
        if font.bold() != bold or font.italic() != italic:
            font.setBold(bold)
            font.setItalic(italic)
            item.setFont(font)
        if align is not None:
            item.setTextAlignment(align)
        return item

    def _fit_columns(self) -> None:
        """Size the order, status and duration columns for the widest text they can show."""
        widest_texts = {
            COL_ORDER: [str(len(self._rows))],
            COL_STATUS: [
                tr(f"page.installation.row_status.{status.value}") for status in RowStatus
            ],
            COL_DURATION: [DURATION_WIDTH_SAMPLE],
        }
        header = self.horizontalHeader()
        for column, texts in widest_texts.items():
            width = max(self._bold_cell_width(text) for text in texts)
            self.setColumnWidth(column, max(width, header.sectionSizeHint(column)))

    def _bold_cell_width(self, text: str) -> int:
        """Width of a cell showing this text in bold, as the current row, padding included."""
        option = QStyleOptionViewItem()
        self.initViewItemOption(option)
        font = QFont(option.font)
        font.setBold(True)
        option.font = font
        option.fontMetrics = QFontMetrics(font)
        option.text = text
        option.features |= QStyleOptionViewItem.ViewItemFeature.HasDisplay
        size = self.style().sizeFromContents(
            QStyle.ContentsType.CT_ItemViewItem, option, QSize(), self
        )
        return size.width()

    def _set_span(self, row: int, column: int, column_count: int) -> None:
        if self.columnSpan(row, column) != column_count:
            self.setSpan(row, column, 1, column_count)

    # ========================================
    # Following and interactions
    # ========================================

    def _scroll_to_current(self) -> None:
        index = self._row_of.get(self._current) if self._current else None
        if index is None or not self._follow:
            return
        self._scrolling = True
        try:
            self.scrollToItem(
                self.item(index, COL_ORDER), QAbstractItemView.ScrollHint.PositionAtCenter
            )
        finally:
            self._scrolling = False

    def _on_user_scroll(self, _value: int) -> None:
        """Stop following once the user scrolls; the next component resumes it."""
        if not self._scrolling:
            self._follow = False

    def _key_at(self, index: int) -> Key | None:
        if not 0 <= index < len(self._rows):
            return None
        row = self._rows[index]
        return row.key if row.kind == RowKind.COMPONENT else None

    def _on_double_click(self, item: QTableWidgetItem) -> None:
        key = self._key_at(item.row())
        if key:
            self.log_requested.emit(*key)

    def _show_context_menu(self, position: QPoint) -> None:
        key = self._key_at(self.rowAt(position.y()))
        if key is None:
            return
        menu = QMenu(self)
        for row_action, label in ROW_ACTION_LABELS.items():
            action = menu.addAction(tr(label))
            action.setData(row_action.value)
            action.setEnabled(self._can_perform(row_action, *key))
        chosen = menu.exec(self.viewport().mapToGlobal(position))
        if chosen is not None:
            self.action_requested.emit(RowAction(chosen.data()), *key)
