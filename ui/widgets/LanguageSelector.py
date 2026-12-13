"""Language selection button for the application toolbar."""

import logging

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QAction, QCursor, QIcon
from PySide6.QtWidgets import QMenu, QToolButton

from constants import FLAGS_DIR
from core.TranslationManager import get_translator, tr
from ui.Stylesheet import ICON_SIZE_LARGE

logger = logging.getLogger(__name__)


class LanguageSelector(QToolButton):
    """
    Language selection button with dropdown menu.

    Displays current language flag and provides a menu to switch
    between available languages.

    Signals:
        language_changed: Emitted when user selects a new language (str: language_code)
    """

    language_changed = Signal(str)

    def __init__(
        self, available_languages: list[str], parent: QToolButton | None = None
    ) -> None:
        super().__init__(parent)

        self._current_lang: str | None = None
        self._actions: dict[str, QAction] = {}
        self._menu = QMenu(self)

        self._setup_ui()

        if not available_languages:
            logger.warning("No languages available")
        for code in available_languages:
            self._add_language_action(code)

    def _setup_ui(self) -> None:
        self.setObjectName("language-selector")
        self.setMenu(self._menu)
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setIconSize(QSize(ICON_SIZE_LARGE, ICON_SIZE_LARGE))
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))

    def _add_language_action(self, code: str) -> None:
        action = QAction(QIcon(str(FLAGS_DIR / f"{code}.png")), self.language_label(code), self)
        action.triggered.connect(lambda checked=False, lang=code: self.select_language(lang))

        self._menu.addAction(action)
        self._actions[code] = action

    @staticmethod
    def language_label(code: str) -> str:
        """
        Build the menu label of a language, with its coverage when partial.

        Args:
            code: Language code (e.g., 'de_DE')

        Returns:
            Native language name, followed by its coverage if incomplete
        """
        translator = get_translator()
        name = translator.get_language_name(code)
        coverage = translator.get_coverage(code)

        if coverage >= translator.FULL_COVERAGE:
            return name
        return tr("widget.language_selector.partial", language=name, coverage=coverage)

    def select_language(self, code: str) -> bool:
        """Show a language and notify the change; False if unknown or already shown."""
        if not self.show_language(code):
            return False

        self.language_changed.emit(code)
        logger.info(f"Language selected: {code}")
        return True

    def show_language(self, code: str) -> bool:
        """Show a language without notifying it; False if unknown or already shown."""
        if code not in self._actions:
            logger.warning(f"Invalid language code: {code}")
            return False

        if self._current_lang == code:
            return False

        self._current_lang = code
        self.setIcon(self._actions[code].icon())
        return True

    # ========================================
    # Translation Support
    # ========================================

    def retranslate_ui(self) -> None:
        self.setToolTip(tr("widget.language_selector.tooltip"))

        for code, action in self._actions.items():
            action.setText(self.language_label(code))
