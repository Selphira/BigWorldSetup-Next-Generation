"""Custom item data roles of the views of the application and its tools."""

from PySide6.QtCore import Qt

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
