from __future__ import annotations

import html
import logging

from PySide6.QtCore import QEvent, QSignalBlocker, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QAbstractItemView, QDialog, QMenu, QToolTip

from constants import (
    BUTTON_ICON_MOVE_AFTER,
    BUTTON_ICON_MOVE_BEFORE,
    BUTTON_ICON_MOVE_BOTTOM,
    BUTTON_ICON_MOVE_DOWN,
    BUTTON_ICON_MOVE_TOP,
    BUTTON_ICON_MOVE_UP,
)
from core.ComponentReference import ComponentReference
from core.models.PauseEntry import PAUSE_PREFIX, PauseEntry
from core.OrderConflict import group_order_conflicts
from core.OrderIgnores import OrderIgnores
from core.OrderPlacement import OrderPlacement
from core.OrderSelection import OrderSelection, SelectionMove
from core.TranslationManager import tr
from ui.ButtonIcons import button_icon
from ui.pages.install_order.DraggableTable import COL_HANDLE, DraggableTableWidget, RowCells
from ui.pages.install_order.PauseDescriptionDialog import PauseDescriptionDialog
from ui.pages.install_order.ViolationTexts import ViolationTexts

logger = logging.getLogger(__name__)

# Icon and translation key of each move, in menu and button order
MOVE_ACTIONS: tuple[tuple[SelectionMove, str, str], ...] = (
    (SelectionMove.TOP, BUTTON_ICON_MOVE_TOP, "page.order.move.top"),
    (SelectionMove.UP, BUTTON_ICON_MOVE_UP, "page.order.move.up"),
    (SelectionMove.DOWN, BUTTON_ICON_MOVE_DOWN, "page.order.move.down"),
    (SelectionMove.BOTTOM, BUTTON_ICON_MOVE_BOTTOM, "page.order.move.bottom"),
    (SelectionMove.BEFORE, BUTTON_ICON_MOVE_BEFORE, "page.order.move.before"),
    (SelectionMove.AFTER, BUTTON_ICON_MOVE_AFTER, "page.order.move.after"),
)


class OrderTableWidget(DraggableTableWidget):
    """Ordered table of a sequence: pauses, moves and ignored violations of its rows.

    The tooltip of a row lists each conflict not ignored on one line: rule type,
    then the identifiers of the other components with their row number.

    Signals:
        violationIgnored(): The violations ignored by the user changed
        moveRequested(SelectionMove): A move of the selected rows was chosen from the menu
    """

    violationIgnored = Signal()
    moveRequested = Signal(object)

    def __init__(self, rule_manager, ignores: OrderIgnores, row_cells: RowCells, **kwargs):
        super().__init__(row_cells, numbered=True, **kwargs)
        self._rule_manager = rule_manager
        self._ignores = ignores

    # ========================================
    # Pauses
    # ========================================

    def insert_pause(self, row: int) -> None:
        """Ask for a description, then insert a pause at this row, selected and shown."""
        pause = self._ask_pause()
        if pause is None:
            return

        with QSignalBlocker(self):
            self.insert_reference(row, pause)
            self.clearSelection()
            self.selectRow(row)
            self.scrollTo(
                self.model().index(row, self.reference_column),
                QAbstractItemView.ScrollHint.PositionAtCenter,
            )
            self.setFocus()

        self.orderChanged.emit([pause])

    def _edit_pause(self, row: int, reference: ComponentReference) -> None:
        _, description = PauseEntry.parse(reference.comp_key)
        pause = self._ask_pause(description, "edit")
        if pause is None:
            return

        with QSignalBlocker(self):
            self.removeRow(row)
            self.insert_reference(row, pause)

        self.orderChanged.emit([reference, pause])

    def _remove_pause(self, row: int, reference: ComponentReference) -> None:
        with QSignalBlocker(self):
            self.removeRow(row)
        self.orderChanged.emit([reference])

    def _ask_pause(self, description: str = "", mode: str = "add") -> ComponentReference | None:
        """New pause with the description typed by the user, or None if cancelled."""
        dialog = PauseDescriptionDialog(self, description, mode)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return ComponentReference.from_string(str(PauseEntry(dialog.get_description())))

    # ========================================
    # Drops and context menu
    # ========================================

    def _on_rows_dropped(self, references: list[ComponentReference]) -> None:
        """A dropped component shows its violations again."""
        for reference in references:
            self._ignores.clear(reference)

    def contextMenuEvent(self, event):
        item = self.itemAt(event.pos())
        if not item:
            return

        row = item.row()
        reference = self.reference_at(row)
        if reference is None:
            return

        menu = QMenu(self)
        if reference.mod_id == PAUSE_PREFIX:
            self._add_action(
                menu, "page.order.edit_pause", lambda: self._edit_pause(row, reference)
            )
            menu.addSeparator()
            self._add_action(
                menu, "page.order.remove_pause", lambda: self._remove_pause(row, reference)
            )
        else:
            self._add_action(
                menu, "page.order.insert_pause_after", lambda: self.insert_pause(row + 1)
            )
            self._add_violation_actions(menu, reference)

        menu.addSeparator()
        self._add_move_actions(menu)
        menu.exec(event.globalPos())

    def _add_action(self, menu: QMenu, key: str, slot) -> None:
        action = QAction(tr(key), self)
        action.triggered.connect(slot)
        menu.addAction(action)

    def _add_violation_actions(self, menu: QMenu, reference: ComponentReference) -> None:
        if not self._rule_manager.get_order_violations(reference):
            return

        menu.addSeparator()
        if self._ignores.is_ignored(reference):
            self._add_action(
                menu,
                "page.order.restore_violations",
                lambda: self._restore_violations(reference),
            )
        else:
            self._add_action(
                menu, "page.order.ignore_violations", lambda: self._ignore_violations(reference)
            )

    def _add_move_actions(self, menu: QMenu) -> None:
        """Add the moves of the selection, disabled when they would change nothing."""
        selection = OrderSelection.of(list(range(self.rowCount())), self.selected_rows())
        for move, icon, key in MOVE_ACTIONS:
            action = QAction(button_icon(icon), tr(key), self)
            action.setEnabled(selection.can_apply(move))
            action.triggered.connect(lambda _checked=False, m=move: self.moveRequested.emit(m))
            menu.addAction(action)

    def _ignore_violations(self, reference: ComponentReference) -> None:
        if self._ignores.ignore_all(reference):
            self.violationIgnored.emit()

    def _restore_violations(self, reference: ComponentReference) -> None:
        self._ignores.clear(reference)
        self.violationIgnored.emit()

    # ========================================
    # Tooltip
    # ========================================

    def viewportEvent(self, event) -> bool:
        """Intercept tooltip events to calculate on-demand."""
        if event.type() == QEvent.Type.ToolTip:
            return self._handle_tooltip_event(event)
        return super().viewportEvent(event)

    def _handle_tooltip_event(self, event) -> bool:
        """Calculate and show tooltip only when needed."""
        item = self.itemAt(event.pos())
        if not item:
            QToolTip.hideText()
            return True

        # The handle shows how to drag the row
        if item.column() == COL_HANDLE:
            return super().viewportEvent(event)

        reference = self.reference_at(item.row())
        conflicts = (
            group_order_conflicts(
                [reference], self._rule_manager.get_order_violations, self._ignores.ignored
            )
            if reference
            else []
        )
        if not conflicts:
            QToolTip.hideText()
            return True

        placement = OrderPlacement(self.references())
        # One line per conflict, never wrapped: the tooltip widens instead
        lines = [
            f'<p style="white-space: pre;">'
            f"{html.escape(ViolationTexts.compact_summary(conflict, placement))}</p>"
            for conflict in conflicts
        ]
        QToolTip.showText(event.globalPos(), "".join(lines), self)
        return True
