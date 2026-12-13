"""Base page class for navigation system with configurable buttons."""

from abc import ABCMeta, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
import logging
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal, SignalInstance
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
from core.AppServices import AppServices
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
        workflow_reset_requested: The run is closed: the workflow starts over
    """

    # Signals
    navigation_changed = Signal()
    game_changed = Signal(GameDefinition)
    state_replaced = Signal()
    navigation_requested = Signal(str)
    workflow_reset_requested = Signal()

    def __init__(self, state_manager: StateManager, services: AppServices) -> None:
        super().__init__()
        self.state_manager = state_manager
        self.services = services
        self._closing = False
        # Signals of the shared sessions this page presents, followed while it is shown
        self._shown_links: list[tuple[SignalInstance, Callable[..., object]]] = []
        self._following = False

        logger.debug(f"Page initialized: {self.__class__.__name__}")

    # ========================================
    # TASKS AND SHUTDOWN
    # ========================================

    def has_critical_task(self) -> bool:
        """Whether quitting now would interrupt work of this page the user should know about."""
        return False

    def request_shutdown(self) -> None:
        """Allow an in-flight filesystem operation to reach a safe boundary."""
        self._closing = True

    def cancel_shutdown(self) -> None:
        """Resume normal behavior after an aborted application shutdown."""
        self._closing = False

    def _follow_while_shown(self, signal: SignalInstance, slot: Callable[..., object]) -> None:
        """Connect a slot to a signal of a shared session while the page is shown.

        The pages and the quick installation share the sessions: only the page
        on screen presents their progress and asks the user's decisions.
        """
        self._shown_links.append((signal, slot))
        if self._following:
            signal.connect(slot)

    def _follow_sessions(self, following: bool) -> None:
        if following == self._following:
            return
        self._following = following
        for signal, slot in self._shown_links:
            if following:
                signal.connect(slot)
            else:
                signal.disconnect(slot)

    @staticmethod
    def _create_action_button(slot: Callable[[], None], enabled: bool = True) -> QPushButton:
        """Create a clickable action button connected to its slot (text set on retranslation)."""
        button = QPushButton()
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setEnabled(enabled)
        button.clicked.connect(slot)
        return button

    @staticmethod
    def _create_menu_button(
        first_action: Callable[[], None], second_action: Callable[[], None]
    ) -> tuple[QToolButton, QAction, QAction]:
        """Create a "… ▾" button and the two actions of its menu (texts set on retranslation)."""
        button = QToolButton()
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)

        action_first = QAction("", button)
        action_first.triggered.connect(first_action)
        action_second = QAction("", button)
        action_second.triggered.connect(second_action)

        menu = QMenu(button)
        menu.setToolTipsVisible(True)
        menu.addAction(action_first)
        menu.addAction(action_second)
        button.setMenu(menu)
        return button, action_first, action_second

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
        """Called when the page becomes visible; it then follows its shared sessions."""
        self._follow_sessions(True)
        logger.debug(f"Page shown: {self.get_page_id()}")

    def on_page_hidden(self) -> None:
        """Called when the page is about to be hidden; it stops following its sessions."""
        self._follow_sessions(False)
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
