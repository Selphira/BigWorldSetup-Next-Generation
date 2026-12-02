from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from core.TranslationManager import tr
from ui.Stylesheet import SPACING_LARGE, SPACING_MEDIUM, SPACING_SMALL
from ui.widgets.FilterComboBox import FilterComboBox
from ui.widgets.TaskProgressBar import TaskProgressBar


@dataclass(frozen=True)
class ColumnSpec:
    """Table column: translation key of its header, resize mode and width when fixed."""

    label_key: str
    resize_mode: QHeaderView.ResizeMode = QHeaderView.ResizeMode.ResizeToContents
    width: int | None = None


class TaskTablePanel(QWidget):
    """Table of a task page under its title and optional filter, above its progress bar.

    The page keeps building its own table (key column, delegates, menus); the panel
    lays it out, sets up its columns and translates the texts it owns.
    """

    def __init__(
        self,
        table: QTableWidget,
        title_key: str,
        columns: Sequence[ColumnSpec] = (),
        filter_label_key: str | None = None,
        framed: bool = False,
        with_progress: bool = True,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.table = table
        self._title_key = title_key
        self._columns = tuple(columns)
        self._filter_label_key = filter_label_key

        self._title = QLabel()
        self._title.setObjectName("section-title")
        self._header = QHBoxLayout()
        self._header.setSpacing(SPACING_SMALL)
        self._header.addWidget(self._title)
        self._header.addStretch()

        self._filter_label: QLabel | None = None
        self.filter: FilterComboBox | None = None
        if filter_label_key is not None:
            self._filter_label = QLabel()
            self.filter = FilterComboBox()
            self._header.addWidget(self._filter_label)
            self._header.addWidget(self.filter)

        self._setup_columns()

        box = QFrame() if framed else QWidget()
        if framed:
            box.setFrameShape(QFrame.Shape.StyledPanel)
        self._box_layout = QVBoxLayout(box)
        self._box_layout.setSpacing(SPACING_SMALL)
        self._box_layout.setContentsMargins(0, 0, 0, 0)
        self._box_layout.addLayout(self._header)
        self._box_layout.addWidget(table, stretch=1)

        layout = QVBoxLayout(self)
        layout.setSpacing(SPACING_LARGE)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(box, stretch=1)

        self.progress: TaskProgressBar | None = None
        if with_progress:
            self.progress = TaskProgressBar()
            layout.addWidget(self.progress)

        self.retranslate()

    def add_header_widgets(self, *widgets: QWidget) -> None:
        """Append widgets to the header, set apart from the title and filter."""
        self._header.addSpacing(SPACING_MEDIUM)
        for widget in widgets:
            self._header.addWidget(widget)

    def add_above_table(self, widget: QWidget) -> None:
        """Insert a widget between the header and the table."""
        self._box_layout.insertWidget(self._box_layout.indexOf(self.table), widget)

    def set_filter_visible(self, visible: bool) -> None:
        self._filter_label.setVisible(visible)
        self.filter.setVisible(visible)

    def retranslate(self) -> None:
        """Translate the title, the filter label and the column headers."""
        self._title.setText(tr(self._title_key))
        if self._filter_label is not None:
            self._filter_label.setText(tr(self._filter_label_key))
        if self._columns:
            self.table.setHorizontalHeaderLabels(
                [tr(column.label_key) for column in self._columns]
            )

    def _setup_columns(self) -> None:
        if not self._columns:
            return

        self.table.setColumnCount(len(self._columns))
        header = self.table.horizontalHeader()
        for index, column in enumerate(self._columns):
            header.setSectionResizeMode(index, column.resize_mode)
            if column.width is not None:
                self.table.setColumnWidth(index, column.width)
