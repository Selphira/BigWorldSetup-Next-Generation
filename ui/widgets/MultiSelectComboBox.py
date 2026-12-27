from collections.abc import Iterable

from PySide6.QtCore import QEvent, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.TranslationManager import tr
from ui.layouts.LayoutHelpers import clear_layout
from ui.Pixmaps import scaled_pixmap
from ui.Stylesheet import ICON_SIZE_MEDIUM

SEARCHABLE_LIST_MAX_HEIGHT = 320


class MultiSelectComboBox(QWidget):
    """Drop-down list of check boxes showing the selected entries in its field.

    The check boxes and the entries shown in the field are built once per
    ``set_items``; a selection change only toggles their visibility and emits
    ``selection_changed`` once, with the keys in item order.

    A searchable box tops its list with a field hiding the items whose text does
    not hold the searched one, and scrolls a long list.
    """

    selection_changed = Signal(list)

    def __init__(
        self,
        parent: QWidget | None = None,
        min_selection_count: int = 1,
        show_text_selection: bool = True,
        show_icon_selection: bool = True,
        placeholder_key: str = "widget.multi_select.placeholder",
        searchable: bool = False,
    ):
        super().__init__(parent)

        # Text of the field while nothing is selected
        self._placeholder_key = placeholder_key
        self._show_text_selection = show_text_selection
        self._show_icon_selection = show_icon_selection
        self._min_selection_count = min_selection_count
        self._checkboxes: dict[str, QCheckBox] = {}
        self._entries: dict[str, QWidget] = {}
        self._is_open = False
        self._just_closed = False

        self.setMaximumHeight(30)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)

        self._label_container = QFrame()
        self._label_container.setFrameStyle(QFrame.Shape.Box)
        self._label_container.setObjectName("lineEdit")

        label_layout = QHBoxLayout(self._label_container)
        label_layout.setContentsMargins(0, 0, 0, 0)
        label_layout.setSpacing(4)

        self._selection_widget = QWidget()
        self._selection_widget.setStyleSheet("background:transparent")
        self._selection_widget.hide()
        # Lets a narrow field clip the entries instead of pushing the arrow out
        self._selection_widget.setMinimumWidth(1)
        self._selection_layout = QHBoxLayout(self._selection_widget)
        self._selection_layout.setContentsMargins(0, 0, 0, 0)
        self._selection_layout.setSpacing(4)

        self._placeholder = QLabel(tr(placeholder_key))
        self._placeholder.setMinimumHeight(ICON_SIZE_MEDIUM)

        self._arrow = QLabel("▼")

        label_layout.addWidget(self._selection_widget)
        label_layout.addWidget(self._placeholder)
        label_layout.addStretch()
        label_layout.addWidget(self._arrow)

        main_layout.addWidget(self._label_container)

        self._dropdown = QFrame(self, Qt.WindowType.Popup)
        self._dropdown.setObjectName("dropdown")
        self._dropdown.setFrameStyle(QFrame.Shape.Box)
        self._dropdown.hide()
        self._dropdown.installEventFilter(self)
        self._label_container.installEventFilter(self)

        self._dropdown_layout = QVBoxLayout(self._dropdown)
        self._dropdown_layout.setContentsMargins(5, 5, 5, 5)
        self._dropdown_layout.setSpacing(2)

        self._search_input: QLineEdit | None = None
        self._scroll_area: QScrollArea | None = None
        self._items_layout = self._dropdown_layout
        if searchable:
            self._items_layout = self._create_searchable_list()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_items(self, items: dict[str, str | tuple[str, str]]) -> None:
        """Replace the entries, keeping the selected keys that are still listed.

        Values are a text, or a ``(text, icon_path)`` pair. Does not emit
        ``selection_changed``.
        """
        kept = [key for key in self.selected_keys() if key in items]

        clear_layout(self._items_layout)
        clear_layout(self._selection_layout)
        self._checkboxes.clear()
        self._entries.clear()

        for key, item in items.items():
            text, icon_path = item if isinstance(item, tuple) else (item, None)
            icon = QPixmap(icon_path) if icon_path else None
            self._checkboxes[key] = self._create_checkbox(key, text, icon)
            self._entries[key] = self._create_entry(text, icon)

        if self._search_input is not None:
            with QSignalBlocker(self._search_input):
                self._search_input.clear()
            self._filter_items("")

        self._apply_selection(kept)

    def selected_keys(self) -> list[str]:
        """Selected keys, in item order."""
        return [key for key, checkbox in self._checkboxes.items() if checkbox.isChecked()]

    def set_selected_keys(self, keys: Iterable[str]) -> None:
        """Select exactly the given keys (completed up to the minimum) and notify once."""
        self._apply_selection(keys)
        self.selection_changed.emit(self.selected_keys())

    def retranslate_ui(self) -> None:
        """Update the texts after a language change."""
        self._placeholder.setText(tr(self._placeholder_key))
        if self._search_input is not None:
            self._search_input.setPlaceholderText(tr("widget.multi_select.search_placeholder"))

    # ------------------------------------------------------------------
    # Event handling
    # ------------------------------------------------------------------

    def eventFilter(self, obj, event):
        if obj == self._label_container and event.type() == QEvent.Type.MouseButtonPress:
            if self._just_closed:
                return True

            if self._is_open:
                self._close_dropdown()
            else:
                self._open_dropdown()

        if obj == self._dropdown and event.type() == QEvent.Type.Hide:
            self._is_open = False
            self._arrow.setText("▼")
            self._just_closed = True
            QTimer.singleShot(100, lambda: setattr(self, "_just_closed", False))

        return super().eventFilter(obj, event)

    def _on_checkbox_toggled(self, key: str, checked: bool) -> None:
        if not checked and len(self.selected_keys()) < self._min_selection_count:
            with QSignalBlocker(self._checkboxes[key]):
                self._checkboxes[key].setChecked(True)
            return

        self._refresh_field()
        self.selection_changed.emit(self.selected_keys())

    # ------------------------------------------------------------------
    # Dropdown control
    # ------------------------------------------------------------------

    def _open_dropdown(self) -> None:
        if not self.isEnabled():
            return

        pos = self._label_container.mapToGlobal(self._label_container.rect().bottomLeft())
        self._dropdown.move(pos)
        self._dropdown.setFixedWidth(self._label_container.width())
        self._is_open = True
        self._arrow.setText("▲")
        self._dropdown.show()

        if self._search_input is not None:
            self._search_input.setFocus()

    def _close_dropdown(self) -> None:
        self._is_open = False
        self._arrow.setText("▼")
        self._dropdown.hide()

    def _filter_items(self, text: str) -> None:
        """Show only the items whose text holds the searched one, case ignored."""
        searched = text.casefold()
        for checkbox in self._checkboxes.values():
            checkbox.setVisible(searched in checkbox.text().casefold())

        # Neither the scroll area nor the popup follow their content: size them
        list_height = self._scroll_area.widget().sizeHint().height()
        self._scroll_area.setFixedHeight(min(list_height, SEARCHABLE_LIST_MAX_HEIGHT))
        self._dropdown.adjustSize()

    # ------------------------------------------------------------------
    # Selection
    # ------------------------------------------------------------------

    def _apply_selection(self, keys: Iterable[str]) -> None:
        """Check the given keys and the first others up to the minimum, without signals."""
        wanted = set(keys)
        missing = self._min_selection_count - len(wanted & self._checkboxes.keys())

        for key, checkbox in self._checkboxes.items():
            checked = key in wanted
            if not checked and missing > 0:
                checked = True
                missing -= 1

            with QSignalBlocker(checkbox):
                checkbox.setChecked(checked)

        self._refresh_field()

    def _refresh_field(self) -> None:
        """Show the entries of the selected keys, or the placeholder."""
        selected = set(self.selected_keys())
        for key, entry in self._entries.items():
            entry.setVisible(key in selected)

        self._selection_widget.setVisible(bool(selected))
        self._placeholder.setVisible(not selected)

    # ------------------------------------------------------------------
    # Widget creation
    # ------------------------------------------------------------------

    def _create_searchable_list(self) -> QVBoxLayout:
        """Add the search field and the scrolled list to the dropdown; return the list layout."""
        self._search_input = QLineEdit()
        self._search_input.setPlaceholderText(tr("widget.multi_select.search_placeholder"))
        self._search_input.setClearButtonEnabled(True)
        self._search_input.textChanged.connect(self._filter_items)
        self._dropdown_layout.addWidget(self._search_input)

        items_widget = QWidget()
        items_widget.setStyleSheet("background:transparent")
        items_layout = QVBoxLayout(items_widget)
        items_layout.setContentsMargins(0, 0, 0, 0)
        items_layout.setSpacing(2)
        items_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self._scroll_area = QScrollArea()
        self._scroll_area.setWidgetResizable(True)
        self._scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll_area.setWidget(items_widget)
        self._dropdown_layout.addWidget(self._scroll_area)

        return items_layout

    def _create_checkbox(self, key: str, text: str, icon: QPixmap | None) -> QCheckBox:
        checkbox = QCheckBox(text)
        if icon is not None:
            checkbox.setIcon(QIcon(icon))
            checkbox.setIconSize(QSize(ICON_SIZE_MEDIUM, ICON_SIZE_MEDIUM))

        checkbox.setStyleSheet("background:transparent")
        checkbox.toggled.connect(lambda checked, k=key: self._on_checkbox_toggled(k, checked))
        self._items_layout.addWidget(checkbox)
        return checkbox

    def _create_entry(self, text: str, icon: QPixmap | None) -> QWidget:
        """Build the hidden field entry (icon and/or text) of an item."""
        entry = QWidget()
        entry.setStyleSheet("background:transparent")
        entry.setMinimumHeight(ICON_SIZE_MEDIUM)
        entry.hide()

        entry_layout = QHBoxLayout(entry)
        entry_layout.setContentsMargins(0, 0, 0, 0)
        entry_layout.setSpacing(2)

        shows_icon = self._show_icon_selection and icon is not None and not icon.isNull()
        if shows_icon:
            icon_label = QLabel()
            icon_label.setPixmap(scaled_pixmap(icon, ICON_SIZE_MEDIUM))
            entry_layout.addWidget(icon_label)

        # An unreadable icon would leave the entry blank
        if self._show_text_selection or not shows_icon:
            entry_layout.addWidget(QLabel(text))

        self._selection_layout.addWidget(entry)
        return entry
