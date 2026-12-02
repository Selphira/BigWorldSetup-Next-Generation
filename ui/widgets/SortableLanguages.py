"""Sortable language icons widget with drag-and-drop support."""

import logging

from PySide6.QtCore import QMimeData, QPoint, Qt
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QWidget

from constants import FLAGS_DIR
from core.TranslationManager import get_supported_languages
from ui.Pixmaps import scaled_pixmap
from ui.Stylesheet import COLOR_ACCENT, ICON_LANGUAGE_DEFAULT, ICON_SIZE_LARGE

logger = logging.getLogger(__name__)


class SortableIcon(QLabel):
    """
    Draggable icon representing a language with visual feedback.

    Provides hover effects and drag-and-drop functionality for reordering.
    """

    def __init__(self, code: str, tooltip: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self.code = code

        image_path = FLAGS_DIR / f"{code}.png"
        pixmap = scaled_pixmap(image_path, ICON_SIZE_LARGE)
        if pixmap.isNull():
            logger.warning(f"Icon not found: {image_path}")
            self.setText(ICON_LANGUAGE_DEFAULT)
        else:
            self.setPixmap(pixmap)

        self.setToolTip(tooltip or code)
        self.setFixedSize(ICON_SIZE_LARGE + 4, ICON_SIZE_LARGE + 4)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

            drag = QDrag(self)
            mime_data = QMimeData()
            drag.setMimeData(mime_data)
            drag.setPixmap(self.pixmap())
            drag.exec(Qt.DropAction.MoveAction)

            self.setCursor(Qt.CursorShape.OpenHandCursor)


class SortableLanguages(QFrame):
    """
    Language selector with sortable flag icons.

    Displays flag icons for available languages that can be reordered
    via drag-and-drop. Language order affects mod installation language
    fallback priority.
    """

    # Layout constants
    CONTAINER_HEIGHT = 50
    SPACING = 5
    MARGINS = 5

    # Drop indicator
    INDICATOR_MARGIN = 5
    INDICATOR_WIDTH = 2

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self._layout = QHBoxLayout(self)
        self._layout.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self._layout.setContentsMargins(self.MARGINS, self.MARGINS, self.MARGINS, self.MARGINS)
        self._layout.setSpacing(self.SPACING)

        languages = get_supported_languages()
        for code, name in languages:
            self._layout.addWidget(SortableIcon(code, name, self))
        logger.info(f"Populated {len(languages)} language icons")

        self._create_drop_indicator()

        self.setAcceptDrops(True)
        self.setFixedHeight(self.CONTAINER_HEIGHT)

    def _create_drop_indicator(self) -> None:
        self.drop_indicator = QLabel(self)
        self.drop_indicator.setStyleSheet(f"background-color: {COLOR_ACCENT};")
        self.drop_indicator.setFixedWidth(self.INDICATOR_WIDTH)
        self.drop_indicator.hide()

    # ========================================
    # DRAG AND DROP
    # ========================================

    def dragEnterEvent(self, event) -> None:
        event.acceptProposedAction()
        self.drop_indicator.show()

    def dragLeaveEvent(self, event) -> None:
        self.drop_indicator.hide()

    def dragMoveEvent(self, event) -> None:
        pos = event.position().toPoint()
        dragged = event.source()

        if not isinstance(dragged, SortableIcon):
            return

        insert_index = self._calculate_insert_position(pos)

        # Calculate indicator X position
        if self._layout.count() == 0:
            x = self.INDICATOR_MARGIN
        elif insert_index >= self._layout.count():
            # After last widget
            last_widget = self._layout.itemAt(self._layout.count() - 1).widget()
            x = last_widget.x() + last_widget.width() + self.SPACING
        else:
            # Before widget at insert_index
            widget = self._layout.itemAt(insert_index).widget()
            x = widget.x() - self.INDICATOR_WIDTH

        self.drop_indicator.move(x, self.INDICATOR_MARGIN)
        self.drop_indicator.setFixedHeight(self.height() - 2 * self.INDICATOR_MARGIN)
        self.drop_indicator.show()

    def dropEvent(self, event) -> None:
        pos = event.position().toPoint()
        dragged = event.source()

        if not isinstance(dragged, SortableIcon):
            return

        # Get old and new positions
        old_index = self._layout.indexOf(dragged)
        insert_index = self._calculate_insert_index(dragged, pos)

        # Reinsert widget
        self._layout.removeWidget(dragged)
        self._layout.insertWidget(insert_index, dragged)

        self.drop_indicator.hide()
        event.acceptProposedAction()

        if old_index != insert_index:
            logger.debug(f"Icon order changed: {self.get_order()}")

    def _calculate_insert_position(self, pos: QPoint) -> int:
        """Index of the first icon whose middle is right of the mouse."""
        for i in range(self._layout.count()):
            widget = self._layout.itemAt(i).widget()
            if widget and pos.x() < widget.x() + widget.width() // 2:
                return i
        return self._layout.count()

    def _calculate_insert_index(self, dragged: SortableIcon, pos: QPoint) -> int:
        """Insertion index once the dragged icon is removed from its current place."""
        old_index = self._layout.indexOf(dragged)
        new_index = self._calculate_insert_position(pos)

        if new_index > old_index:
            new_index -= 1

        return new_index

    # ========================================
    # PUBLIC API
    # ========================================

    def get_order(self) -> list[str]:
        """Language codes in displayed order."""
        return [icon.code for icon in self._icons()]

    def set_order(self, codes: list[str]) -> None:
        """Move each known language to its index in `codes`."""
        icons = {icon.code: icon for icon in self._icons()}
        for index, code in enumerate(codes):
            if icon := icons.get(code):
                self._layout.removeWidget(icon)
                self._layout.insertWidget(index, icon)

        logger.debug(f"Icon order set: {codes}")

    def _icons(self) -> list[SortableIcon]:
        items = (self._layout.itemAt(index) for index in range(self._layout.count()))
        return [item.widget() for item in items]
