"""Framed log of an installation, written in real time."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QFrame, QLabel, QPlainTextEdit, QVBoxLayout

from core.TranslationManager import tr
from ui.Stylesheet import COLOR_ERROR, FONT_FAMILIES_MONOSPACE, FONT_SIZE_NORMAL, SPACING_SMALL

# Stream of the WeiDU output carrying its errors
STDERR_STREAM = "stderr"

# The WeiDU output arrives in many small pieces: they are written together at this interval
OUTPUT_FLUSH_INTERVAL_MS = 100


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

        # WeiDU output waiting to be written, as runs of the same color
        self._pending_output: list[tuple[str, str | None]] = []
        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.setInterval(OUTPUT_FLUSH_INTERVAL_MS)
        self._flush_timer.timeout.connect(self._write_pending_output)

    def append(self, text: str, color: str | None = None, newline: bool = True) -> None:
        """Append text after the WeiDU output already received."""
        self._write_pending_output()
        self._write(text, color, newline)

    def append_stream(self, text: str, stream_type: str) -> None:
        """Append WeiDU output; its error stream stands out.

        The pieces are written together shortly after, in the order received.
        """
        color = COLOR_ERROR if stream_type == STDERR_STREAM else None
        pending = self._pending_output
        if pending and pending[-1][1] == color:
            pending[-1] = (pending[-1][0] + text, color)
        else:
            pending.append((text, color))

        if not self._flush_timer.isActive():
            self._flush_timer.start()

    def _write_pending_output(self) -> None:
        self._flush_timer.stop()
        pending, self._pending_output = self._pending_output, []
        for text, color in pending:
            self._write(text, color, newline=False)

    def _write(self, text: str, color: str | None, newline: bool) -> None:
        """Write at the end, following it only when the view already shows the end.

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

    def clear(self) -> None:
        self._flush_timer.stop()
        self._pending_output.clear()
        self._text.clear()

    def text(self) -> str:
        self._write_pending_output()
        return self._text.toPlainText()

    def end_position(self) -> int:
        """Position of the next character written, to come back to it later."""
        self._write_pending_output()
        return self._text.document().characterCount() - 1

    def show_position(self, position: int) -> None:
        """Scroll to a position returned by end_position."""
        cursor = self._text.textCursor()
        cursor.setPosition(min(position, self.end_position()))
        self._text.setTextCursor(cursor)
        self._text.ensureCursorVisible()

    def retranslate(self) -> None:
        self._title.setText(tr("page.installation.lbl_log"))
