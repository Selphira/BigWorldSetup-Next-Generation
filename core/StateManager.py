"""Application state: UI preferences and the persisted installation configuration."""

import logging
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSettings

from constants import STATE_FILE, UI_SETTINGS_FILE
from core.atomic_io import read_json_object, write_json_atomic
from core.ComponentReference import IndexManager
from core.InstallationConfig import InstallationConfig

logger = logging.getLogger(__name__)


class StateManager:
    """Application state: UI preferences in QSettings, installation configuration in JSON.

    The options of the steps are read and changed on `config` directly.
    """

    STATE_FILE: Path = STATE_FILE
    UI_SETTINGS_FILE: Path = UI_SETTINGS_FILE
    BACKUP_SUFFIX = ".backup"
    SUPPORTED_VERSION = "1.0"

    # QSettings configuration: an INI file kept with the portable user data
    UI_LANGUAGE_SETTING = "ui/language"
    UI_CATEGORIES_COLLAPSED_SETTING = "ui/selection_categories_collapsed"

    def __init__(self) -> None:
        self.settings = QSettings(str(self.UI_SETTINGS_FILE), QSettings.Format.IniFormat)
        # Content of the state file as last read or written; None when it is not valid
        self._saved_state: dict[str, Any] | None = None
        self.config = self._load_config()

    # ========================================
    # UI PREFERENCES (QSettings)
    # ========================================

    def get_ui_language(self) -> str:
        """Return the UI language code (e.g. "fr_FR")."""
        return str(self.settings.value(self.UI_LANGUAGE_SETTING, "fr_FR", str))

    def set_ui_language(self, code: str) -> None:
        """Set the UI language code (e.g. "fr_FR")."""
        self._set_setting(self.UI_LANGUAGE_SETTING, code)
        logger.info(f"UI language set to: {code}")

    def has_ui_language(self) -> bool:
        """Tell whether the user already chose the UI language (False on first launch)."""
        return self.settings.contains(self.UI_LANGUAGE_SETTING)

    def get_ui_current_page(self) -> str:
        """Return the identifier of the current page."""
        return str(self.settings.value("ui/current_page", "", str))

    def set_ui_current_page(self, page_id: str) -> None:
        """Set the identifier of the current page."""
        self._set_setting("ui/current_page", page_id)
        logger.info(f"UI current page set to: {page_id}")

    def get_ui_categories_collapsed(self) -> bool:
        """Tell whether the category panel of the selection page shows only its icons."""
        return bool(self.settings.value(self.UI_CATEGORIES_COLLAPSED_SETTING, False, bool))

    def set_ui_categories_collapsed(self, collapsed: bool) -> None:
        """Remember whether the category panel of the selection page is collapsed."""
        self._set_setting(self.UI_CATEGORIES_COLLAPSED_SETTING, collapsed)
        logger.debug(f"Category panel collapsed: {collapsed}")

    def _set_setting(self, key: str, value: object) -> None:
        """Write a preference to disk at once: a crash must not lose it."""
        self.settings.setValue(key, value)
        self.settings.sync()

    # ========================================
    # INSTALLATION CONFIGURATION (JSON)
    # ========================================

    def set_selected_game(self, game_code: str) -> None:
        """Set the selected game code (e.g. "bgee")."""
        self.config.selected_game = game_code
        logger.debug(f"Selected game: {game_code}")

    def get_selected_game(self) -> str | None:
        """Return the selected game code, or None."""
        return self.config.selected_game

    def set_selected_components(self, components: list[str]) -> None:
        """Set the references of the selected components."""
        self.config.selected_components = components

    def get_selected_components(self) -> list[str]:
        """Return a copy of the references of the selected components."""
        return self.config.selected_components.copy()

    def set_install_order(self, install_order: dict[int, list[str]]) -> None:
        """Set the installation order of all sequences.

        Maps each sequence index to its ordered "mod_id:comp_key" references,
        e.g. {0: ["mod1:comp1", "mod2:comp3"], 1: ["mod3:comp2"]}.
        """
        self.config.install_order = install_order.copy()
        logger.debug(f"Install order set for {len(install_order)} sequence(s)")

    def get_install_order(self) -> dict[int, list[str]]:
        """Return a copy of the installation order by sequence index; empty when none is set."""
        return self.config.install_order.copy()

    def set_game_folders(self, folders: dict[str, Any]) -> None:
        """Set the game folders, by folder key."""
        self.config.game_folders = folders.copy()
        logger.debug(f"Game folders updated: {folders}")

    def get_game_folders(self) -> dict[str, Any]:
        """Return a copy of the game folders, by folder key."""
        return self.config.game_folders.copy()

    def set_backup_folder(self, folder: str) -> None:
        """Set the backup folder."""
        self.config.backup_folder = folder
        logger.debug(f"Backup folder: {folder}")

    def get_backup_folder(self) -> str | None:
        """Return the backup folder, or None."""
        return self.config.backup_folder

    def set_download_folder(self, folder: str) -> None:
        """Set the download folder."""
        self.config.download_folder = folder
        logger.debug(f"Download folder: {folder}")

    def get_download_folder(self) -> str | None:
        """Return the download folder, or None."""
        return self.config.download_folder

    def set_languages_order(self, languages: list[str]) -> None:
        """Set the preferred order of the mod languages."""
        self.config.languages_order = languages.copy()
        logger.debug(f"Languages order: {languages}")

    def get_languages_order(self) -> list[str]:
        """Return a copy of the preferred order of the mod languages."""
        return self.config.languages_order.copy()

    def initialize_languages_order(self, languages: list[str]) -> None:
        """Initialize the mod languages order once, from the UI language.

        The order then belongs to the user: a later change of the UI language
        never alters it, and languages supported since are only added at its end.
        It is saved at once so that the next launch keeps it.
        Languages are the supported codes, in display order.
        """
        if order := self.get_languages_order():
            if new_languages := [code for code in languages if code not in order]:
                self.set_languages_order([*order, *new_languages])
                self.save_state()
                logger.info(f"Languages added to the languages order: {new_languages}")
            return

        ui_language = self.get_ui_language()
        self.set_languages_order(
            [ui_language, *(code for code in languages if code != ui_language)]
        )
        self.save_state()
        logger.info(f"Languages order initialized from UI language {ui_language}")

    def reset_workflow(self) -> None:
        """Forget the selection, the order and the step options, in memory as in the state.

        The selection indexes and their violations are cleared too; the pages
        then load the state again.
        """
        logger.info("Workflow reset requested")
        self.config.reset_workflow()

        indexes = IndexManager.get_indexes()
        indexes.clear_selection()
        indexes.clear_selection_violations()
        indexes.clear_order_violations()

    # ========================================
    # STATE PERSISTENCE
    # ========================================

    def _load_config(self) -> InstallationConfig:
        """Load the state file, then its backup; defaults when neither is readable."""
        self._saved_state = None
        for path in (self.STATE_FILE, self._backup_file()):
            try:
                config = self._read_state(path)
                logger.info("Installation state loaded from %s", path)
                if path == self.STATE_FILE:
                    self._saved_state = self._state_document(config)
                return config
            except FileNotFoundError:
                continue
            except (OSError, ValueError, TypeError) as error:
                logger.warning("Cannot load state from %s: %s", path, error)
        return InstallationConfig()

    @classmethod
    def _read_state(cls, path: Path) -> InstallationConfig:
        data = read_json_object(path)
        if data.get("version") != cls.SUPPORTED_VERSION or not isinstance(
            data.get("configuration"), dict
        ):
            raise ValueError("Invalid or unsupported installation state")
        return InstallationConfig.from_dict(data["configuration"])

    @classmethod
    def _state_document(cls, config: InstallationConfig) -> dict[str, Any]:
        return {"version": cls.SUPPORTED_VERSION, "configuration": config.to_dict()}

    def save_state(self) -> bool:
        """Atomically persist state, retaining the last valid version as backup.

        The previous content is known from the last read or write, so the file
        is not read again; when it was not valid, the backup is left as is.
        """
        try:
            current = self._state_document(self.config)
            if self._saved_state is not None:
                write_json_atomic(self._backup_file(), self._saved_state)
            write_json_atomic(self.STATE_FILE, current)
            self._saved_state = current
            logger.info("State saved successfully")
            return True
        except Exception:
            logger.exception("Error saving state")
            return False

    def _backup_file(self) -> Path:
        return self.STATE_FILE.with_name(self.STATE_FILE.name + self.BACKUP_SUFFIX)
