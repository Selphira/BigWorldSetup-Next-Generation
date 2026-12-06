"""Base page class for navigation system with configurable buttons."""

from abc import ABCMeta, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
import logging
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QToolButton,
    QWidget,
)

from constants import JSON_FILE_FILTER
from core.GameModels import GameDefinition
from core.StateManager import StateManager
from core.TranslationManager import tr
from ui.Stylesheet import COLOR_BACKGROUND_ACCENTED

# Selections and install orders exported by the user
JSON_FILE_SUFFIX = ".json"


logger = logging.getLogger(__name__)


@dataclass
class ButtonConfig:
    """Configuration for a navigation button.

    Attributes:
        visible: Whether the button should be displayed
        enabled: Whether the button is clickable
        text: Button label text (translation key or literal)
        icon: Optional icon path or name
    """

    visible: bool = True
    enabled: bool = True
    text: str = ""
    icon: str | None = None


class QWidgetABCMeta(type(QWidget), ABCMeta):
    """Combined metaclass for QWidget and ABC."""


class BasePage(QWidget, metaclass=QWidgetABCMeta):
    """Base class for all application pages with navigation support.

    This abstract class defines the interface that all pages must implement,
    including metadata, navigation configuration, and lifecycle methods.

    Signals:
        navigation_changed: Emitted when navigation state changes
        game_changed: Emitted when selected game changes
        state_replaced: Emitted when the page replaced the selection or the order
            the other pages show, which then load their state again
        navigation_requested: Page id the page asks to show, its state saved first
    """

    # Signals
    navigation_changed = Signal()
    game_changed = Signal(GameDefinition)
    state_replaced = Signal()
    navigation_requested = Signal(str)

    def __init__(self, state_manager: StateManager) -> None:
        super().__init__()
        self.state_manager = state_manager
        self._closing = False
        self._critical_tasks: set[QThread] = set()

        logger.debug(f"Page initialized: {self.__class__.__name__}")

    # ========================================
    # TASKS AND SHUTDOWN
    # ========================================

    def start_task(self, thread: QThread, critical: bool = True) -> None:
        """Keep a task owned by its page until the thread has actually exited.

        A critical task makes closing the application ask for confirmation while it runs.
        """
        thread.setParent(self)
        if critical:
            self._critical_tasks.add(thread)
            thread.finished.connect(lambda: self._critical_tasks.discard(thread))
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def has_critical_task(self) -> bool:
        """Whether quitting now would interrupt work the user should know about."""
        return any(task.isRunning() for task in self._critical_tasks)

    def request_shutdown(self) -> None:
        """Allow an in-flight filesystem operation to reach a safe boundary."""
        self._closing = True

    def cancel_shutdown(self) -> None:
        """Resume normal behavior after an aborted application shutdown."""
        self._closing = False

    @staticmethod
    def _create_action_button(slot: Callable[[], None], enabled: bool = True) -> QPushButton:
        """Create a clickable action button connected to its slot (text set on retranslation)."""
        button = QPushButton()
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setEnabled(enabled)
        button.clicked.connect(slot)
        return button

    @staticmethod
    def _create_import_button(
        import_file: Callable[[], None], import_weidu: Callable[[], None]
    ) -> tuple[QToolButton, QAction, QAction]:
        """Create the "Import ▾" button and its file and WeiDU.log actions (texts set on retranslation)."""
        button = QToolButton()
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)

        action_file = QAction("", button)
        action_file.triggered.connect(import_file)
        action_weidu = QAction("", button)
        action_weidu.triggered.connect(import_weidu)

        menu = QMenu(button)
        menu.addAction(action_file)
        menu.addAction(action_weidu)
        button.setMenu(menu)
        return button, action_file, action_weidu

    @staticmethod
    def _create_section_title() -> QLabel:
        """Create a styled section title label."""
        title = QLabel()
        title.setObjectName("section-title")
        return title

    @staticmethod
    def _create_separator() -> QFrame:
        """Create a horizontal separator line."""
        separator = QFrame()
        separator.setFrameShape(QFrame.Shape.HLine)
        separator.setStyleSheet(f"background-color: {COLOR_BACKGROUND_ACCENTED};")
        return separator

    def _confirm(
        self,
        title: str,
        message: str,
        refusal: QMessageBox.StandardButton = QMessageBox.StandardButton.No,
        refuse_by_default: bool = False,
    ) -> bool:
        """Ask a Yes / refusal question; True only when the user answers Yes."""
        default = refusal if refuse_by_default else QMessageBox.StandardButton.NoButton
        reply = QMessageBox.question(
            self, title, message, QMessageBox.StandardButton.Yes | refusal, default
        )
        return reply == QMessageBox.StandardButton.Yes

    @staticmethod
    def _open_local_folder(folder: Path) -> bool:
        """Open a folder in the system file manager; False when the system refused."""
        opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
        if not opened:
            logger.error("Cannot open folder: %s", folder)
        return opened

    def _ask_json_save_path(self, title: str, default_name: str) -> Path | None:
        """Ask where to export a JSON file, enforcing its extension; None if cancelled."""
        file_path, _ = QFileDialog.getSaveFileName(self, title, default_name, JSON_FILE_FILTER)
        if not file_path:
            return None

        if not file_path.endswith(JSON_FILE_SUFFIX):
            file_path += JSON_FILE_SUFFIX
        return Path(file_path)

    # ========================================
    # PAGE METADATA (REQUIRED)
    # ========================================

    @abstractmethod
    def get_page_title(self) -> str:
        """Translated page title shown in navigation."""
        raise NotImplementedError(f"{self.__class__.__name__} must implement get_page_title()")

    @abstractmethod
    def get_page_id(self) -> str:
        """Unique page identifier used for navigation routing."""
        raise NotImplementedError(f"{self.__class__.__name__} must implement get_page_id()")

    # ========================================
    # NAVIGATION BUTTON CONFIGURATION
    # ========================================

    def get_previous_button_config(self) -> ButtonConfig:
        """Configure the 'Previous' navigation button."""
        return ButtonConfig(
            visible=True, enabled=self.can_go_to_previous_page(), text=tr("button.previous")
        )

    def get_next_button_config(self) -> ButtonConfig:
        """Configure the 'Next' navigation button."""
        return ButtonConfig(
            visible=True, enabled=self.can_go_to_next_page(), text=tr("button.next")
        )

    def get_additional_buttons(self) -> list[QPushButton]:
        """Page-specific action buttons shown in the navigation bar."""
        return []

    # ========================================
    # CONDITIONAL NAVIGATION
    # ========================================

    @staticmethod
    def get_next_page_id() -> str | None:
        """Next page ID for custom routing, or None for the default sequence."""
        return None

    @staticmethod
    def get_previous_page_id() -> str | None:
        """Previous page ID for custom routing, or None for the default sequence."""
        return None

    @staticmethod
    def should_skip_page() -> bool:
        """Whether navigation should skip this page."""
        return False

    # ========================================
    # PAGE LIFECYCLE
    # ========================================

    def can_go_to_next_page(self) -> bool:
        """Whether the user can move on to the next page."""
        return True

    def can_go_to_previous_page(self) -> bool:
        """Whether the user can return to the previous page."""
        return True

    def validate(self) -> bool:
        """Validate page data before navigating; may inform the user of failures."""
        return True

    def save_state(self) -> None:
        """Persist page choices to the state manager when leaving the page."""

    def load_state(self) -> None:
        """Restore page choices from the state manager when the page is registered."""

    def on_workflow_reset(self) -> None:
        """Forget the choices kept in memory only, before the state is loaded again."""

    def on_page_shown(self) -> None:
        """Called when the page becomes visible."""
        logger.debug(f"Page shown: {self.get_page_id()}")

    def on_page_hidden(self) -> None:
        """Called when the page is about to be hidden."""
        logger.debug(f"Page hidden: {self.get_page_id()}")

    def retranslate_ui(self) -> None:
        """Update translatable texts after a language change."""

    # ========================================
    # UTILITY METHODS
    # ========================================

    def notify_navigation_changed(self) -> None:
        """Signal that page state affecting navigation has changed."""
        self.navigation_changed.emit()

    def __repr__(self) -> str:
        """String representation for debugging."""
        return f"<{self.__class__.__name__} id={self.get_page_id()!r}>"
