"""Banner above the table: reminder while a run goes on, then its summary."""

from __future__ import annotations

from collections import Counter

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QToolButton, QWidget

from core.TranslationManager import tr
from ui.ButtonIcons import button_icon
from ui.Stylesheet import COLOR_BACKGROUND_ACCENTED, SPACING_MEDIUM, SPACING_SMALL
from util.mod_sync.models.sync_result import SyncStats, SyncStatus


class RunSummaryBanner(QFrame):
    """Reminder that the rules are written at the end of a run, then the counts of the run.

    Either can be closed; the reminder comes back with the next run.

    Signals:
        errors_requested: The table should show the mods ending in error
    """

    errors_requested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._stats: SyncStats | None = None
        self._notice = False
        self.setStyleSheet(f"RunSummaryBanner {{ background: {COLOR_BACKGROUND_ACCENTED}; }}")

        self._text_label = QLabel()
        self._text_label.setWordWrap(True)
        self.errors_button = QPushButton()
        self.errors_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.errors_button.clicked.connect(self.errors_requested)
        self._close_button = QToolButton()
        self._close_button.setAutoRaise(True)
        self._close_button.setIcon(button_icon("fa6s.xmark"))
        self._close_button.clicked.connect(self.dismiss)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(SPACING_MEDIUM, SPACING_SMALL, SPACING_SMALL, SPACING_SMALL)
        layout.addWidget(self._text_label, 1)
        layout.addWidget(self.errors_button)
        layout.addWidget(self._close_button)

        self.hide()

    def show_notice(self) -> None:
        """Remind, while a run goes on, that its rules are only written at its end."""
        self._stats = None
        self._notice = True
        self.retranslate_ui()
        self.show()

    def show_summary(self, stats: SyncStats) -> None:
        """Sum up an ended run."""
        self._stats = stats
        self._notice = False
        self.retranslate_ui()
        self.show()

    def dismiss(self) -> None:
        self._stats = None
        self._notice = False
        self.hide()

    def retranslate_ui(self) -> None:
        self._close_button.setToolTip(tr("mod_sync.banner.close"))
        self.errors_button.setText(tr("mod_sync.banner.show_errors"))
        if self._notice:
            self._text_label.setText(tr("mod_sync.banner.rules_notice"))
            self.errors_button.hide()
        if self._stats is None:
            return

        counts = Counter(result.status for result in self._stats.results)
        summary = " · ".join(
            tr(f"mod_sync.summary.{status.value}", count=counts[status])
            for status in SyncStatus
            if counts[status]
        ) or tr("mod_sync.banner.nothing_processed")
        ending_key = (
            "mod_sync.banner.stopped" if self._stats.stopped else "mod_sync.banner.done"
        )
        self._text_label.setText(tr(ending_key, summary=summary))
        self.errors_button.setVisible(bool(counts[SyncStatus.ERROR]))
