from __future__ import annotations

import logging

from PySide6.QtCore import QEvent, QObject, QSize, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from core.OrderSelection import SelectionMove
from core.TranslationManager import tr
from ui.Stylesheet import SPACING_SMALL

# Install order target search dialog
ORDER_TARGET_DIALOG_MIN_WIDTH = 520
ORDER_TARGET_DIALOG_MIN_HEIGHT = 420

# Vertical padding of a target row, as set in style.qss (order-target-list)
ORDER_TARGET_ROW_PADDING = 6


logger = logging.getLogger(__name__)

# Keys of the filter field forwarded to the list, to browse it while typing
_NAVIGATION_KEYS = frozenset(
    {Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown}
)


class MoveTargetDialog(QDialog):
    """Dialog choosing the row the selection is placed before or after.

    The rows are filtered by every word typed, in any order; the arrow keys browse the
    filtered rows from the filter field and Enter confirms the highlighted one.
    """

    def __init__(self, move: SelectionMove, candidates: list[tuple[int, str]], parent=None):
        """Initialize the dialog.

        Args:
            move: SelectionMove.BEFORE or SelectionMove.AFTER
            candidates: Position and label of each row the selection can be moved next to
            parent: Parent widget
        """
        super().__init__(parent)
        self.setWindowTitle(tr(f"page.order.move.{move.value}_title"))
        self.setModal(True)
        self.setMinimumSize(ORDER_TARGET_DIALOG_MIN_WIDTH, ORDER_TARGET_DIALOG_MIN_HEIGHT)

        layout = QVBoxLayout(self)
        layout.setSpacing(SPACING_SMALL)

        hint = QLabel(tr(f"page.order.move.{move.value}_hint"))
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self._filter = QLineEdit()
        self._filter.setPlaceholderText(tr("page.order.search_placeholder"))
        self._filter.setClearButtonEnabled(True)
        self._filter.textChanged.connect(self._apply_filter)
        self._filter.installEventFilter(self)
        layout.addWidget(self._filter)

        self._list = QListWidget()
        self._list.setObjectName("order-target-list")
        # The style sheet pads the rows without making them taller: room is made here
        self._list.ensurePolished()
        row_height = self._list.fontMetrics().height() + 2 * ORDER_TARGET_ROW_PADDING
        for position, label in candidates:
            item = QListWidgetItem(f"{position + 1}. {label}")
            item.setSizeHint(QSize(0, row_height))
            item.setData(Qt.ItemDataRole.UserRole, position)
            self._list.addItem(item)
        self._list.itemDoubleClicked.connect(lambda _item: self.accept())
        self._list.currentItemChanged.connect(lambda *_: self._update_confirm_button())
        layout.addWidget(self._list, stretch=1)

        button_layout = QHBoxLayout()
        button_layout.addStretch()

        self._btn_confirm = QPushButton(tr("page.order.move.confirm"))
        self._btn_confirm.clicked.connect(self.accept)
        self._btn_confirm.setDefault(True)
        button_layout.addWidget(self._btn_confirm)

        btn_cancel = QPushButton(tr("button.cancel"))
        btn_cancel.clicked.connect(self.reject)
        button_layout.addWidget(btn_cancel)

        layout.addLayout(button_layout)

        self._apply_filter("")
        self._filter.setFocus()

    def selected_position(self) -> int | None:
        """Position of the chosen row, or None if no row is highlighted."""
        item = self._list.currentItem()
        if item is None or item.isHidden():
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def accept(self) -> None:
        """Close only once a row is chosen."""
        if self.selected_position() is not None:
            super().accept()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Browse the list with the arrow keys while the filter field has the focus."""
        if (
            watched is self._filter
            and event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and event.key() in _NAVIGATION_KEYS
        ):
            self._list.keyPressEvent(event)
            return True
        return super().eventFilter(watched, event)

    def _apply_filter(self, text: str) -> None:
        """Show the rows containing every typed word, and highlight the first one."""
        words = text.lower().split()
        first_visible: QListWidgetItem | None = None
        for index in range(self._list.count()):
            item = self._list.item(index)
            label = item.text().lower()
            visible = all(word in label for word in words)
            item.setHidden(not visible)
            if visible and first_visible is None:
                first_visible = item

        current = self._list.currentItem()
        if current is None or current.isHidden():
            self._list.setCurrentItem(first_visible)
        self._update_confirm_button()

    def _update_confirm_button(self) -> None:
        self._btn_confirm.setEnabled(self.selected_position() is not None)
