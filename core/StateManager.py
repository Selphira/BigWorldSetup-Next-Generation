"""Hybrid state management system for UI preferences and application state."""

from dataclasses import asdict, dataclass, field
import logging
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QSettings

from constants import (
    ARCHIVE_REGISTRY_FILE,
    CACHE_DIR,
    STATE_FILE,
    UI_SETTINGS_FILE,
    WEIDU_MOD_ID,
)
from core.ArchiveRegistry import ArchiveRecord, ArchiveRegistry, ArchiveSource
from core.atomic_io import read_json_object, write_json_atomic
from core.CatalogueLocation import CatalogueLocation
from core.ComponentReference import IndexManager
from core.GameManager import GameManager
from core.ModManager import ModManager
from core.RuleManager import RuleManager
from core.validators.FolderRelationshipValidator import FolderRelationshipValidator

logger = logging.getLogger(__name__)


@dataclass
class InstallationState:
    """Installation configuration persisted in the state file."""

    version: str = "1.0"
    configuration: dict[str, Any] = field(
        default_factory=lambda: {
            "selected_game": None,
            "selected_components": [],
            "game_folders": {},
            "download_folder": None,
            "backup_folder": None,
            "languages_order": [],
            "install_order": {},
        }
    )

    def to_dict(self) -> dict[str, Any]:
        """Convert to a JSON-serializable dictionary."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "InstallationState":
        """Rebuild the state, keeping the defaults of missing settings.

        Sections other than the configuration, such as the former
        "installation" one, are ignored.
        """
        state = cls()
        state.version = data.get("version", "1.0")
        state.configuration.update(data.get("configuration", {}))
        return state


class StateManager:
    """Application state: UI preferences in QSettings, installation configuration in JSON.

    Also owns the lazily built catalogue managers (games, mods, rules) and the
    archive registry.
    """

    STATE_FILE: Path = STATE_FILE
    ARCHIVE_REGISTRY_FILE: Path = ARCHIVE_REGISTRY_FILE
    UI_SETTINGS_FILE: Path = UI_SETTINGS_FILE
    BACKUP_SUFFIX = ".backup"
    SUPPORTED_VERSION = "1.0"

    # QSettings configuration: an INI file kept with the portable user data
    UI_LANGUAGE_SETTING = "ui/language"
    UI_CATEGORIES_COLLAPSED_SETTING = "ui/selection_categories_collapsed"

    def __init__(self) -> None:
        self.settings = QSettings(str(self.UI_SETTINGS_FILE), QSettings.Format.IniFormat)
        self.installation_state = self._load_installation_state()
        self._catalogue: CatalogueLocation | None = None
        self._game_manager: GameManager | None = None
        self._mod_manager: ModManager | None = None
        self._rule_manager: RuleManager | None = None
        self._archive_registry: ArchiveRegistry | None = None
        self._reset_workflow_callback: Callable[[], None] | None = None

    # ========================================
    # UI PREFERENCES (QSettings)
    # ========================================

    def get_ui_language(self) -> str:
        """Return the UI language code (e.g. "fr_FR")."""
        return str(self.settings.value(self.UI_LANGUAGE_SETTING, "fr_FR", str))

    def set_ui_language(self, code: str) -> None:
        """Set the UI language code (e.g. "fr_FR")."""
        self.settings.setValue(self.UI_LANGUAGE_SETTING, code)
        logger.info(f"UI language set to: {code}")

    def has_ui_language(self) -> bool:
        """Tell whether the user already chose the UI language (False on first launch)."""
        return self.settings.contains(self.UI_LANGUAGE_SETTING)

    def get_ui_current_page(self) -> str:
        """Return the identifier of the current page."""
        return str(self.settings.value("ui/current_page", "", str))

    def set_ui_current_page(self, page_id: str) -> None:
        """Set the identifier of the current page."""
        self.settings.setValue("ui/current_page", page_id)
        logger.info(f"UI current page set to: {page_id}")

    def get_ui_categories_collapsed(self) -> bool:
        """Tell whether the category panel of the selection page shows only its icons."""
        return bool(self.settings.value(self.UI_CATEGORIES_COLLAPSED_SETTING, False, bool))

    def set_ui_categories_collapsed(self, collapsed: bool) -> None:
        """Remember whether the category panel of the selection page is collapsed."""
        self.settings.setValue(self.UI_CATEGORIES_COLLAPSED_SETTING, collapsed)
        logger.debug(f"Category panel collapsed: {collapsed}")

    # ========================================
    # INSTALLATION CONFIGURATION (JSON)
    # ========================================

    def set_selected_game(self, game_code: str) -> None:
        """Set the selected game code (e.g. "bgee")."""
        self.installation_state.configuration["selected_game"] = game_code
        logger.debug(f"Selected game: {game_code}")

    def get_selected_game(self) -> str | None:
        """Return the selected game code, or None."""
        return self.installation_state.configuration.get("selected_game")

    def set_selected_components(self, components: list[str]) -> None:
        """Set the references of the selected components."""
        self.installation_state.configuration["selected_components"] = components
        logger.debug(f"Selected components: {components}")

    def get_selected_components(self) -> list[str]:
        """Return a copy of the references of the selected components."""
        selected = self.installation_state.configuration.get("selected_components")
        return selected.copy() if isinstance(selected, list) else []

    def set_install_order(self, install_order: dict[int, list[str]]) -> None:
        """Set the installation order of all sequences.

        Maps each sequence index to its ordered "mod_id:comp_key" references,
        e.g. {0: ["mod1:comp1", "mod2:comp3"], 1: ["mod3:comp2"]}.
        """
        self.installation_state.configuration["install_order"] = install_order.copy()
        logger.debug(f"Install order set for {len(install_order)} sequence(s)")

    def get_install_order(self) -> dict[int, list[str]]:
        """Return the installation order by sequence index; empty when none is set.

        Sequence indices are converted back to int, as JSON stores them as strings.
        """
        install_order = self.installation_state.configuration.get("install_order", {})
        return {int(seq_idx): order_list for seq_idx, order_list in install_order.items()}

    def sort_by_install_order(self, mod_ids: set[str]) -> list[str]:
        """Sort mods in the order they are prepared for the installation.

        WeiDU comes first, then each mod at its first planned component across
        the sequences. Mods absent from the installation order come last, by id.
        """
        install_order = self.get_install_order()
        ordered_mod_ids = [WEIDU_MOD_ID] + [
            reference.partition(":")[0]
            for seq_idx in sorted(install_order)
            for reference in install_order[seq_idx]
            if reference
        ]

        # Mod ids are matched without case, as the catalogue looks them up.
        ranks: dict[str, int] = {}
        for mod_id in ordered_mod_ids:
            ranks.setdefault(mod_id.lower(), len(ranks))

        unordered_rank = len(ranks)
        return sorted(
            mod_ids, key=lambda mod_id: (ranks.get(mod_id.lower(), unordered_rank), mod_id)
        )

    def get_archive_registry(self) -> ArchiveRegistry:
        """Return the archive registry, loaded on first access."""
        if self._archive_registry is None:
            self._archive_registry = ArchiveRegistry.load(self.ARCHIVE_REGISTRY_FILE)
        return self._archive_registry

    def add_custom_archive(self, mod_id: str, archive_path: Path) -> None:
        """Associate a user archive with a mod; its hash is checked before use."""
        self.get_archive_registry().put(
            ArchiveRecord.unverified(mod_id, archive_path, ArchiveSource.MANUAL)
        )

    def get_custom_archive(self, mod_id: str) -> Path | None:
        """Get custom archive path for a mod."""
        record = self._manual_record(mod_id)
        return record.archive_path if record else None

    def has_custom_archive(self, mod_id: str) -> bool:
        """Check if mod has a custom archive."""
        return self._manual_record(mod_id) is not None

    def remove_custom_archive(self, mod_id: str) -> None:
        """Remove custom archive association."""
        if self._manual_record(mod_id) is not None:
            self.get_archive_registry().remove(mod_id)

    def _manual_record(self, mod_id: str) -> ArchiveRecord | None:
        record = self.get_archive_registry().get(mod_id)
        if record is None or record.source is not ArchiveSource.MANUAL:
            return None
        return record

    def set_page_option(self, page: str, option: str, value: Any) -> None:
        """Set an option of a page; None removes it."""
        key = f"{page}_{option}"
        if value is not None:
            self.installation_state.configuration[key] = value
        else:
            self.installation_state.configuration.pop(key, None)

    def get_page_option(self, page: str, option: str, default: Any) -> Any:
        """Return an option of a page, or default when it is not set."""
        key = f"{page}_{option}"
        return self.installation_state.configuration.get(key, default)

    def set_game_folders(self, folders: dict[str, Any]) -> None:
        """Set the game folders, by folder key."""
        self.installation_state.configuration["game_folders"] = folders.copy()
        logger.debug(f"Game folders updated: {folders}")

    def get_game_folders(self) -> dict[str, Any]:
        """Return a copy of the game folders, by folder key."""
        return self.installation_state.configuration.get("game_folders", {}).copy()

    def get_game_path(self, game_code: str) -> Path | None:
        """Return the first configured folder matching one of the game's folder keys.

        None when the game is unknown or has no configured folder.
        """
        game = self.get_game_manager().get(game_code)
        if not game:
            return None

        folder_keys = game.get_folder_keys()
        for folder_key, path in self.get_game_folders().items():
            if folder_key in folder_keys:
                return Path(path)

        return None

    def get_game_executable(self) -> Path | None:
        """Return the executable launching the selected game once installed.

        It is looked up in the folder of the last sequence; None when it cannot be found.
        """
        game_manager = self.get_game_manager()
        game = game_manager.get(self.get_selected_game())
        if game is None:
            return None
        folder = self.get_game_path(game.sequences[-1].game)
        if folder is None:
            return None
        return game_manager.find_executable(game, folder)

    def get_game_paths(self, game_code: str) -> list[Path]:
        """Return the configured folders of a game, in the order of its folder keys.

        One per folder key (two for EET); empty when the game is unknown or has
        none configured.
        """
        game = self.get_game_manager().get(game_code)
        if not game:
            return []

        game_folders = self.get_game_folders()
        return [
            Path(game_folders[folder_key])
            for folder_key in game.get_folder_keys()
            if game_folders.get(folder_key)
        ]

    def set_backup_folder(self, folder: str) -> None:
        """Set the backup folder."""
        self.installation_state.configuration["backup_folder"] = folder
        logger.debug(f"Backup folder: {folder}")

    def get_backup_folder(self) -> str | None:
        """Return the backup folder, or None."""
        return self.installation_state.configuration.get("backup_folder")

    def set_download_folder(self, folder: str) -> None:
        """Set the download folder."""
        self.installation_state.configuration["download_folder"] = folder
        logger.debug(f"Download folder: {folder}")

    def get_download_folder(self) -> str | None:
        """Return the download folder, or None."""
        return self.installation_state.configuration.get("download_folder")

    def set_languages_order(self, languages: list[str]) -> None:
        """Set the preferred order of the mod languages."""
        self.installation_state.configuration["languages_order"] = languages.copy()
        logger.debug(f"Languages order: {languages}")

    def get_languages_order(self) -> list[str]:
        """Return a copy of the preferred order of the mod languages."""
        return self.installation_state.configuration.get("languages_order", []).copy()

    def initialize_languages_order(self, languages: list[str]) -> None:
        """Initialize the mod languages order once, from the UI language.

        The order then belongs to the user: a later change of the UI language
        never alters it. It is saved at once so that the next launch keeps it.
        Languages are the supported codes, in display order.
        """
        if self.get_languages_order():
            return

        ui_language = self.get_ui_language()
        self.set_languages_order(
            [ui_language, *(code for code in languages if code != ui_language)]
        )
        self.save_state()
        logger.info(f"Languages order initialized from UI language {ui_language}")

    # ========================================
    # STATE PERSISTENCE
    # ========================================

    def _load_installation_state(self) -> InstallationState:
        """Load the state file, then its backup; defaults when neither is readable."""
        for path in (
            self.STATE_FILE,
            self.STATE_FILE.with_name(self.STATE_FILE.name + self.BACKUP_SUFFIX),
        ):
            try:
                state = self._read_state(path)
                logger.info("Installation state loaded from %s", path)
                return state
            except FileNotFoundError:
                continue
            except (OSError, ValueError, TypeError) as error:
                logger.warning("Cannot load state from %s: %s", path, error)
        return InstallationState()

    @classmethod
    def _read_state(cls, path: Path) -> InstallationState:
        data = read_json_object(path)
        if data.get("version") != cls.SUPPORTED_VERSION or not isinstance(
            data.get("configuration"), dict
        ):
            raise ValueError("Invalid or unsupported installation state")
        return InstallationState.from_dict(data)

    def save_state(self) -> bool:
        """Atomically persist state, retaining the last readable version."""
        try:
            try:
                previous = self._read_state(self.STATE_FILE)
            except (OSError, ValueError, TypeError):
                previous = None
            if previous is not None:
                backup = self.STATE_FILE.with_name(self.STATE_FILE.name + self.BACKUP_SUFFIX)
                write_json_atomic(backup, previous.to_dict())
            write_json_atomic(self.STATE_FILE, self.installation_state.to_dict())
            logger.info("State saved successfully")
            return True
        except Exception:
            logger.exception("Error saving state")
            return False

    # ========================================
    # UTILITIES
    # ========================================

    def set_reset_workflow_callback(self, callback: Callable[[], None]) -> None:
        """Set the callback that reloads all pages when the workflow is reset."""
        self._reset_workflow_callback = callback

    def reset_workflow(self) -> None:
        """Reset the entire workflow (clear state + reload all pages)."""
        logger.info("Workflow reset requested")

        # Clear all workflow data, the in-memory selection and its violations included
        self.installation_state.configuration["selected_components"].clear()
        self.installation_state.configuration["install_order"].clear()
        indexes = IndexManager.get_indexes()
        indexes.clear_selection()
        indexes.clear_selection_violations()
        indexes.clear_order_violations()

        # Clear page-specific options
        prefixes = ("mod_selection_", "install_order_", "installation_")
        configuration = self.installation_state.configuration
        for key in [k for k in configuration if k.startswith(prefixes)]:
            configuration.pop(key)

        # Trigger MainWindow reset callback
        if self._reset_workflow_callback:
            self._reset_workflow_callback()
        else:
            logger.warning("No reset workflow callback registered")

    def get_game_manager(self) -> GameManager:
        """Return the game manager, built on first access."""
        if self._game_manager is None:
            self._game_manager = GameManager(self._active_catalogue().games_dir)
            logger.debug("GameManager initialized")

        return self._game_manager

    def get_mod_manager(self) -> ModManager:
        """Return the mod manager, built on first access."""
        if self._mod_manager is None:
            self._mod_manager = ModManager(
                mods_dir=self._active_catalogue().mods_dir, cache_dir=CACHE_DIR
            )
            logger.debug("ModManager initialized")

        return self._mod_manager

    def get_rule_manager(self) -> RuleManager:
        """Return the rule manager, built on first access."""
        if self._rule_manager is None:
            self._rule_manager = RuleManager(
                self.get_mod_manager(), rules_dir=self._active_catalogue().rules_dir
            )
            logger.debug("RuleManager initialized")
        return self._rule_manager

    def _active_catalogue(self) -> CatalogueLocation:
        if self._catalogue is None:
            self._catalogue = CatalogueLocation.active()
        return self._catalogue

    def is_valid_state(self) -> bool:
        """Tell whether the selected game and all its folders are configured and usable."""
        game_manager = self.get_game_manager()
        game_def = game_manager.get(self.get_selected_game())
        if not game_def:
            return False

        folders = [self.get_backup_folder(), self.get_download_folder()]
        game_folders = self.get_game_folders()
        for game_code in game_def.sequence_games():
            game = game_manager.get(game_code)
            if not game:
                return False
            for folder_key in game.get_folder_keys():
                path = game_folders.get(folder_key)
                if not path:
                    return False
                folders.append(path)

        if not all(path and Path(path).exists() for path in folders):
            return False
        return FolderRelationshipValidator().validate(folders)[0]
