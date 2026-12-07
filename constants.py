import os
from pathlib import Path
import sys

# ============================================================================
# APPLICATION
# ============================================================================

APP_NAME = "Big World Setup - Next Generation"
APP_VERSION = "0.9.11-beta"
APP_ORG = "Selphira"

DATA_SCHEMA_VERSION = "1.0"

DOWNLOAD_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

# ============================================================================
# APPLICATION FOLDERS
# ============================================================================

# Portable storage is anchored to the application, never to the launch directory.
PROJECT_ROOT: Path = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
)
RESOURCE_ROOT: Path = PROJECT_ROOT
LOCALES_DIR: Path = RESOURCE_ROOT / "i18n"
SCHEMAS_DIR: Path = RESOURCE_ROOT / "validation" / "schemas"

TOOLS_DIR = RESOURCE_ROOT / "tools"
SEVEN_Z_PATH = TOOLS_DIR / "7z.exe"

RESOURCES_DIR = RESOURCE_ROOT / "resources"
FLAGS_DIR = RESOURCES_DIR / "flags"
ICONS_DIR = RESOURCES_DIR / "icons"
APP_ICON_FILE = ICONS_DIR / "bws.png"
THEMES_DIR = RESOURCES_DIR / "themes"

# ============================================================================
# CATALOGUE
# ============================================================================

# Catalogue shipped with the application, read only; a downloaded catalogue
# has the same parts (see core.CatalogueLocation)
BASE_CATALOGUE_DIR: Path = RESOURCE_ROOT / "data"
CATALOGUE_MODS_DIR_NAME = "mods"
CATALOGUE_GAMES_DIR_NAME = "games"
CATALOGUE_RULES_DIR_NAME = "rules"
CATALOGUE_VERSION_FILE_NAME = "data_version.json"

# Run from the sources, the application reads data/ only and never downloads
# the catalogue, unless this environment variable is set to "1"
CATALOGUE_UPDATE_ENVIRONMENT_VARIABLE = "BWS_NG_CATALOGUE_UPDATE"
CATALOGUE_UPDATE_ENABLED: bool = (
    getattr(sys, "frozen", False)
    or os.environ.get(CATALOGUE_UPDATE_ENVIRONMENT_VARIABLE) == "1"
)

# Games a mod can be installed on, in the order the application presents them
SUPPORTED_GAMES = ("bgee", "sod", "bg2ee", "eet", "iwdee", "pstee")

# Sections of rules, as named by the rule files of the catalogue and the
# "rules" section of a mod definition
DEPENDENCY_RULES = "dependencies"
INCOMPATIBILITY_RULES = "incompatibilities"
ORDER_RULES = "order"
RULE_SECTIONS = (DEPENDENCY_RULES, INCOMPATIBILITY_RULES, ORDER_RULES)

# Origin markers of the rules mod_sync generates from the INI file and the TP2
# of a mod: mod_sync replaces these rules only, the others of a definition are manual
INI_RULE_ORIGIN = "ini"
TP2_RULE_ORIGIN = "tp2"

# ============================================================================
# GENERATED FILES
# ============================================================================

# Every file generated outside the game folders and the folders chosen by the
# user lives under VAR_DIR, one subdirectory per lifecycle (docs/fichiers-generes.md).
# The environment variable relocates it as a whole, e.g. for tests.
VAR_DIR_ENVIRONMENT_VARIABLE = "BWS_NG_VAR_DIR"
VAR_DIR: Path = (
    Path(os.environ[VAR_DIR_ENVIRONMENT_VARIABLE]).resolve()
    if os.environ.get(VAR_DIR_ENVIRONMENT_VARIABLE)
    else PROJECT_ROOT / "var"
)

# Kept: never deleted by the application
USER_DIR: Path = VAR_DIR / "user"
STATE_FILE: Path = USER_DIR / "state.json"
UI_SETTINGS_FILE: Path = USER_DIR / "settings.ini"
CUSTOM_MODS_DIR: Path = USER_DIR / "mods"
ARCHIVE_REGISTRY_FILE: Path = USER_DIR / "archives.json"

# Replaceable by the next update; its transaction directories are created in
# VAR_DIR, on the same volume
DOWNLOADED_CATALOGUE_DIR: Path = VAR_DIR / "catalogue"

# Kept until the run is closed
CURRENT_RUN_DIR: Path = VAR_DIR / "runs" / "current"
INSTALLATION_JOURNAL_FILE: Path = CURRENT_RUN_DIR / "installation-run.json"

# Diagnostic archive of each closed run, kept without limit
RUN_HISTORY_DIR: Path = VAR_DIR / "runs" / "history"

# Rebuilt when missing; localized caches are written "<prefix>_<language>.json"
CACHE_DIR: Path = VAR_DIR / "cache"
APP_UPDATE_CHECK_FILE: Path = CACHE_DIR / "last_update_check.json"

LOG_DIR: Path = VAR_DIR / "logs"
LOG_FILE_NAME = "bws_ng.log"

# The log file keeps INFO and above, and DEBUG too when this environment variable is "1"
DEBUG_LOG_ENVIRONMENT_VARIABLE = "BWS_NG_DEBUG"
DEBUG_LOG_ENABLED: bool = os.environ.get(DEBUG_LOG_ENVIRONMENT_VARIABLE) == "1"

# Outputs of the development tools (validation reports, mod_sync caches),
# never read by the application
DEV_DIR: Path = VAR_DIR / "dev"

# ============================================================================
# WEIDU
# ============================================================================

# Mod delivering the WeiDU binary, prepared before every sequence
WEIDU_MOD_ID = "weidu64"
WEIDU_SETUP_PREFIX = "setup-"
TP2_EXTENSION = ".tp2"
# Delimiters of a WeiDU string, the next one used when the text holds the previous
WEIDU_STRING_DELIMITERS = ("~", '"', "%", "~~~~~")
# Installation history WeiDU keeps in each game folder
WEIDU_LOG_NAME = "WeiDU.log"
# Languages of a TP2 declaring no LANGUAGE: WeiDU installs it at index 0, whatever
# the language chosen (copy it before changing it)
UNDECLARED_TP2_LANGUAGES = {"all": 0}

# Generated installer registering download-only components in WeiDU.log
DWN_TP2_PREFIX = "bws-dwn-"
# The generated installer declares no LANGUAGE, so WeiDU uses index 0
DWN_TP2_LANGUAGE = "0"

# Single component of a non-WeiDU mod, copying all its files
NON_WEIDU_COMPONENT = "0"

# ============================================================================
# EXTRACTION, BACKUP AND RESTORATION
# ============================================================================

# Staging directory of the extracted archives, in each game folder
EXTRACT_DIR = "bws-ng-extract"

BACKUP_MANIFEST_VERSION = 1
# Game folders a restoration keeps as they are (saves, portraits)
BACKUP_USER_DIRECTORIES = frozenset({"save", "mpsave", "portraits"})
RESTORE_JOURNAL_FILE = "restore.json"

# ============================================================================
# QUICK INSTALLATION
# ============================================================================

INSTALLATION_TYPE_PAGE_ID = "installation_type"
QUICK_INSTALL_PAGE_ID = "quick_install"
QUICK_MODE_OPTION = "quick_mode"
QUICK_INSTALL_START_OPTION = "start_requested"
QUICK_INSTALL_LEFT_OUT_OPTION = "left_out_mods"
QUICK_INSTALL_SET_ASIDE_OPTION = "set_aside_entries"

# ============================================================================
# NETWORK
# ============================================================================

DOWNLOAD_TIMEOUT_SECONDS = 30

# ============================================================================
# FILES EXCHANGED WITH THE USER
# ============================================================================

# Selections and install orders exported by the user, and WeiDU logs imported
JSON_FILE_FILTER = "JSON Files (*.json);;All Files (*.*)"
WEIDU_LOG_FILE_FILTER = "WeiDU Log (WeiDU.log);;Log Files (*.log)"
# Installation diagnostic exported by the user
DIAGNOSTIC_FILE_SUFFIX = ".zip"

# ============================================================================
# PROGRESS
# ============================================================================

# Progress bar text while no component is being installed
PROGRESS_IDLE_FORMAT = "%p%"
# Maximum of a progress bar counting percentages
PROGRESS_PERCENT_MAXIMUM = 100
