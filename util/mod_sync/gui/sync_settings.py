"""Settings of the standalone synchronization tool, kept apart from the application ones."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QSettings

from core.TranslationManager import get_supported_languages
from util.mod_sync.constants import MOD_SYNC_ARCHIVES_DIR, MOD_SYNC_LANGUAGE_SETTING
from util.mod_sync.models.sync_result import ModFilter, SyncConfig

# Settings of the standalone tool, apart from the application ones: its own UI
# language, English until one is chosen
MOD_SYNC_SETTINGS_ORGANIZATION = "BWS-EE"
MOD_SYNC_SETTINGS_APPLICATION = "ModSync"
MOD_SYNC_DEFAULT_LANGUAGE = "en_US"


def open_sync_settings() -> QSettings:
    """Open the settings of the tool: its options and its own UI language."""
    return QSettings(MOD_SYNC_SETTINGS_ORGANIZATION, MOD_SYNC_SETTINGS_APPLICATION)


def read_sync_language(settings: QSettings) -> str:
    """
    Return the UI language of the tool, independent from the application one.

    A language no longer supported falls back to the default, like a missing one.
    """
    language = str(settings.value(MOD_SYNC_LANGUAGE_SETTING, MOD_SYNC_DEFAULT_LANGUAGE, str))
    supported_codes = {code for code, _ in get_supported_languages()}

    return language if language in supported_codes else MOD_SYNC_DEFAULT_LANGUAGE


@dataclass
class ToolSettings:
    """Options of the tool kept between sessions, edited in its settings dialog.

    Attributes:
        archives_dir: Chosen archives directory; empty for the default one
        github_token: Token raising the GitHub API rate limit; empty for none
        create_new: Whether new LCC mods get a definition
        skip_new_without_files: Whether a new mod waits for a source providing its files
    """

    archives_dir: str = ""
    github_token: str = ""
    create_new: bool = True
    skip_new_without_files: bool = True

    @classmethod
    def load(cls, settings: QSettings) -> ToolSettings:
        return cls(
            archives_dir=str(settings.value("archives_dir", "")),
            github_token=str(settings.value("github_token", "")),
            create_new=settings.value("create_new", True, type=bool),
            skip_new_without_files=settings.value("skip_new_without_files", True, type=bool),
        )

    def save(self, settings: QSettings) -> None:
        settings.setValue("archives_dir", self.archives_dir)
        settings.setValue("github_token", self.github_token)
        settings.setValue("create_new", self.create_new)
        settings.setValue("skip_new_without_files", self.skip_new_without_files)

    @property
    def archives_path(self) -> Path:
        """Archives directory a run uses: the chosen one, or the default one."""
        return Path(self.archives_dir) if self.archives_dir.strip() else MOD_SYNC_ARCHIVES_DIR

    def build_config(self, tp2_names: frozenset[str] = frozenset()) -> SyncConfig:
        """Configuration of a run processing the given mods; none given lists them all."""
        return SyncConfig(
            archives_dir=self.archives_path,
            github_token=self.github_token or None,
            create_new=self.create_new,
            skip_new_without_files=self.skip_new_without_files,
            mod_filter=ModFilter(tp2_names=tp2_names),
        )
