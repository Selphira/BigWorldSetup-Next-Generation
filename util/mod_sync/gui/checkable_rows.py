"""Rows of a keyed table checked by a click, shown with the selection look."""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import (
    QEvent,
    QItemSelection,
    QItemSelectionModel,
    QObject,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QKeyEvent, QKeySequence, QMouseEvent
from PySide6.QtWidgets import QAbstractItemView, QTableWidgetItem

from ui.widgets.KeyedTableWidget import KeyedTableWidget

# A mod chosen in the search blinks: number of look changes and their interval
MOD_SYNC_FLASH_TOGGLES = 6
MOD_SYNC_FLASH_INTERVAL_MS = 150


SelectionFlag = QItemSelectionModel.SelectionFlag


class CheckableRows(QObject):
    """Check state of the rows of a table, toggled with the mouse or the keyboard.

    The check boxes of one column hold the state; the selection of the table
    only mirrors it, so the checked rows take the selection look. The table
    receives no click of its own: a click toggles its row, Shift+click sets
    the rows shown between the last clicked one and this one to the state
    of this one, Space toggles the current row, and Ctrl+A or a click on the
    header of the check column checks the rows shown, or unchecks them once
    all are checked.

    Signals:
        changed: Rows were checked or unchecked
    """

    changed = Signal()

    def __init__(self, table: KeyedTableWidget, check_column: int):
        super().__init__(table)
        self._table = table
        self._check_column = check_column
        self._anchor_key: str | None = None
        self._flash_key: str | None = None
        self._flash_left = 0
        self._flash_timer = QTimer(self)
        self._flash_timer.setInterval(MOD_SYNC_FLASH_INTERVAL_MS)
        self._flash_timer.timeout.connect(self._flash_step)

        table.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        # Kept to recognize its events without asking the table, which may be going away
        self._viewport = table.viewport()
        self._viewport.installEventFilter(self)
        table.installEventFilter(self)
        table.horizontalHeader().sectionClicked.connect(self._on_header_clicked)

    # ========================================
    # PUBLIC API
    # ========================================

    @staticmethod
    def check_item(checked: bool) -> QTableWidgetItem:
        """Item of the check column for a new row; only this object changes its state."""
        item = QTableWidgetItem()
        # Selectable so that it takes the selection look of its checked row
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        return item

    def is_checked(self, key: str) -> bool:
        item = self._table.item_of(key, self._check_column)
        return item is not None and item.checkState() == Qt.CheckState.Checked

    def set_checked(self, keys: Iterable[str], checked: bool) -> None:
        """Check or uncheck rows, then notify once."""
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for key in keys:
            item = self._table.item_of(key, self._check_column)
            if item is not None:
                item.setCheckState(state)
        self.refresh()
        self.changed.emit()

    def refresh(self) -> None:
        """Select exactly the checked rows, after rows were added or removed."""
        model = self._table.model()
        last_column = self._table.columnCount() - 1
        selection = QItemSelection()
        for row in range(self._table.rowCount()):
            item = self._table.item(row, self._check_column)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                selection.select(model.index(row, 0), model.index(row, last_column))
        self._table.selectionModel().select(selection, SelectionFlag.ClearAndSelect)

    def make_current(self, key: str) -> None:
        """Make a row the one Space toggles and a Shift+click starts from."""
        row = self._table.row_of(key)
        if row is not None:
            self._table.setCurrentCell(row, self._check_column, SelectionFlag.NoUpdate)
            self._anchor_key = key

    def flash(self, key: str) -> None:
        """Blink a row briefly to draw the eye to it, ending with its check look."""
        self._flash_key = key
        self._flash_left = MOD_SYNC_FLASH_TOGGLES
        self._flash_timer.start()

    # ========================================
    # MOUSE AND KEYBOARD
    # ========================================

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._viewport and isinstance(event, QMouseEvent):
            return self._handle_mouse(event)
        if watched is self._table and isinstance(event, QKeyEvent):
            return self._handle_key(event)
        return super().eventFilter(watched, event)

    def _handle_mouse(self, event: QMouseEvent) -> bool:
        """Toggle on a left press; the table never sees a click, which would change its selection."""
        clicks = (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonRelease,
            QEvent.Type.MouseButtonDblClick,
        )
        if event.type() not in clicks:
            return False
        if (
            event.type() != QEvent.Type.MouseButtonPress
            or event.button() != Qt.MouseButton.LeftButton
        ):
            return True

        row = self._table.rowAt(int(event.position().y()))
        key = self._table.key_at(row) if row >= 0 else None
        if key is None:
            return True

        self._table.setFocus()
        self._table.setCurrentCell(row, self._check_column, SelectionFlag.NoUpdate)
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if shift and self._anchor_key is not None:
            self.set_checked(
                self._keys_between(self._anchor_key, key), not self.is_checked(key)
            )
        else:
            self.set_checked([key], not self.is_checked(key))
        self._anchor_key = key
        return True

    def _handle_key(self, event: QKeyEvent) -> bool:
        if event.type() != QEvent.Type.KeyPress:
            return False

        if event.key() == Qt.Key.Key_Space:
            key = self._table.key_at(self._table.currentRow())
            if key is not None:
                self.set_checked([key], not self.is_checked(key))
                self._anchor_key = key
            return True
        if event.matches(QKeySequence.StandardKey.SelectAll):
            self._toggle_shown()
            return True
        return False

    def _on_header_clicked(self, column: int) -> None:
        if column == self._check_column:
            self._toggle_shown()

    # ========================================
    # HELPERS
    # ========================================

    def _shown_keys(self) -> list[str]:
        return [
            key
            for row in range(self._table.rowCount())
            if not self._table.isRowHidden(row) and (key := self._table.key_at(row)) is not None
        ]

    def _keys_between(self, first_key: str, last_key: str) -> list[str]:
        """Rows shown from one key to another, both included, whatever their order."""
        rows = sorted((self._table.row_of(first_key), self._table.row_of(last_key)))
        return [
            key
            for row in range(rows[0], rows[1] + 1)
            if not self._table.isRowHidden(row) and (key := self._table.key_at(row)) is not None
        ]

    def _toggle_shown(self) -> None:
        """Check the rows shown, or uncheck them once all are checked."""
        shown = self._shown_keys()
        self.set_checked(shown, not all(self.is_checked(key) for key in shown))

    def _flash_step(self) -> None:
        """Alternate the selection look of the flashed row; the last step restores it."""
        self._flash_left -= 1
        row = self._table.row_of(self._flash_key) if self._flash_key else None
        if row is None or self._flash_left <= 0:
            self._flash_timer.stop()
            self.refresh()
            return

        flag = SelectionFlag.Select if self._flash_left % 2 == 0 else SelectionFlag.Deselect
        self._table.selectionModel().select(
            self._table.model().index(row, 0), flag | SelectionFlag.Rows
        )
