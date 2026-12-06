"""Framed log of an installation, written in real time."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QFrame, QLabel, QPlainTextEdit, QVBoxLayout

from core.TranslationManager import tr
from ui.Stylesheet import COLOR_ERROR, FONT_FAMILIES_MONOSPACE, FONT_SIZE_NORMAL, SPACING_SMALL

# Stream of the WeiDU output carrying its errors
STDERR_STREAM = "stderr"


class InstallationLogPanel(QFrame):
    """Titled, read-only log in a monospace font, following its end while it is shown."""

    def __init__(self) -> None:
        super().__init__()
        self.setFrameShape(QFrame.Shape.StyledPanel)

        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSpacing(SPACING_SMALL)
        layout.setContentsMargins(0, 0, 0, 0)

        self._title = QLabel()
        self._title.setObjectName("section-title")
        layout.addWidget(self._title)

        self._text = QPlainTextEdit()
        self._text.setReadOnly(True)
        font = QFont()
        font.setFamilies(FONT_FAMILIES_MONOSPACE)
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPointSize(FONT_SIZE_NORMAL)
        self._text.setFont(font)
        layout.addWidget(self._text, stretch=1)

    def append(self, text: str, color: str | None = None, newline: bool = True) -> None:
        """Append text, following it only when the view already shows the end.

        A separate cursor writes at the end, so the user's selection and reading
        position stay untouched while they scroll back through the log.
        """
        scrollbar = self._text.verticalScrollBar()
        at_bottom = scrollbar.value() >= scrollbar.maximum()

        cursor = QTextCursor(self._text.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)

        fmt = QTextCharFormat()
        if color:
            fmt.setForeground(QColor(color))

        cursor.insertText(text, fmt)

        if newline and not text.endswith("\n"):
            cursor.insertText("\n", fmt)

        if at_bottom:
            scrollbar.setValue(scrollbar.maximum())

    def append_stream(self, text: str, stream_type: str) -> None:
        """Append WeiDU output as it arrives; its error stream stands out."""
        color = COLOR_ERROR if stream_type == STDERR_STREAM else None
        self.append(text, color, newline=False)

    def clear(self) -> None:
        self._text.clear()

    def text(self) -> str:
        return self._text.toPlainText()

    def end_position(self) -> int:
        """Position of the next character written, to come back to it later."""
        return self._text.document().characterCount() - 1

    def show_position(self, position: int) -> None:
        """Scroll to a position returned by end_position."""
        cursor = self._text.textCursor()
        cursor.setPosition(min(position, self.end_position()))
        self._text.setTextCursor(cursor)
        self._text.ensureCursorVisible()

    def retranslate(self) -> None:
        self._title.setText(tr("page.installation.lbl_log"))
