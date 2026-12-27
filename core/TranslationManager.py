"""Translation management with English fallback for partial languages."""

from collections.abc import Iterator
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QLibraryInfo, QObject, QTranslator, Signal

from constants import LOCALES_DIR
from core.atomic_io import read_json

if TYPE_CHECKING:
    # QtWidgets loads libEGL: imported for typing only, so the core stays usable without a GUI.
    from PySide6.QtWidgets import QApplication

logger = logging.getLogger(__name__)

# Languages of the interface: each one has its translations in LOCALES_DIR and its mod cache.
UI_LANGUAGES: tuple[str, ...] = (
    "de_DE",
    "en_US",
    "es_ES",
    "fr_FR",
    "it_IT",
    "ko_KR",
    "pl_PL",
    "ru_RU",
    "zh_CN",
)

# Every language the mods can be installed in, with its native name.
SUPPORTED_LANGUAGES: tuple[tuple[str, str], ...] = (
    ("de_DE", "Deutsch"),
    ("en_US", "English"),
    ("es_ES", "Español"),
    ("fr_FR", "Français"),
    ("it_IT", "Italiano"),
    ("ko_KR", "한국어"),
    ("pl_PL", "Polski"),
    ("ru_RU", "Русский"),
    ("zh_CN", "中文"),
    ("cs_CZ", "Čeština"),
    ("fo_FO", "Føroyskt"),
    ("ja_JP", "日本語"),
    ("la_LA", "Latina"),
    ("nl_NL", "Nederlands"),
    ("pt_BR", "Português (Brasil)"),
    ("pt_PT", "Português (Portugal)"),
    ("sv_SE", "Svenska"),
    ("tr_TR", "Türkçe"),
    ("zh_TW", "繁體中文"),
)


def get_supported_languages() -> list[tuple[str, str]]:
    """Return the codes and names of every mod language, interface ones first."""
    return list(SUPPORTED_LANGUAGES)


class TranslationManager(QObject):
    """
    Manages application translations with automatic fallback support.

    Every language file is flattened once at load time into dotted keys
    (``page.title``) mapping to non-empty texts: an empty text counts as
    missing and falls back to English, as it does in the coverage.

    The flattened tables are never modified after loading, and switching
    language only rebinds a string, so lookups from worker threads need no lock.
    """

    language_changed = Signal(str)

    LOCALES_DIR: Path = LOCALES_DIR
    DEFAULT_LANGUAGE = "fr_FR"
    REFERENCE_LANGUAGE = "en_US"
    METADATA_SECTION = "_metadata"
    FULL_COVERAGE = 100

    def __init__(self, app: "QApplication | None") -> None:
        """Initialize translation manager."""
        super().__init__()
        self._app = app
        self._qt_translator = QTranslator()
        self._current_language = self.DEFAULT_LANGUAGE
        self._translations: dict[str, dict[str, str]] = {}
        self._coverages: dict[str, int] = {}
        self._language_names = dict(SUPPORTED_LANGUAGES)

        self._load_all_languages()

    # ========================================
    # Loading
    # ========================================

    def _load_all_languages(self) -> None:
        """Load all available translation files from locales directory."""
        if not self.LOCALES_DIR.exists():
            logger.warning(f"Locales directory not found: {self.LOCALES_DIR}")
            return

        for filepath in self.LOCALES_DIR.glob("*.json"):
            self._load_language(filepath.stem, filepath)

        self._compute_coverages()

    def _load_language(self, code: str, filepath: Path) -> None:
        """Load and flatten one language translation file."""
        try:
            translations = read_json(filepath)
        except json.JSONDecodeError as e:
            logger.error(f"Invalid JSON in {code}: {e}")
            return
        except Exception as e:
            logger.exception(f"Error loading {code}: {e}")
            return

        self._translations[code] = dict(self._flatten(translations))
        logger.info(f"Loaded language: {code}")

    @classmethod
    def _flatten(cls, node: dict[str, Any], prefix: str = "") -> Iterator[tuple[str, str]]:
        """Yield the dotted key of every non-empty text, metadata excluded."""
        for name, value in node.items():
            if not prefix and name == cls.METADATA_SECTION:
                continue
            if isinstance(value, dict):
                yield from cls._flatten(value, f"{prefix}{name}.")
            elif isinstance(value, str) and value:
                yield f"{prefix}{name}", value

    def _compute_coverages(self) -> None:
        """Compute the coverage of every loaded language relative to English."""
        reference = self._translations.get(self.REFERENCE_LANGUAGE)
        if reference is None:
            logger.warning(f"Reference language not loaded: {self.REFERENCE_LANGUAGE}")
            return

        for code, translations in self._translations.items():
            translated_keys = reference.keys() & translations.keys()
            self._coverages[code] = (
                self.FULL_COVERAGE * len(translated_keys) // len(reference)
                if reference
                else self.FULL_COVERAGE
            )

    # ========================================
    # Languages
    # ========================================

    @property
    def current_language(self) -> str:
        """Get current language code."""
        return self._current_language

    def get_available_languages(self) -> list[str]:
        """Return list of loaded language codes."""
        return list(self._translations)

    def get_coverage(self, code: str) -> int:
        """
        Get the share of the English texts a language translates.

        Args:
            code: Language code (e.g., 'de_DE')

        Returns:
            Percentage rounded down, so that only a complete language reaches 100
        """
        return self._coverages.get(code, 0)

    def get_language_name(self, code: str) -> str:
        """
        Get display name for a language code.

        Args:
            code: Language code (e.g., 'en_US')

        Returns:
            Display name or code itself if not found
        """
        return self._language_names.get(code, code)

    def set_language(self, code: str) -> bool:
        """
        Set current language.

        Args:
            code: Language code to set

        Returns:
            True if language was changed, False otherwise
        """
        if code not in self._translations:
            logger.warning(f"Language not available: {code}")
            return False

        self._set_ui_language(code)

        if self._current_language == code:
            return False

        old_language = self._current_language
        self._current_language = code
        self.language_changed.emit(code)
        logger.info(f"Language changed from {old_language} to {code}")
        return True

    def _set_ui_language(self, code: str) -> None:
        self._app.removeTranslator(self._qt_translator)
        self._qt_translator.load(
            f"qt_{code}", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
        )
        self._app.installTranslator(self._qt_translator)

    # ========================================
    # Texts
    # ========================================

    def get(self, key: str, **kwargs) -> str:
        """
        Get translated text for a key with optional formatting.

        Args:
            key: Translation key (dot notation for nested keys)
            **kwargs: Variables for string formatting

        Returns:
            Translated and formatted text, or the key itself when no language has it
        """
        language = self._current_language
        text = self._translations.get(language, {}).get(key)

        if text is None and language != self.REFERENCE_LANGUAGE:
            text = self._translations.get(self.REFERENCE_LANGUAGE, {}).get(key)
            if text is not None:
                logger.debug(f"Using fallback {self.REFERENCE_LANGUAGE} for key: {key}")

        if text is None:
            logger.warning(f"Missing translation: {key}")
            return key

        return self._format_translation(text, key, kwargs)

    def get_all_languages(self, key: str, **kwargs) -> dict[str, str]:
        """
        Get the formatted text of a key in each interface language translating it.

        Used for data storing its own translations: a language without the key
        is left out rather than filled with a fallback text.

        Args:
            key: Translation key (dot notation for nested keys)
            **kwargs: Variables for string formatting

        Returns:
            Texts indexed by language code, in interface language order
        """
        texts = {}
        for code in UI_LANGUAGES:
            text = self._translations.get(code, {}).get(key)
            if text is not None:
                texts[code] = self._format_translation(text, key, kwargs)

        if not texts:
            logger.warning(f"Missing translation: {key}")
        return texts

    @staticmethod
    def _format_translation(text: str, key: str, kwargs: dict[str, Any]) -> str:
        """
        Format translation text with provided variables.

        Args:
            text: Translation text to format
            key: Original key (for error reporting)
            kwargs: Formatting variables

        Returns:
            Formatted text, or the raw text when formatting fails
        """
        if not kwargs:
            return text

        try:
            return text.format(**kwargs)
        except KeyError as e:
            logger.warning(f"Missing variable in '{key}': {e}")
            return text
        except Exception as e:
            logger.error(f"Error formatting '{key}': {e}")
            return text


# The singleton is created by main.py before any worker thread starts.
_translator_instance: TranslationManager | None = None


def get_translator(app: "QApplication | None" = None) -> TranslationManager:
    """Get or create the application-wide TranslationManager."""
    global _translator_instance

    if _translator_instance is None:
        _translator_instance = TranslationManager(app)

    return _translator_instance


def tr(key: str, **kwargs) -> str:
    """
    Convenience function for getting translations.

    Args:
        key: Translation key
        **kwargs: Variables for string formatting

    Returns:
        Translated and formatted text
    """
    return get_translator().get(key, **kwargs)
