"""Collapsible category navigation of the component selection page."""

from collections.abc import Callable
import logging

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from core.enums.CategoryEnum import CategoryEnum
from core.TranslationManager import tr
from ui.ButtonIcons import button_icon
from ui.Stylesheet import SPACING_SMALL
from ui.widgets.CategoryButton import CategoryButton

# Collapsible category panel of the selection page: width animation, and the rest
# of the mouse on the collapsed icons before they widen to show the names
CATEGORY_PANEL_ANIMATION_MS = 150
CATEGORY_PANEL_HOVER_DELAY_MS = 250

# Category panel of the selection page, expanded or collapsed to its icons
CATEGORY_PANEL_EXPANDED_WIDTH = 300
CATEGORY_PANEL_COLLAPSED_WIDTH = 50


logger = logging.getLogger(__name__)


class CategoryPanel(QWidget):
    """Category list that collapses to its icons.

    The panel itself only reserves its slot in the page layout. Its content is
    a sibling frame laid over that slot, so that hovering the collapsed panel
    can widen the content over the neighbouring widgets without resizing them.

    Signals:
        category_clicked: Emitted when a category is clicked (CategoryEnum)
        collapse_toggled: Emitted when the user collapses or expands the panel (bool)
    """

    category_clicked = Signal(CategoryEnum)
    collapse_toggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        """Initialize the expanded panel with every category.

        Args:
            parent: Parent widget
        """
        super().__init__(parent)

        self._collapsed = False
        self._compact = False
        self._slot_width = CATEGORY_PANEL_EXPANDED_WIDTH
        self._overlay_width = CATEGORY_PANEL_COLLAPSED_WIDTH
        self._buttons: dict[CategoryEnum, CategoryButton] = {}
        self._pointer_on_content = False
        self._pointer_on_toggle = False

        self._content = QFrame(self)
        self._title: QLabel | None = None
        self._toggle_button: QToolButton | None = None
        self._scroll: QScrollArea | None = None

        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.timeout.connect(self._open_overlay)

        self._slot_animation = self._create_animation(self._apply_slot_width)
        self._overlay_animation = self._create_animation(self._apply_overlay_width)

        self._setup_ui()
        self._content.installEventFilter(self)
        self._toggle_button.installEventFilter(self)
        self._apply_slot_width(self._slot_width)

    # ========================================
    # PUBLIC API
    # ========================================

    def is_collapsed(self) -> bool:
        """Tell whether only the category icons are shown.

        Returns:
            True when collapsed
        """
        return self._collapsed

    def set_collapsed(self, collapsed: bool, animated: bool = True) -> None:
        """Collapse the panel to its icons, or expand it.

        Args:
            collapsed: True to show only the icons
            animated: False to apply the new width at once
        """
        if collapsed == self._collapsed:
            return

        self._collapsed = collapsed
        self._hover_timer.stop()
        self._update_toggle_button()

        if not collapsed:
            self._set_compact(False)

        target_width = (
            CATEGORY_PANEL_COLLAPSED_WIDTH if collapsed else CATEGORY_PANEL_EXPANDED_WIDTH
        )
        self._overlay_animation.stop()
        if animated:
            self._start_animation(self._slot_animation, self._slot_width, target_width)
        else:
            self._slot_animation.stop()
            self._apply_slot_width(target_width)
            self._on_animation_finished()

        logger.debug(f"Category panel {'collapsed' if collapsed else 'expanded'}")

    def set_current_category(self, category: CategoryEnum) -> None:
        """Highlight the selected category.

        Args:
            category: Category to highlight
        """
        for button_category, button in self._buttons.items():
            button.set_selected(button_category == category)

    def update_count(self, category: CategoryEnum, count: int) -> None:
        """Update the mod count of a category.

        Args:
            category: Category to update
            count: Number of mods shown in this category
        """
        self._buttons[category].update_count(count)

    def retranslate_ui(self) -> None:
        """Update translatable text."""
        self._title.setText(tr("page.selection.select_category"))
        self._update_toggle_button()
        for button in self._buttons.values():
            button.retranslate_ui()

    # ========================================
    # QWIDGET OVERRIDES
    # ========================================

    def sizeHint(self) -> QSize:
        """Reserve the slot width at the height wanted by the content."""
        return QSize(self._slot_width, self._content.sizeHint().height())

    def minimumSizeHint(self) -> QSize:
        """Allow any height: the category list scrolls."""
        return QSize(self._slot_width, 0)

    def event(self, event: QEvent) -> bool:
        """Keep the content beside the slot when the panel joins a layout."""
        if event.type() == QEvent.Type.ParentChange:
            # A child cannot draw outside its parent: the content becomes a sibling
            self._content.setParent(self.parentWidget() or self)
            self._content.setVisible(self.isVisible())
            self._sync_content_geometry()
        elif event.type() in (QEvent.Type.Move, QEvent.Type.Resize):
            self._sync_content_geometry()
        elif event.type() in (QEvent.Type.Show, QEvent.Type.Hide):
            self._content.setVisible(event.type() == QEvent.Type.Show)
        return super().event(event)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Follow the mouse over the content and its toggle button."""
        is_hover_event = event.type() in (QEvent.Type.Enter, QEvent.Type.Leave)
        if not is_hover_event or watched not in (self._content, self._toggle_button):
            return super().eventFilter(watched, event)

        entered = event.type() == QEvent.Type.Enter
        if watched is self._content:
            self._pointer_on_content = entered
            if not entered:
                self._close_overlay()
        else:
            self._pointer_on_toggle = entered

        self._schedule_overlay()
        return super().eventFilter(watched, event)

    # ========================================
    # UI CREATION
    # ========================================

    def _setup_ui(self) -> None:
        """Build the title row and the scrollable category list."""
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self._content.setObjectName("category-panel")
        self._content.setFrameShape(QFrame.Shape.StyledPanel)
        self._content.setProperty("overlay", False)

        layout = QVBoxLayout(self._content)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSpacing(SPACING_SMALL)
        layout.setContentsMargins(0, 0, 10, 0)

        layout.addLayout(self._create_title_row())
        layout.addWidget(self._create_category_scroll())

        self.retranslate_ui()

    def _create_title_row(self) -> QHBoxLayout:
        """Create the section title and its collapse button."""
        self._title = QLabel()
        self._title.setObjectName("section-title")

        self._toggle_button = QToolButton()
        self._toggle_button.setObjectName("category-panel-toggle")
        self._toggle_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle_button.clicked.connect(self._on_toggle_clicked)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self._title, 1)
        # Centered once the title is hidden, above the icons
        row.addWidget(self._toggle_button, 0, Qt.AlignmentFlag.AlignCenter)
        return row

    def _create_category_scroll(self) -> QScrollArea:
        """Create the scrollable list of category buttons."""
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        scroll_content = QWidget()
        layout = QVBoxLayout(scroll_content)
        layout.setSpacing(0)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setContentsMargins(0, 0, 0, 0)

        for category in [CategoryEnum.ALL, *CategoryEnum.list_without_all()]:
            button = CategoryButton(category, 0, category == CategoryEnum.ALL)
            button.clicked.connect(self.category_clicked)
            self._buttons[category] = button
            layout.addWidget(button)

        self._scroll.setWidget(scroll_content)
        return self._scroll

    def _create_animation(self, apply_width: Callable[[int], None]) -> QVariantAnimation:
        """Create a width animation calling ``apply_width`` at each step."""
        animation = QVariantAnimation(self)
        animation.setDuration(CATEGORY_PANEL_ANIMATION_MS)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.valueChanged.connect(apply_width)
        animation.finished.connect(self._on_animation_finished)
        return animation

    # ========================================
    # COLLAPSE AND OVERLAY
    # ========================================

    def _on_toggle_clicked(self) -> None:
        """Collapse or expand the panel at the user's request."""
        self.set_collapsed(not self._collapsed)
        self.collapse_toggled.emit(self._collapsed)

    def _schedule_overlay(self) -> None:
        """Open the overlay once the mouse rests on the icons, not on the toggle button."""
        if self._collapsed and self._pointer_on_content and not self._pointer_on_toggle:
            if not self._hover_timer.isActive():
                self._hover_timer.start(CATEGORY_PANEL_HOVER_DELAY_MS)
        else:
            self._hover_timer.stop()

    def _open_overlay(self) -> None:
        """Widen the collapsed content over the neighbouring widgets."""
        if not self._collapsed:
            return

        self._set_compact(False)
        self._content.raise_()
        self._start_animation(
            self._overlay_animation, self._overlay_width, CATEGORY_PANEL_EXPANDED_WIDTH
        )

    def _close_overlay(self) -> None:
        """Shrink the overlay back to the icons."""
        if self._overlay_width <= CATEGORY_PANEL_COLLAPSED_WIDTH:
            return

        self._start_animation(
            self._overlay_animation, self._overlay_width, CATEGORY_PANEL_COLLAPSED_WIDTH
        )

    def _start_animation(self, animation: QVariantAnimation, start: int, end: int) -> None:
        """Animate a width from ``start`` to ``end``."""
        animation.stop()
        animation.setStartValue(start)
        animation.setEndValue(end)
        animation.start()

    def _apply_slot_width(self, width: int) -> None:
        """Resize the slot reserved in the page layout."""
        self._slot_width = width
        self.setFixedWidth(width)
        self._sync_content_geometry()

    def _apply_overlay_width(self, width: int) -> None:
        """Resize the content laid over the neighbouring widgets."""
        self._overlay_width = width
        self._sync_content_geometry()

    def _on_animation_finished(self) -> None:
        """Settle the content once the panel stops moving."""
        if not self._collapsed:
            # An overlay pinned open by the toggle button now fits in its slot
            self._overlay_width = CATEGORY_PANEL_COLLAPSED_WIDTH
            self._sync_content_geometry()
        elif self._content.width() <= CATEGORY_PANEL_COLLAPSED_WIDTH:
            self._set_compact(True)

    def _sync_content_geometry(self) -> None:
        """Lay the content over the slot, widened by the overlay if open."""
        width = max(self._slot_width, self._overlay_width)
        geometry = self.geometry()
        if self._content.parentWidget() is self:
            geometry.moveTo(0, 0)
        geometry.setWidth(width)
        self._content.setGeometry(geometry)

        overlay = width > self._slot_width
        if self._content.property("overlay") != overlay:
            self._content.setProperty("overlay", overlay)
            self._content.style().unpolish(self._content)
            self._content.style().polish(self._content)

    def _set_compact(self, compact: bool) -> None:
        """Show only the icons, or the full category buttons."""
        if compact == self._compact:
            return

        self._compact = compact
        self._title.setVisible(not compact)
        # The list still scrolls with the wheel, without a bar wider than the icons
        self._scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            if compact
            else Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        for button in self._buttons.values():
            button.set_compact(compact)

    def _update_toggle_button(self) -> None:
        """Show the action the toggle button performs next."""
        if self._collapsed:
            self._toggle_button.setIcon(button_icon("fa6s.angles-right"))
            self._toggle_button.setToolTip(tr("page.selection.expand_categories"))
        else:
            self._toggle_button.setIcon(button_icon("fa6s.angles-left"))
            self._toggle_button.setToolTip(tr("page.selection.collapse_categories"))
