"""Look of the application, shared with its standalone tools."""

import logging
import re

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from constants import APP_ICON_FILE, RESOURCES_DIR, THEMES_DIR

# ============================================================================
# THEME
# ============================================================================

# Qt style and theme folder
APP_QT_STYLE = "Fusion"
DEFAULT_THEME = "lcc"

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

COLOR_TEXT = "#ffffff"
COLOR_TEXT_UNSELECTED = "#cccccc"
COLOR_TEXT_DISABLED = "#666666"
COLOR_TEXT_HIGHLIGHT = "#000000"

# Completion of a selection or of a task
COLOR_STATUS_NONE = "#888888"
COLOR_STATUS_PARTIAL = "#ff9900"
COLOR_STATUS_COMPLETE = "#00cc00"

# Validation and messages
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
# ICONS
# ============================================================================

# Status indicators
ICON_SUCCESS = "✓"
ICON_ERROR = "✗"
ICON_WARNING = "⚠"
ICON_INFO = "ℹ"

# Default fallback icons
ICON_GAME_DEFAULT = "🎮"
ICON_LANGUAGE_DEFAULT = "🌐"

# Font Awesome 6 icons (qtawesome names) of the action and navigation buttons
BUTTON_ICON_START = "fa6s.play"
BUTTON_ICON_PAUSE = "fa6s.pause"
BUTTON_ICON_PAUSE_PENDING = "fa6s.hourglass-half"
BUTTON_ICON_PROVIDE_ARCHIVE = "fa6s.file-zipper"
BUTTON_ICON_SHOW_SUMMARY = "fa6s.table-list"
BUTTON_ICON_STOP = "fa6s.stop"
BUTTON_ICON_FINISH = "fa6s.check"
BUTTON_ICON_LAUNCH_GAME = "fa6s.gamepad"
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
# Mod pinned to a commit or an archive link, in the synchronization tool
ICON_MOD_PINNED = "fa6s.thumbtack"

ICON_SIZE_SMALL = 16
ICON_SIZE_MEDIUM = 24
ICON_SIZE_LARGE = 32

# ============================================================================
# SPACING, SIZES AND FONTS
# ============================================================================

SPACING_TINY = 2
SPACING_SMALL = 5
SPACING_MEDIUM = 10
SPACING_LARGE = 15

MARGIN_TINY = 5
MARGIN_SMALL = 10
MARGIN_STANDARD = 15

BADGE_MIN_WIDTH = 35
BADGE_HEIGHT = 18

MODE_BUTTON_HEIGHT = 90

FONT_SIZE_NORMAL = 10
FONT_FAMILIES_MONOSPACE = ["Consolas", "Monaco"]
# Emoji of a category button
FONT_SIZE_CATEGORY_ICON = 16

logger = logging.getLogger(__name__)

_RESOURCE_URL = re.compile(r"""url\(\s*(["']?)resources/([^"')]*)\1\s*\)""")


def load_stylesheet(theme: str = DEFAULT_THEME) -> str:
    """Load the theme stylesheet, or an empty one when it cannot be read."""
    try:
        stylesheet = (THEMES_DIR / theme / "style.qss").read_text(encoding="utf-8")
    except Exception as e:
        logger.error(f"Failed to load stylesheet: {e}")
        return ""

    resources = RESOURCES_DIR.as_posix()
    return _RESOURCE_URL.sub(lambda match: f'url("{resources}/{match.group(2)}")', stylesheet)


def apply_theme(app: QApplication) -> None:
    """Apply the Qt style, the theme stylesheet and the window icon of the application."""
    app.setStyle(APP_QT_STYLE)
    app.setStyleSheet(load_stylesheet())
    app.setWindowIcon(QIcon(str(APP_ICON_FILE)))
