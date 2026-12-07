"""Folder or file selector widget with validation and visual feedback."""

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from core.TranslationManager import tr
from core.validators.FolderValidator import ExistingFolderValidator, FolderValidator
from ui.Stylesheet import COLOR_ERROR, COLOR_SUCCESS, ICON_ERROR, ICON_SIZE_SMALL, ICON_SUCCESS

# Width of the browse button
BUTTON_WIDTH_SMALL = 100

# Wait after the last key before validating a typed path: a game folder check reads the disk
VALIDATION_DEBOUNCE_DELAY_MS = 300


class FolderSelector(QWidget):
    """Universal folder selector with pluggable validators and visual feedback.

    Provides a labeled text input with browse button and validation.
    Given a file filter, it selects a file instead of a folder.
    Visual indicators (checkmark/warning) show validation state.

    A typed path is validated once the typing pauses; a path set by the program,
    and any pending one read by a caller, is validated at once.

    Signals:
        validation_changed: Emitted when validation state changes (bool: is_valid)
    """

    validation_changed = Signal(bool)

    def __init__(
        self,
        label_key: str,
        select_title_key: str,
        validator: FolderValidator | None = None,
        text_args: dict[str, str] | None = None,
        parent: QWidget | None = None,
        file_filter: str | None = None,
    ) -> None:
        """Initialize folder selector.

        Args:
            label_key: Translation key for label
            select_title_key: Translation key for dialog title
            validator: Validator instance (defaults to ExistingFolderValidator)
            text_args: Values inserted in the label and the dialog title (e.g. the game name)
            parent: Parent widget
            file_filter: Filter of the files offered; None selects a folder
        """
        super().__init__(parent)

        self.validator = validator or ExistingFolderValidator()
        self._label_key = label_key
        self._select_title_key = select_title_key
        self._text_args = text_args or {}
        self._file_filter = file_filter
        self._is_valid = False
        self._error_message = ""
        self._path_is_valid: bool = False
        self._path_error_message: str = ""
        self._external_error_message: str = ""
        self._valid_icon = self._create_text_icon(ICON_SUCCESS, QColor(COLOR_SUCCESS))
        self._error_icon = self._create_text_icon(ICON_ERROR, QColor(COLOR_ERROR))

        self._validation_timer = QTimer(self)
        self._validation_timer.setSingleShot(True)
        self._validation_timer.setInterval(VALIDATION_DEBOUNCE_DELAY_MS)
        self._validation_timer.timeout.connect(self._validate_path)

        self._create_widgets()

        self.browse_btn.clicked.connect(self._on_browse_clicked)  # type: ignore[attr-defined]
        self.path_input.textChanged.connect(self._validation_timer.start)  # type: ignore[attr-defined]
        # Shows the error as soon as the mouse enters the field
        self.path_input.enterEvent = self._on_input_hover

    # ========================================
    # UI CREATION
    # ========================================

    def _create_widgets(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 5, 0, 5)
        layout.setSpacing(5)

        self.label = QLabel()
        layout.addWidget(self.label)

        self.path_input = QLineEdit()
        self.path_input.setPlaceholderText(tr(self._placeholder_key))

        # Validation indicator inside the field
        self.icon_action = QAction(self.path_input)
        self.path_input.addAction(self.icon_action, QLineEdit.ActionPosition.LeadingPosition)

        self.browse_btn = QPushButton(tr("button.browse"))
        self.browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.browse_btn.setFixedWidth(BUTTON_WIDTH_SMALL)

        input_layout = QHBoxLayout()
        input_layout.setSpacing(5)
        input_layout.addWidget(self.path_input, 1)
        input_layout.addWidget(self.browse_btn)
        layout.addLayout(input_layout)

    # ========================================
    # EVENT HANDLERS
    # ========================================

    def _on_browse_clicked(self) -> None:
        start_dir = self.path_input.text() or str(Path.home())
        title = tr(self._select_title_key, **self._text_args)

        if self._file_filter is None:
            path = QFileDialog.getExistingDirectory(self, title, start_dir)
        else:
            path, _ = QFileDialog.getOpenFileName(self, title, start_dir, self._file_filter)
        if path:
            self.set_path(path)

    def _on_input_hover(self, event) -> None:
        if not self._is_valid and self._error_message:
            # Slightly above the bottom of the field
            tooltip_pos = self.path_input.mapToGlobal(self.path_input.rect().bottomLeft())
            tooltip_pos.setY(tooltip_pos.y() - 10)

            QToolTip.showText(tooltip_pos, self._error_message, self.path_input)

    # ========================================
    # VALIDATION
    # ========================================

    def _validate_path(self) -> None:
        self._validation_timer.stop()
        self._path_is_valid, self._path_error_message = self.validator.validate(
            self.path_input.text()
        )
        self._apply_validation_result()
        self.validation_changed.emit(self._is_valid)

    def _validate_pending_path(self) -> None:
        """Validate a typed path still waiting for its delay, before its result is read."""
        if self._validation_timer.isActive():
            self._validate_path()

    def _apply_validation_result(self) -> None:
        self._is_valid = self._path_is_valid and not self._external_error_message
        self._error_message = (
            self._external_error_message if self._path_is_valid else self._path_error_message
        )

        self.icon_action.setToolTip(self._error_message)
        self.path_input.setToolTip(self._error_message)

        if not self.path_input.text():
            self.icon_action.setIcon(QIcon())
        elif self._is_valid:
            self.icon_action.setIcon(self._valid_icon)
        else:
            self.icon_action.setIcon(self._error_icon)

    # ========================================
    # PUBLIC API
    # ========================================

    def retranslate_ui(self) -> None:
        """Update all translatable UI elements."""
        self.label.setText(tr(self._label_key, **self._text_args))
        self.browse_btn.setText(tr("button.browse"))
        self.path_input.setPlaceholderText(tr(self._placeholder_key))

    @property
    def _placeholder_key(self) -> str:
        if self._file_filter is None:
            return "widget.select_folder_placeholder"
        return "widget.select_file_placeholder"

    def get_path(self) -> str:
        """Currently selected path."""
        self._validate_pending_path()
        return self.path_input.text()

    def set_path(self, path: str) -> None:
        """Set the path and validate it at once."""
        self.path_input.setText(path)
        self._validate_path()

    def is_valid(self) -> bool:
        """Whether the path passes its validation and has no contextual error."""
        self._validate_pending_path()
        return self._is_valid

    def is_path_valid(self) -> bool:
        """Return local validity, independently of relationships with other folders."""
        self._validate_pending_path()
        return self._path_is_valid

    def set_external_error(self, message: str) -> None:
        """Display a contextual error without replacing the local validation result."""
        if message == self._external_error_message:
            return

        self._external_error_message = message
        self._apply_validation_result()
        self.validation_changed.emit(self._is_valid)

    def get_error_message(self) -> str:
        """Current error message, empty when valid."""
        return self._error_message

    # ========================================
    # UTILITY METHODS
    # ========================================

    @staticmethod
    def _create_text_icon(text: str, color: QColor) -> QIcon:
        """Icon drawing a character in the given color."""
        pixmap = QPixmap(ICON_SIZE_SMALL, ICON_SIZE_SMALL)
        pixmap.fill(Qt.GlobalColor.transparent)

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        font = QFont()
        font.setPixelSize(ICON_SIZE_SMALL - 4)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(color)

        painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, text)
        painter.end()

        return QIcon(pixmap)
