"""Checkboxes letting the user move on despite validation warnings or errors."""

from collections.abc import Iterable

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QWidget

from core.InstallationConfig import ValidationOptions
from core.Rules import RuleViolation
from core.TranslationManager import tr
from ui.Stylesheet import SPACING_SMALL


class ValidationOverrides(QWidget):
    """Right-aligned "ignore warnings" and "ignore errors" checkboxes, saved with the step options.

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
        self._warning_count = 0
        self._error_count = 0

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

    def show_counts(self, violations: Iterable[RuleViolation]) -> None:
        """Show how many of these violations are warnings and errors next to the checkboxes."""
        violations = list(violations)
        self._warning_count = sum(violation.is_warning for violation in violations)
        self._error_count = sum(violation.is_error for violation in violations)
        self.retranslate()

    def load_state(self, options: ValidationOptions) -> None:
        """Restore both checkboxes from the options of the step."""
        self._chk_ignore_errors.setChecked(options.ignore_errors)
        self._chk_ignore_warnings.setChecked(options.ignore_warnings)

    def save_state(self, options: ValidationOptions) -> None:
        """Store both checkboxes in the options of the step."""
        options.ignore_errors = self._chk_ignore_errors.isChecked()
        options.ignore_warnings = self._chk_ignore_warnings.isChecked()

    def retranslate(self) -> None:
        """Update the checkbox labels after a language change."""
        self._chk_ignore_warnings.setText(self._label(self._warnings_key, self._warning_count))
        self._chk_ignore_errors.setText(self._label(self._errors_key, self._error_count))

    @staticmethod
    def _label(key: str, count: int) -> str:
        return f"{tr(key)} ({count})" if count else tr(key)
