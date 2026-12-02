"""Checkboxes letting the user move on despite validation warnings or errors."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QWidget

from core.StateManager import StateManager
from core.TranslationManager import tr
from ui.Stylesheet import SPACING_SMALL

IGNORE_WARNINGS_OPTION = "ignore_warnings"
IGNORE_ERRORS_OPTION = "ignore_errors"


class ValidationOverrides(QWidget):
    """Right-aligned "ignore warnings" and "ignore errors" checkboxes, saved as page options.

    Signals:
        changed: Emitted when either checkbox is toggled
    """

    changed = Signal()

    def __init__(
        self, warnings_key: str, errors_key: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._warnings_key = warnings_key
        self._errors_key = errors_key

        self._chk_ignore_warnings = QCheckBox()
        self._chk_ignore_warnings.stateChanged.connect(self.changed)
        self._chk_ignore_errors = QCheckBox()
        self._chk_ignore_errors.stateChanged.connect(self.changed)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING_SMALL)
        layout.addStretch()
        layout.addWidget(self._chk_ignore_warnings)
        layout.addWidget(self._chk_ignore_errors)

        self.retranslate()

    def blocks(self, has_errors: bool, has_warnings: bool) -> bool:
        """Whether validation problems that are not ignored forbid moving on."""
        return (has_errors and not self._chk_ignore_errors.isChecked()) or (
            has_warnings and not self._chk_ignore_warnings.isChecked()
        )

    def load_state(self, state_manager: StateManager, page_id: str) -> None:
        """Restore both checkboxes from the page options."""
        self._chk_ignore_errors.setChecked(
            state_manager.get_page_option(page_id, IGNORE_ERRORS_OPTION, False)
        )
        self._chk_ignore_warnings.setChecked(
            state_manager.get_page_option(page_id, IGNORE_WARNINGS_OPTION, False)
        )

    def save_state(self, state_manager: StateManager, page_id: str) -> None:
        """Store both checkboxes in the page options."""
        state_manager.set_page_option(
            page_id, IGNORE_ERRORS_OPTION, self._chk_ignore_errors.isChecked()
        )
        state_manager.set_page_option(
            page_id, IGNORE_WARNINGS_OPTION, self._chk_ignore_warnings.isChecked()
        )

    def retranslate(self) -> None:
        """Update the checkbox labels after a language change."""
        self._chk_ignore_warnings.setText(tr(self._warnings_key))
        self._chk_ignore_errors.setText(tr(self._errors_key))
