"""Running downloads, one row each: archive, progress, size and speed."""

from PySide6.QtWidgets import QGridLayout, QLabel, QProgressBar, QWidget

from core.DownloadManager import DownloadProgress
from core.File import format_size
from core.TranslationManager import tr
from ui.Stylesheet import SPACING_MEDIUM, SPACING_SMALL

# Columns of a transfer row
NAME_COLUMN, BAR_COLUMN, DETAIL_COLUMN = range(3)


class TransferList(QWidget):
    """Rows of the downloads in progress; a row disappears when its download ends.

    Hidden while no download runs.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self._layout = QGridLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setHorizontalSpacing(SPACING_MEDIUM)
        self._layout.setVerticalSpacing(SPACING_SMALL)
        self._layout.setColumnStretch(BAR_COLUMN, 1)
        self._rows: dict[str, tuple[QLabel, QProgressBar, QLabel]] = {}
        self._next_row = 0

        self.hide()

    def show_progress(self, mod_id: str, progress: DownloadProgress) -> None:
        """Add the row of a download, or update it."""
        _name, bar, detail = self._rows.get(mod_id) or self._add_row(mod_id, progress)
        bar.setValue(int(progress.progress_percent))
        detail.setText(self._detail_text(progress))

    def remove(self, mod_id: str) -> None:
        """Drop the row of an ended download."""
        widgets = self._rows.pop(mod_id, None)
        for widget in widgets or ():
            self._layout.removeWidget(widget)
            widget.deleteLater()
        self.setVisible(bool(self._rows))

    def clear(self) -> None:
        for mod_id in list(self._rows):
            self.remove(mod_id)

    def _add_row(
        self, mod_id: str, progress: DownloadProgress
    ) -> tuple[QLabel, QProgressBar, QLabel]:
        archive = progress.archive_info
        name = QLabel(archive.filename or archive.mod_id)
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setTextVisible(False)
        detail = QLabel()

        # Rows of ended downloads are removed: a new one goes below every existing one.
        self._layout.addWidget(name, self._next_row, NAME_COLUMN)
        self._layout.addWidget(bar, self._next_row, BAR_COLUMN)
        self._layout.addWidget(detail, self._next_row, DETAIL_COLUMN)
        self._next_row += 1

        self._rows[mod_id] = (name, bar, detail)
        self.show()
        return self._rows[mod_id]

    @staticmethod
    def _detail_text(progress: DownloadProgress) -> str:
        received = format_size(progress.bytes_received)
        speed = format_size(int(progress.speed_bps))
        if progress.bytes_total <= 0:
            return tr(
                "page.quick_install.transfer_unknown_size", received=received, speed=speed
            )
        return tr(
            "page.quick_install.transfer",
            received=received,
            total=format_size(progress.bytes_total),
            speed=speed,
        )
