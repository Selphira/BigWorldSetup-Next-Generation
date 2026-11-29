from __future__ import annotations

import html
import logging

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import (
    QToolTip,
)

from core.OrderConflict import group_order_conflicts
from core.OrderPlacement import OrderPlacement
from ui.pages.install_order.DraggableTable import COL_HANDLE, DraggableTableWidget
from ui.pages.install_order.ViolationTexts import ViolationTexts

logger = logging.getLogger(__name__)


class OrderTableWidget(DraggableTableWidget):
    """Table with lazy tooltip calculation for order violations.

    The tooltip of a row lists each conflict on one line: rule type, then the
    identifiers of the other components with their row number.
    """

    def __init__(self, rule_manager, mod_manager, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._rule_manager = rule_manager
        self._mod_manager = mod_manager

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
                [reference], self._rule_manager.get_order_violations, self._ignored_violations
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
