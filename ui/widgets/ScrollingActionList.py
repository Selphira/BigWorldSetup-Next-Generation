"""Scrolling list of the actions of a menu too long to be shown whole."""

from collections.abc import Sequence

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QAction, QKeyEvent
from PySide6.QtWidgets import QFrame, QListWidget, QListWidgetItem, QMenu, QWidgetAction

MAX_LIST_WIDTH = 600
VISIBLE_ROWS = 15

ACTIVATION_KEYS = (Qt.Key.Key_Return, Qt.Key.Key_Enter)


class ScrollingActionList(QListWidget):
    """Actions of a menu in one column of limited size, long texts being elided.

    Clicking a row, or pressing Enter on it, closes the menu and triggers its action.
    """

    def __init__(self, actions: Sequence[QAction], menu: QMenu) -> None:
        super().__init__(menu)
        self._menu = menu
        self._actions = list(actions)

        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setUniformItemSizes(True)
        self.setMouseTracking(True)

        for action in self._actions:
            item = QListWidgetItem(action.text(), self)
            item.setToolTip(action.text())

        self._limit_size()
        self.itemEntered.connect(self.setCurrentItem)
        self.itemClicked.connect(self._trigger)

    @classmethod
    def replace_actions(cls, menu: QMenu, actions: Sequence[QAction]) -> None:
        """Show these actions of the menu in one list, at the place of the first."""
        list_action = QWidgetAction(menu)
        list_action.setDefaultWidget(cls(actions, menu))
        menu.insertAction(actions[0], list_action)
        for action in actions:
            menu.removeAction(action)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Trigger the current row on Enter."""
        item = self.currentItem()
        if item and event.key() in ACTIVATION_KEYS:
            self._trigger(item)
            return
        super().keyPressEvent(event)

    def _limit_size(self) -> None:
        """Fit the texts and rows of the theme, up to the largest size of the list."""
        self.ensurePolished()
        row_height = self.sizeHintForRow(0)
        text_width = self.sizeHintForColumn(0)
        scroll_bar_width = self.verticalScrollBar().sizeHint().width()

        # A row as wide as its text would be cut by the list instead of elided
        for row in range(self.count()):
            self.item(row).setSizeHint(QSize(1, row_height))

        self.setFixedWidth(min(text_width + scroll_bar_width, MAX_LIST_WIDTH))
        self.setFixedHeight(row_height * min(self.count(), VISIBLE_ROWS))

    def _trigger(self, item: QListWidgetItem) -> None:
        action = self._actions[self.row(item)]
        self._menu.close()
        action.trigger()
