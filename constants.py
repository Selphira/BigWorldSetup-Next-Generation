import os
from pathlib import Path
import sys

from PySide6.QtCore import Qt

# ============================================================================
# APPLICATION METADATA
# ============================================================================

APP_NAME = "Big World Setup - Next Generation"
APP_VERSION = "0.9.11-beta"
# Pre-release suffix ranks in version comparison; unknown suffixes rank 0
VERSION_SUFFIX_PRIORITY = {"alpha": 1, "beta": 2, "rc": 3}
VERSION_RELEASE_PRIORITY = 4
APP_ORG = "Selphira"

DATA_SCHEMA_VERSION = "1.0"

# ============================================================================
# PATHS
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
# Replaceable by the next update; its transaction directories are created in
# VAR_DIR, on the same volume
DOWNLOADED_CATALOGUE_DIR: Path = VAR_DIR / "catalogue"
# Kept until the run is closed
CURRENT_RUN_DIR: Path = VAR_DIR / "runs" / "current"
# Diagnostic archive of each closed run, kept without limit
RUN_HISTORY_DIR: Path = VAR_DIR / "runs" / "history"
# Rebuilt when missing
CACHE_DIR: Path = VAR_DIR / "cache"
LOG_DIR: Path = VAR_DIR / "logs"
# Outputs of the development tools (validation reports, mod_sync caches),
# never read by the application
DEV_DIR: Path = VAR_DIR / "dev"
# util.unsorted_components: report of one game, "<prefix><game id>.html" in DEV_DIR
UNSORTED_COMPONENTS_REPORT_PREFIX = "unsorted-components-"

# Resource directories
RESOURCES_DIR = RESOURCE_ROOT / "resources"
FLAGS_DIR = RESOURCES_DIR / "flags"
ICONS_DIR = RESOURCES_DIR / "icons"
APP_ICON_FILE = ICONS_DIR / "bws.png"
THEMES_DIR = RESOURCES_DIR / "themes"
# Look shared by the application and its standalone tools: Qt style and theme folder
APP_QT_STYLE = "Fusion"
DEFAULT_THEME = "lcc"

# mod_sync: definitions it writes, default directory of the archives it
# downloads, files it extracts from them to read the TP2 and the INI, cache of
# the LCC pages with the minimal delay between two downloads, date and source
# of the last successful check of each mod, and the minimal delay between two
# GitHub checks (keeps runs under the API rate limit)
MOD_SYNC_DEFINITIONS_DIR: Path = BASE_CATALOGUE_DIR / CATALOGUE_MODS_DIR_NAME
MOD_SYNC_DEV_DIR: Path = DEV_DIR / "mod_sync"
MOD_SYNC_ARCHIVES_DIR: Path = MOD_SYNC_DEV_DIR / "archives"
MOD_SYNC_EXTRACTED_DIR: Path = MOD_SYNC_DEV_DIR / "extracted"
MOD_SYNC_LCC_CACHE_DIR: Path = MOD_SYNC_DEV_DIR / "lcc"
MOD_SYNC_LCC_REFRESH_INTERVAL_HOURS = 24.0
MOD_SYNC_SOURCE_CHECKS_FILE: Path = MOD_SYNC_DEV_DIR / "source_checks.json"
MOD_SYNC_RULE_REPORT_FILE: Path = MOD_SYNC_DEV_DIR / "rules_report.json"
MOD_SYNC_GITHUB_CHECK_INTERVAL_HOURS = 24.0
# Weasel Mods: package pages read for the published version, and the delay
# allowed for the page and for the HEAD request on its archive
MOD_SYNC_WEASEL_CHECK_INTERVAL_HOURS = 24.0
MOD_SYNC_WEASEL_TIMEOUT_SECONDS = 30
# Archive downloads: delay before each retry after a transient failure
# (network, timeout, HTTP 5xx or 429); a refused request is never retried
MOD_SYNC_DOWNLOAD_RETRY_DELAYS_SECONDS: tuple[float, ...] = (2.0, 5.0)
# Exit code of the command line run stopped by Ctrl+C, the shell convention for SIGINT
MOD_SYNC_STOPPED_EXIT_CODE = 130
# Mods downloaded from a GitHub commit: maintainer file kept out of data/,
# which is published as a whole
MOD_SYNC_GITHUB_RECIPES_FILE = PROJECT_ROOT / "util" / "mod_sync" / "github_recipes.json"
# FORBID_COMPONENT declarations of the TP2 that mean an installation order
MOD_SYNC_ORDER_FORBIDS_FILE = PROJECT_ROOT / "util" / "mod_sync" / "order_forbids.json"
# Settings of the standalone tool, apart from the application ones: its own UI
# language, English until one is chosen
MOD_SYNC_SETTINGS_ORGANIZATION = "BWS-EE"
MOD_SYNC_SETTINGS_APPLICATION = "ModSync"
MOD_SYNC_LANGUAGE_SETTING = "language"
MOD_SYNC_DEFAULT_LANGUAGE = "en_US"
# Window layout of the tool, remembered between sessions; the columns are kept
# under a new name since the check column was added
MOD_SYNC_GEOMETRY_SETTING = "window_geometry"
MOD_SYNC_COLUMNS_SETTING = "mod_table_columns"
# Window of the tool: default size, width of its settings dialog and of the games filter
MOD_SYNC_WINDOW_SIZE: tuple[int, int] = (1200, 760)
MOD_SYNC_SETTINGS_DIALOG_WIDTH = 520
MOD_SYNC_GAME_FILTER_WIDTH = 220
# Default widths of the mod table columns but the last one, which stretches
MOD_SYNC_CHECK_COLUMN_WIDTH = 32
# Widths under which the columns cannot be narrowed: name, short columns, message
MOD_SYNC_NAME_COLUMN_MIN_WIDTH = 120
MOD_SYNC_SHORT_COLUMN_MIN_WIDTH = 70
MOD_SYNC_MESSAGE_COLUMN_MIN_WIDTH = 120
# A mod chosen in the search blinks: number of look changes and their interval
MOD_SYNC_FLASH_TOGGLES = 6
MOD_SYNC_FLASH_INTERVAL_MS = 150
MOD_SYNC_NAME_COLUMN_WIDTH = 280
MOD_SYNC_VERSION_COLUMN_WIDTH = 180
MOD_SYNC_SOURCE_COLUMN_WIDTH = 130
MOD_SYNC_STATUS_COLUMN_WIDTH = 110
# Share of the processing of a mod each step stands for, by step (SyncStep
# value): the download of an archive outweighs the rest
MOD_SYNC_STEP_WEIGHTS: dict[str, int] = {
    "source_check": 10,
    "download": 50,
    "hash": 10,
    "extract": 10,
    "parse": 10,
    "merge": 5,
    "save": 5,
}
# Shortest delay between two progress updates of a step sent to the window:
# a download reports every block
MOD_SYNC_PROGRESS_INTERVAL_SECONDS = 0.1

# Scan of the game folders for extracted mods: definition values of a mod
# found there that its TP2 and INI files do not provide
CUSTOM_MOD_CATEGORY = "custom"
CUSTOM_MOD_SAFE = 1
CUSTOM_MOD_DEFAULT_VERSION = "unknown"
# Languages of a TP2 declaring no LANGUAGE, and language of its empty translation
CUSTOM_MOD_DEFAULT_LANGUAGES = {"all": 0}
CUSTOM_MOD_DEFAULT_TRANSLATION_LANGUAGE = "en_US"

# Localized caches are written "<prefix>_<language>.json" in CACHE_DIR
MOD_CACHE_PREFIX = "mods"
RULE_CACHE_PREFIX = "rules"
# Fingerprint of the sources a localized cache was built from, written
# "<prefix><suffix>" in CACHE_DIR once every language cache is written.
# Raise the format version when the content of a cache changes.
LOCALIZED_CACHE_FINGERPRINT_SUFFIX = ".fingerprint.json"
LOCALIZED_CACHE_FORMAT_VERSION = 2
# Build progress (%) reached once sources are loaded, before localization
MOD_CACHE_LOCALIZATION_PROGRESS = 20
RULE_CACHE_LOCALIZATION_PROGRESS = 10
# Origin markers of the rules mod_sync generates from the INI file and the TP2
# of a mod: mod_sync replaces these rules only, the others of a definition are manual
INI_RULE_ORIGIN = "ini"
TP2_RULE_ORIGIN = "tp2"
# Description key of an optional dependency, in place of its rule type
OPTIONAL_DEPENDENCY_DESCRIPTION = "optional"
# Rules generated by a tool get their description at loading from a translation
# key of their origin, by rule type; languages the rule has no text in are filled
RULE_ORIGIN_DESCRIPTION_KEYS: dict[str, dict[str, str]] = {
    INI_RULE_ORIGIN: {"order": "rule.ini_order_description"},
    TP2_RULE_ORIGIN: {
        "dependencies": "rule.tp2_dependency_description",
        "incompatibilities": "rule.tp2_incompatibility_description",
        "order": "rule.tp2_order_description",
        OPTIONAL_DEPENDENCY_DESCRIPTION: "rule.tp2_optional_description",
    },
}

SEVEN_Z_PATH = TOOLS_DIR / "7z.exe"
EXTRACT_DIR = "bws-ng-extract"
# Siblings created by DirectoryMerger while it replaces a destination item
MERGE_TEMPORARY_PREFIX = ".bws-ng-merge-"
INSTALLATION_JOURNAL_FILE: Path = CURRENT_RUN_DIR / "installation-run.json"
INSTALLATION_JOURNAL_FORMAT = 4
ARCHIVE_REGISTRY_FILE: Path = USER_DIR / "archives.json"
ARCHIVE_REGISTRY_FORMAT = 1
# Unreadable persisted files are renamed "<name><suffix><timestamp>" for diagnosis
UNREADABLE_FILE_SUFFIX = ".unreadable-"
UNREADABLE_FILE_STAMP_FORMAT = "%Y%m%d-%H%M%S"
# Selections and install orders exported by the user
JSON_FILE_SUFFIX = ".json"
JSON_FILE_FILTER = "JSON Files (*.json);;All Files (*.*)"
WEIDU_LOG_FILE_FILTER = "WeiDU Log (WeiDU.log);;Log Files (*.log)"
# Installation diagnostic exported by the user, and the entries of its zip archive
DIAGNOSTIC_FILE_PREFIX = "bws-diagnostic-"
DIAGNOSTIC_FILE_SUFFIX = ".zip"
DIAGNOSTIC_FILE_STAMP_FORMAT = "%Y%m%d-%H%M%S"
DIAGNOSTIC_FILE_FILTER = "Zip Archives (*.zip);;All Files (*.*)"
DIAGNOSTIC_SUMMARY_ENTRY = "summary.txt"
DIAGNOSTIC_VERSIONS_ENTRY = "versions.json"
DIAGNOSTIC_PLAN_ENTRY = "plan.json"
# One directory per game folder of the run, numbered from 1 in order of appearance
DIAGNOSTIC_GAME_DIRECTORY = "game-{number}"
DIAGNOSTIC_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
# Archive of a closed run in RUN_HISTORY_DIR: "<date>-<game>-<outcome>.zip", where the
# outcome is the RunOutcome of a finished run or HISTORY_CANCELLED_OUTCOME; a name
# already taken gets a counter before the suffix
HISTORY_FILE_NAME = "{date}-{game}-{outcome}"
HISTORY_FILE_STAMP_FORMAT = "%Y%m%d-%H%M%S"
HISTORY_CANCELLED_OUTCOME = "cancelled"
HISTORY_FILE_COUNTER = "-{number}"

# Extraction: proof of preparation, kept under EXTRACT_DIR of each game folder
EXTRACT_MANIFEST_DIR = ".manifests"
EXTRACT_MANIFEST_FORMAT = 1
# Extraction safety limits, checked against the archive listing before writing
EXTRACT_MAX_UNPACKED_BYTES = 16 * 1024**3
EXTRACT_MAX_ENTRIES = 250_000
EXTRACT_DISK_MARGIN_BYTES = 512 * 1024**2
EXTRACT_TOOL_TIMEOUT_S = 900
# Placeholder replaced by the staging directory in a mod's extraction recipe
EXTRACT_RECIPE_DESTINATION = "{destination}"

# ============================================================================
# TIMING & DELAYS (milliseconds)
# ============================================================================

# Search debounce delay
SEARCH_DEBOUNCE_DELAY = 300

# Wait before showing the dialog of a resolution search: a fast search shows none
RESOLUTION_SEARCH_DIALOG_DELAY_MS = 300

# Collapsible category panel of the selection page: width animation, and the rest
# of the mouse on the collapsed icons before they widen to show the names
CATEGORY_PANEL_ANIMATION_MS = 150
CATEGORY_PANEL_HOVER_DELAY_MS = 250

# Installation and shutdown
PROCESS_STOP_GRACE_MS = 3000
PROCESS_POLL_MS = 50
WORKER_POLL_MS = 100
# Refresh of the live duration of the component being installed
INSTALL_TABLE_TICK_MS = 1000
SHUTDOWN_POLL_MS = 100

# Downloads: inactivity timeout and bounded retries with exponential delay
DOWNLOAD_TRANSFER_TIMEOUT_MS = 60_000
DOWNLOAD_MAX_ATTEMPTS = 3
DOWNLOAD_RETRY_BASE_DELAY_MS = 2_000

# ============================================================================
# COLORS
# ============================================================================

COLOR_BACKGROUND_PRIMARY = "#1e1e1e"
COLOR_BACKGROUND_SECONDARY = "#2a2a2a"
COLOR_BACKGROUND_ACCENTED = "#333333"
COLOR_BACKGROUND_HIGHLIGHT = "#ffff00"
COLOR_BACKGROUND_WARNING = "#7a5f0c"
COLOR_BACKGROUND_ERROR = "#5f2120"

COLOR_ACCENT = "#655949"
COLOR_ACCENT_FOCUS = "Goldenrod"

# Text colors
COLOR_TEXT = "#ffffff"
COLOR_TEXT_UNSELECTED = "#cccccc"
COLOR_TEXT_DISABLED = "#666666"
COLOR_TEXT_HIGHLIGHT = "#000000"

# Status colors
COLOR_STATUS_NONE = "#888888"
COLOR_STATUS_PARTIAL = "#ff9900"
COLOR_STATUS_COMPLETE = "#00cc00"

# Validation colors
COLOR_SUCCESS = "#00cc00"
COLOR_ERROR = "#ff6666"
COLOR_WARNING = "#ffaa00"
COLOR_INFO = "#4aa3ff"

# Progress bars painted in table cells, matching QProgressBar in style.qss
COLOR_PROGRESS_BORDER = "#404040"

# Gray levels that broad-rule violation colors are blended toward
COLOR_BLEND_BROAD_RULE_ROW = 40
COLOR_BLEND_BROAD_RULE_TEXT = 180

# ============================================================================
# ICONS & EMOJIS
# ============================================================================

# Status indicators
ICON_SUCCESS = "✓"
ICON_ERROR = "✗"
ICON_WARNING = "⚠"

# Default fallback icons
ICON_GAME_DEFAULT = "🎮"
ICON_LANGUAGE_DEFAULT = "🌐"

# Font Awesome 6 icons (qtawesome names) of the action and navigation buttons
BUTTON_ICON_START = "fa6s.play"
BUTTON_ICON_PAUSE = "fa6s.pause"
BUTTON_ICON_PAUSE_PENDING = "fa6s.hourglass-half"
BUTTON_ICON_STOP = "fa6s.stop"
BUTTON_ICON_FINISH = "fa6s.check"
BUTTON_ICON_CANCEL = "fa6s.xmark"
BUTTON_ICON_DIAGNOSTIC = "fa6s.file-zipper"
BUTTON_ICON_PREVIOUS = "fa6s.arrow-left"
BUTTON_ICON_NEXT = "fa6s.arrow-right"
# Moves of the selected rows of the install order
BUTTON_ICON_MOVE_TOP = "fa6s.angles-up"
BUTTON_ICON_MOVE_UP = "fa6s.angle-up"
BUTTON_ICON_MOVE_DOWN = "fa6s.angle-down"
BUTTON_ICON_MOVE_BOTTOM = "fa6s.angles-down"
BUTTON_ICON_MOVE_BEFORE = "fa6s.arrow-turn-up"
BUTTON_ICON_MOVE_AFTER = "fa6s.arrow-turn-down"

# ============================================================================
# SIZES & SPACING
# ============================================================================

# Window dimensions
WINDOW_MIN_WIDTH = 1200
WINDOW_MIN_HEIGHT = 800
RESOLUTION_PREVIEW_WIDTH = 720
RESOLUTION_PREVIEW_MAX_VISIBLE_ROWS = 12

# Installation decision dialogs listing WeiDU messages
DECISION_DIALOG_MIN_WIDTH = 700
DECISION_DETAILS_MIN_HEIGHT = 250
# Backup creation and edition dialog
BACKUP_DIALOG_MIN_WIDTH = 400
BACKUP_NOTES_MAX_HEIGHT = 100
# Progress bar text while no component is being installed
PROGRESS_IDLE_FORMAT = "%p%"
# Maximum of a progress bar counting percentages
PROGRESS_PERCENT_MAXIMUM = 100
# Size column text when the size of an archive is unknown
UNKNOWN_SIZE_TEXT = "—"
# Width, in characters, of the rules framing installation log sections
INSTALL_OUTPUT_RULE_WIDTH = 80
# Width of the installation options column, and initial share of the table over the log
INSTALL_OPTIONS_MAX_WIDTH = 200
INSTALL_TABLE_STRETCH = 65
INSTALL_LOG_STRETCH = 35

# Header & Footer heights
HEADER_HEIGHT = 80
FOOTER_HEIGHT = 70

# Button dimensions
BUTTON_WIDTH_STANDARD = 150
BUTTON_WIDTH_SMALL = 100

# Icon sizes
ICON_SIZE_SMALL = 16
ICON_SIZE_MEDIUM = 24
ICON_SIZE_LARGE = 32

# Game button
GAME_BUTTON_HEIGHT = 120
GAME_BUTTON_ICON_SIZE = 64

# Spacing constants
SPACING_TINY = 2
SPACING_SMALL = 5
SPACING_MEDIUM = 10
SPACING_LARGE = 15

# Margin constants
MARGIN_TINY = 5
MARGIN_SMALL = 10
MARGIN_STANDARD = 15

# Transfer column of the download page: progress bar and its start/cancel buttons
TRANSFER_COLUMN_WIDTH = 320
# Status column of the download page; longer statuses are elided
STATUS_COLUMN_WIDTH = 170
TRANSFER_BAR_RADIUS = 5

# Badge constants
BADGE_MIN_WIDTH = 35
BADGE_HEIGHT = 18

# Category panel of the selection page, expanded or collapsed to its icons
CATEGORY_PANEL_EXPANDED_WIDTH = 300
CATEGORY_PANEL_COLLAPSED_WIDTH = 50

# Install order tables: drag handle column and auto-scroll while dragging rows.
# The speed goes geometrically from the slowest to the fastest one: half of the way
# with the depth of the cursor in the margin (full depth past the edge of the table),
# the other half with the time spent scrolling in the same direction.
ORDER_HANDLE_COLUMN_WIDTH = 22
ORDER_HANDLE_ICON = "fa6s.grip-vertical"
ORDER_AUTO_SCROLL_INTERVAL_MS = 30
ORDER_AUTO_SCROLL_MARGIN = 60
ORDER_AUTO_SCROLL_MIN_ROWS_PER_SECOND = 3
ORDER_AUTO_SCROLL_MAX_PIXELS_PER_SECOND = 2400
ORDER_AUTO_SCROLL_DEPTH_SHARE = 0.5
ORDER_AUTO_SCROLL_RAMP_MS = 4000
# Move buttons beside the ordered table
ORDER_MOVE_BUTTON_SIZE = 30
# Violation cards: expanded at once when the selection has at most this many
ORDER_VIOLATION_AUTO_EXPAND_LIMIT = 2
ORDER_VIOLATION_PANEL_MIN_HEIGHT = 120
# Install order target search dialog
ORDER_TARGET_DIALOG_MIN_WIDTH = 520
ORDER_TARGET_DIALOG_MIN_HEIGHT = 420
# Vertical padding of a target row, as set in style.qss (order-target-list)
ORDER_TARGET_ROW_PADDING = 6

# ============================================================================
# FONT SETTINGS
# ============================================================================

FONT_SIZE_NORMAL = 10
# Emoji of a category button
FONT_SIZE_CATEGORY_ICON = 16

# ============================================================================
# FILE SIZE LIMITS
# ============================================================================

MAX_LUA_FILE_SIZE = 10 * 1024 * 1024  # 10 MB
PROCESS_READ_CHUNK_SIZE = 4096

# ============================================================================
# WEIDU
# ============================================================================

# Mod delivering the WeiDU binary, prepared before every sequence
WEIDU_MOD_ID = "weidu64"
# Mods of the WeiDU binary itself, never ordered with the selected components
WEIDU_MOD_IDS = (WEIDU_MOD_ID, "weidu")
# Exit code of a WeiDU run whose components installed with warnings
WEIDU_EXIT_WARNINGS = 3
# Distinct diagnostic lines kept for one component of a DEBUG file
DEBUG_MESSAGES_LIMIT = 200
WEIDU_SETUP_PREFIX = "setup-"
TP2_EXTENSION = ".tp2"
# Delimiters of a WeiDU string, the next one used when the text holds the previous
WEIDU_STRING_DELIMITERS = ("~", '"', "%", "~~~~~")
# Clauses a REQUIRE_PREDICATE may expand to before its requirements are skipped
TP2_PREDICATE_MAX_CLAUSES = 16
# Notation of a component METADATA, "AFTER = mod1, mod2; BEFORE = mod3": clauses,
# key and value, mods of a value
TP2_METADATA_CLAUSE_SEPARATORS = ";\n"
TP2_METADATA_KEY_SEPARATOR = "="
TP2_METADATA_MOD_SEPARATOR = ","
# Nested INCLUDE files followed before the deeper ones are skipped
TP2_INCLUDE_MAX_DEPTH = 8
# Folder listings kept to find TP2 files regardless of case, across parses
TP2_FOLDER_LISTINGS_CACHE_SIZE = 4096
# Installation history WeiDU keeps in each game folder
WEIDU_LOG_NAME = "WeiDU.log"
# Generated installer registering download-only components in WeiDU.log
DWN_TP2_PREFIX = "bws-dwn-"
# The generated installer declares no LANGUAGE, so WeiDU uses index 0
DWN_TP2_LANGUAGE = "0"
# Identifier of the mods LCC lists without TP2: the folder and generated TP2 bear it
NON_WEIDU_MOD_PREFIX = "bws-nwd-"
# Single component of a non-WeiDU mod, copying all its files
NON_WEIDU_COMPONENT = "0"
# Language of the component label of a non-WeiDU mod, the mod name: the others fall back on it
NON_WEIDU_LABEL_LANGUAGE = "en_US"
# First line of the TP2 generated to install a non-WeiDU mod
NON_WEIDU_TP2_HEADER = "// Generated by BWS-NG"
# AUTHOR of the generated TP2 when the mod names none
NON_WEIDU_TP2_FALLBACK_AUTHOR = "BWS-NG"
# Game folders copied as they are from a non-WeiDU archive; other files go to override
NON_WEIDU_DEFAULT_FOLDER = "override"
NON_WEIDU_GAME_FOLDERS = frozenset(
    {"override", "music", "movies", "sounds", "scripts", "portraits", "characters", "data"}
)
# Extensions of the files the game reads; the others (readme, previews) are not copied
# fmt: off
NON_WEIDU_GAME_EXTENSIONS = frozenset({
    "2da", "acm", "are", "bam", "bcs", "bif", "bmp", "bs", "chr", "chu", "cre", "dlg", "eff",
    "fnt", "gam", "glsl", "gui", "ids", "ini", "itm", "lua", "menu", "mos", "mus", "mve",
    "ogg", "plt", "png", "pro", "pvrz", "sav", "spl", "src", "sto", "tis", "tlk", "ttf",
    "vef", "vvc", "wav", "wbm", "wed", "wfx", "wmp",
})
# fmt: on

# ============================================================================
# INPUT LIMITS
# ============================================================================

MIN_SEARCH_LENGTH = 3
MAX_SEARCH_LENGTH = 100

# ============================================================================
# LOGGING CONFIGURATION
# ============================================================================

LOG_FILE_NAME = "bws_ng.log"
LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
LOG_MAX_BYTES = 10 * 1024 * 1024  # 10 MB
LOG_BACKUP_COUNT = 5

# ============================================================================
# QT DATA ROLES (Custom ItemDataRole extensions)
# ============================================================================

# Mod/Component data roles
ROLE_MOD = Qt.ItemDataRole.UserRole + 1
ROLE_COMPONENT = Qt.ItemDataRole.UserRole + 2
ROLE_OPTION_KEY = Qt.ItemDataRole.UserRole + 3
ROLE_PROMPT_KEY = Qt.ItemDataRole.UserRole + 4
ROLE_LABEL = Qt.ItemDataRole.UserRole + 6  # Display text without status icon

ROLE_BACKGROUND = Qt.ItemDataRole.UserRole + 101
ROLE_TRANSFER = Qt.ItemDataRole.UserRole + 102  # TransferDisplay of a download page row
# Share of a mod processed, in percent, while mod_sync processes it; None otherwise
ROLE_SYNC_PROGRESS = Qt.ItemDataRole.UserRole + 103

# ============================================================================
# NETWORK CONFIGURATION
# ============================================================================

DOWNLOAD_TIMEOUT = 30  # seconds
DOWNLOAD_CHUNK_SIZE = 8192  # bytes
MAX_CONCURRENT_DOWNLOADS = 3
USER_AGENT = f"{APP_NAME}/{APP_VERSION}"

# GitHub Configuration
GITHUB_REPO_OWNER = "selphira"
GITHUB_REPO_NAME = "BigWorldSetup-Next-Generation"
GITHUB_API_BASE = "https://api.github.com"
GITHUB_PAGES_BASE = "https://selphira.github.io/BigWorldSetup-Next-Generation"

# Data Update Configuration
DATA_VERSION_URL = f"{GITHUB_PAGES_BASE}/data_version.json"
DATA_ZIP_URL = f"{GITHUB_PAGES_BASE}/data.zip"
MAX_RETRIES = 3
# Startup waits this long for the catalogue availability check, then skips the update
STARTUP_CATALOGUE_CHECK_TIMEOUT_MS = 15_000

# App Update Configuration
APP_UPDATE_CHECK_FILE = CACHE_DIR / "last_update_check.json"

# ============================================================================
# BACKUP AND RESTORATION
# ============================================================================

BACKUP_MANIFEST_VERSION = 1
BACKUP_SNAPSHOT_CONTRACT = "full_snapshot_preserve_user_directories"
BACKUP_USER_DIRECTORIES = frozenset({"save", "mpsave", "portraits"})
BACKUP_SPACE_MARGIN = 1.5
BACKUP_MANIFEST_FILE = "manifest.json"
BACKUP_HASH_CHUNK_SIZE = 1024 * 1024  # bytes read per step while hashing a file
BACKUP_PROGRESS_SCALE = 1000  # progress steps reported over a whole operation
RESTORE_JOURNAL_FILE = "restore.json"
