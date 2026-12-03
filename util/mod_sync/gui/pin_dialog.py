"""Dialog pinning a mod to a GitHub branch or commit, or to an archive link."""

from __future__ import annotations

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QLineEdit, QVBoxLayout, QWidget

from core.TranslationManager import get_translator, tr
from ui.Stylesheet import COLOR_ERROR, COLOR_TEXT_UNSELECTED
from util.mod_sync.gui.background_tasks import PinWorker
from util.mod_sync.models.sync_progress import ModEntry
from util.mod_sync.models.sync_result import SyncConfig

# Width of the pin dialog: a GitHub URL and a full commit hash fit in it
MOD_SYNC_PIN_DIALOG_WIDTH = 620


class PinDialog(QDialog):
    """Asks the reference a mod is pinned with, then records the pin in the background.

    The reference of a pinned mod is shown to be edited. The dialog stays
    open while the reference is resolved and cannot be closed meanwhile;
    a reference that cannot be resolved is reported in the dialog, to be
    corrected at once. The dialog is accepted once the pin is recorded.
    """

    def __init__(self, config: SyncConfig, entry: ModEntry, parent: QWidget | None = None):
        super().__init__(parent)
        self.config = config
        self.tp2_name = entry.tp2_name
        self.worker: PinWorker | None = None

        language = get_translator().current_language
        self.setWindowTitle(tr("mod_sync.pin.title", name=entry.name_in(language)))
        self.setMinimumWidth(MOD_SYNC_PIN_DIALOG_WIDTH)

        self.reference_edit = QLineEdit(entry.pin or "")
        self.reference_edit.setClearButtonEnabled(True)
        self.reference_edit.textChanged.connect(self._refresh_buttons)
        help_label = QLabel(tr("mod_sync.pin.help"))
        help_label.setWordWrap(True)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.status_label.hide()

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.pin_button = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.pin_button.setText(tr("mod_sync.pin.confirm"))
        self.buttons.accepted.connect(self._pin)
        self.buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self.reference_edit)
        layout.addWidget(help_label)
        layout.addWidget(self.status_label)
        layout.addWidget(self.buttons)
        self._refresh_buttons()

    @property
    def is_pinning(self) -> bool:
        return self.worker is not None

    def reject(self) -> None:
        # The pin being recorded cannot be cancelled: its thread must end with the dialog
        if not self.is_pinning:
            super().reject()

    # ========================================
    # PIN
    # ========================================

    def _pin(self) -> None:
        """Record the pin in the background; the dialog closes once it is recorded."""
        reference = self.reference_edit.text().strip()
        if not reference or self.is_pinning:
            return

        self._show_status(tr("mod_sync.pin.resolving"), COLOR_TEXT_UNSELECTED)
        self.worker = PinWorker(self.config, self.tp2_name, reference)
        self.worker.done.connect(self._on_pinned)
        self.worker.failed.connect(self._on_pin_failed)
        self.worker.start()
        self._refresh_buttons()

    def _on_pinned(self) -> None:
        self._end_pinning()
        self.accept()

    def _on_pin_failed(self, error: str) -> None:
        self._end_pinning()
        self._show_status(tr("mod_sync.pin.failed", error=error), COLOR_ERROR)
        self._refresh_buttons()
        self.reference_edit.setFocus()

    def _end_pinning(self) -> None:
        # The worker has sent its last signal: its thread is about to end
        self.worker.wait()
        self.worker = None

    # ========================================
    # DISPLAY
    # ========================================

    def _refresh_buttons(self) -> None:
        """Nothing can be edited while the pin is recorded; an empty reference pins nothing."""
        pinning = self.is_pinning
        self.reference_edit.setEnabled(not pinning)
        self.buttons.setEnabled(not pinning)
        self.pin_button.setEnabled(bool(self.reference_edit.text().strip()))

    def _show_status(self, text: str, color: str) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {color};")
        self.status_label.show()
