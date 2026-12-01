"""Settings of the standalone synchronization tool, kept apart from the application ones."""

from PySide6.QtCore import QSettings

from constants import (
    MOD_SYNC_DEFAULT_LANGUAGE,
    MOD_SYNC_LANGUAGE_SETTING,
    MOD_SYNC_SETTINGS_APPLICATION,
    MOD_SYNC_SETTINGS_ORGANIZATION,
)
from core.TranslationManager import get_supported_languages


def open_sync_settings() -> QSettings:
    """Open the settings of the tool: options of its dialog and its own UI language."""
    return QSettings(MOD_SYNC_SETTINGS_ORGANIZATION, MOD_SYNC_SETTINGS_APPLICATION)


def read_sync_language(settings: QSettings) -> str:
    """
    Return the UI language of the tool, independent from the application one.

    A language no longer supported falls back to the default, like a missing one.
    """
    language = str(settings.value(MOD_SYNC_LANGUAGE_SETTING, MOD_SYNC_DEFAULT_LANGUAGE, str))
    supported_codes = {code for code, _ in get_supported_languages()}

    return language if language in supported_codes else MOD_SYNC_DEFAULT_LANGUAGE
