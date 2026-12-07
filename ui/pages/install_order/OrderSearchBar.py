from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLineEdit,
    QTableWidget,
    QToolButton,
    QWidget,
)

from core.TranslationManager import tr
from ui.Stylesheet import SPACING_TINY

# Wait after the last key before searching the rows: a table may hold thousands of them
SEARCH_DEBOUNCE_DELAY_MS = 300


class OrderSearchBar(QWidget):
    """Search field selecting, one at a time, the rows of a table containing its text.

    The matching rows are found when the text changes; the arrows go to the
    previous or the next one.
    """

    def __init__(self, table: QTableWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._table = table
        self._matches: list[int] = []
        self._current = -1

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING_TINY)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(SEARCH_DEBOUNCE_DELAY_MS)
        self._search_timer.timeout.connect(self._search)

        self._input = QLineEdit()
        self._input.setClearButtonEnabled(True)
        self._input.textChanged.connect(self._search_timer.start)
        layout.addWidget(self._input, stretch=1)

        self._previous = self._create_arrow(Qt.ArrowType.UpArrow, -1)
        self._next = self._create_arrow(Qt.ArrowType.DownArrow, 1)
        layout.addWidget(self._previous)
        layout.addWidget(self._next)

        self.retranslate()

    def retranslate(self) -> None:
        self._input.setPlaceholderText(tr("page.order.search_placeholder"))
        self._previous.setToolTip(tr("page.order.search_prev"))
        self._next.setToolTip(tr("page.order.search_next"))

    def _create_arrow(self, arrow: Qt.ArrowType, step: int) -> QToolButton:
        button = QToolButton()
        button.setArrowType(arrow)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setEnabled(False)
        button.clicked.connect(lambda: self._go_to(self._current + step))
        return button

    def _search(self) -> None:
        needle = self._input.text().strip().lower()
        self._matches = (
            [row for row in range(self._table.rowCount()) if self._row_contains(row, needle)]
            if needle
            else []
        )
        self._go_to(0)

    def _row_contains(self, row: int, needle: str) -> bool:
        return any(
            (item := self._table.item(row, column)) and needle in item.text().lower()
            for column in range(self._table.columnCount())
        )

    def _go_to(self, index: int) -> None:
        """Select and center the match at this index, kept within the matches."""
        if self._matches:
            self._current = min(max(index, 0), len(self._matches) - 1)
            row = self._matches[self._current]
            self._table.clearSelection()
            self._table.selectRow(row)
            self._table.scrollTo(
                self._table.model().index(row, 0), QAbstractItemView.ScrollHint.PositionAtCenter
            )
        else:
            self._current = -1

        self._previous.setEnabled(self._current > 0)
        self._next.setEnabled(0 <= self._current < len(self._matches) - 1)
