"""Main application window with page navigation system."""

import logging

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from constants import APP_NAME
from core.GameModels import GameDefinition
from core.StateManager import StateManager
from core.TranslationManager import get_translator, tr
from core.VersionChecker import VersionChecker, VersionInfo
from ui.ButtonIcons import button_icon
from ui.pages.BasePage import BasePage
from ui.Pixmaps import set_game_icon
from ui.Stylesheet import BUTTON_ICON_NEXT, BUTTON_ICON_PREVIOUS
from ui.widgets.LanguageSelector import LanguageSelector

# Interval between two checks that every thread has exited, at shutdown
SHUTDOWN_POLL_MS = 100

# Minimal size of the window
WINDOW_MIN_WIDTH = 1200
WINDOW_MIN_HEIGHT = 800

# Header & Footer heights
HEADER_HEIGHT = 80
FOOTER_HEIGHT = 70

# Width of the navigation buttons
BUTTON_WIDTH_STANDARD = 150


logger = logging.getLogger(__name__)


class VersionCheckerThread(QThread):
    version_checked = Signal(object)  # VersionInfo | None

    def __init__(self, version_checker: VersionChecker):
        super().__init__()
        self.version_checker = version_checker

    def run(self):
        try:
            version_info = self.version_checker.check_for_update()
            self.version_checked.emit(version_info)
        except Exception as e:
            logger.warning(f"Version check failed: {e}")
            self.version_checked.emit(None)


class MainWindow(QMainWindow):
    """Main application window with page-based navigation system.

    Manages page registration, navigation flow, and UI updates for language changes.
    """

    def __init__(self, state_manager: StateManager) -> None:
        """Initialize main window.

        Args:
            state_manager: Application state manager
        """
        super().__init__()

        self.state_manager = state_manager
        self.state_manager.set_reset_workflow_callback(self.reset_workflow)

        # Page management
        self._closing = False
        self._waiting_for_threads = False
        self.pages: dict[str, BasePage] = {}
        self.page_order: list[str] = []
        self.current_page_id: str | None = None

        # UI components (initialized in create_widgets)
        self.stack: QStackedWidget | None = None
        self.page_title: QLabel | None = None
        self.page_step: QLabel | None = None
        self.btn_previous: QPushButton | None = None
        self.btn_next: QPushButton | None = None
        self.lang_button: LanguageSelector | None = None
        self.update_button: QPushButton | None = None
        self.version_check_thread: VersionCheckerThread | None = None
        self._current_version_info: VersionInfo | None = None

        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT)
        self._create_widgets()

        # The translator and the catalogues are already in this language: nothing to reload.
        self.lang_button.show_language(self.state_manager.get_ui_language())
        self.lang_button.retranslate_ui()
        self.lang_button.language_changed.connect(self._on_language_button_changed)

        logger.info("Main window initialized")

    def _create_widgets(self) -> None:
        """Create and layout all UI components."""
        # Create main stack
        self.stack = QStackedWidget()

        # Create central widget with layout
        central_widget = QWidget()
        self.setCentralWidget(central_widget)

        layout = QVBoxLayout(central_widget)
        layout.setSpacing(0)
        layout.setContentsMargins(0, 0, 0, 0)

        # Add components
        layout.addWidget(self._create_header())
        layout.addWidget(self.stack, 1)  # Stack takes remaining space
        layout.addWidget(self._create_footer())

    def _create_header(self) -> QFrame:
        """Create header with page title and language selector.

        Returns:
            Header frame widget
        """
        frame = QFrame()
        frame.setFixedHeight(HEADER_HEIGHT)
        frame.setObjectName("header")

        layout = QHBoxLayout(frame)
        layout.setContentsMargins(30, 10, 10, 10)

        self.game_label = QLabel()
        self.game_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.game_label)

        # Left side: Title and step
        left_layout = self._create_title_section()

        # Right side: Update button (hidden by default) + Language selector
        self.update_button = QPushButton()
        self.update_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_button.hide()
        self.lang_button = LanguageSelector(
            available_languages=get_translator().get_available_languages()
        )

        layout.addLayout(left_layout)
        layout.addStretch()
        layout.addWidget(self.update_button)
        layout.addWidget(self.lang_button)

        return frame

    def _create_title_section(self) -> QVBoxLayout:
        """Create page title and step indicator section.

        Returns:
            Layout with title and step labels
        """
        layout = QVBoxLayout()
        layout.setSpacing(2)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # Page title
        self.page_title = QLabel("")
        self.page_title.setObjectName("page-title")
        layout.addWidget(self.page_title)

        # Step indicator
        self.page_step = QLabel("")
        self.page_step.setObjectName("page-step")
        layout.addWidget(self.page_step)

        return layout

    def _create_footer(self) -> QFrame:
        """Create footer with navigation buttons.

        Returns:
            Footer frame widget
        """
        frame = QFrame()
        frame.setFixedHeight(FOOTER_HEIGHT)
        frame.setObjectName("footer")

        # Create buttons
        self.btn_previous = self._create_navigation_button(
            text=tr("button.previous"),
            icon=BUTTON_ICON_PREVIOUS,
            callback=self._on_previous_clicked,
        )

        self.btn_next = self._create_navigation_button(
            text=tr("button.next"), icon=BUTTON_ICON_NEXT, callback=self._on_next_clicked
        )
        # The arrow follows the label, pointing to the next step
        self.btn_next.setLayoutDirection(Qt.LayoutDirection.RightToLeft)

        # Layout
        self._additional_buttons_layout = QHBoxLayout()
        self._additional_buttons_layout.setContentsMargins(0, 0, 0, 0)

        layout = QHBoxLayout(frame)
        layout.setContentsMargins(20, 15, 20, 15)
        layout.addLayout(self._additional_buttons_layout)
        layout.addStretch()
        layout.addWidget(self.btn_previous)
        layout.addWidget(self.btn_next)

        return frame

    @staticmethod
    def _create_navigation_button(text: str, icon: str, callback) -> QPushButton:
        """Create a navigation button.

        Args:
            text: Button text
            icon: Font icon name shown next to the text
            callback: Click callback function

        Returns:
            Configured button
        """
        button = QPushButton(button_icon(icon), text)
        button.setFixedWidth(BUTTON_WIDTH_STANDARD)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(callback)
        return button

    # ========================================
    # PAGE MANAGEMENT
    # ========================================

    def register_page(self, page: BasePage) -> None:
        """Register a page in the navigation system.

        Args:
            page: Page to register
        """
        page_id = page.get_page_id()

        if page_id in self.pages:
            logger.warning(f"Page already registered: {page_id}")
            return

        page.navigation_changed.connect(self._update_navigation_buttons)
        page.game_changed.connect(self._on_game_changed)
        page.state_replaced.connect(lambda: self._reload_pages_except(page))
        page.navigation_requested.connect(lambda target: self._navigate_from(page, target))

        page.load_state()
        # Initial ui translation
        page.retranslate_ui()

        self.pages[page_id] = page
        self.page_order.append(page_id)
        self.stack.addWidget(page)

        logger.debug(f"Page registered: {page_id}")

    def show_page(self, page_id: str) -> bool:
        """Show a specific page.

        Args:
            page_id: ID of page to show

        Returns:
            True if page was shown, False if page not found
        """
        if page_id not in self.pages:
            logger.warning(f"Page not found: {page_id}")
            return False

        page = self.pages[page_id]

        # Hide current page
        if self.current_page_id and self.current_page_id in self.pages:
            self.pages[self.current_page_id].on_page_hidden()

        # Show new page
        self.current_page_id = page_id
        self.stack.setCurrentWidget(page)

        # Notify page
        page.on_page_shown()
        self._update_page_title()
        self._update_navigation_buttons()
        self._show_additional_buttons(page.get_additional_buttons())

        self.state_manager.set_ui_current_page(page.get_page_id())

        logger.info(f"Page shown: {page_id}")
        return True

    def _navigate_from(self, source: BasePage, target_id: str) -> None:
        """Show the page another one asks for, once its state is saved."""
        source.save_state()
        self.show_page(target_id)

    def _reload_pages_except(self, source: BasePage) -> None:
        """Load again the state of every page but the one that replaced it."""
        for page_id, page in self.pages.items():
            if page is not source:
                page.load_state()
                logger.debug(f"Page {page_id} state reloaded")

    def reset_workflow(self) -> None:
        """Reset the entire workflow: reload all pages state and navigate to start.

        This is typically called when user cancels installation or wants to
        start over. It ensures all pages reload their state from the (now cleared)
        state manager.
        """
        logger.info("Resetting workflow: reloading all pages")

        for page_id, page in self.pages.items():
            try:
                page.on_workflow_reset()
                page.load_state()
                logger.debug(f"Page {page_id} state reloaded")
            except Exception as e:
                logger.error(f"Failed to reload state for page {page_id}: {e}")

        first_page_id = self.page_order[0] if self.page_order else None
        if first_page_id:
            self.show_page(first_page_id)
            logger.info(f"Workflow reset complete, navigated to {first_page_id}")
        else:
            logger.warning("No pages registered, cannot navigate after reset")

    # ========================================
    # NAVIGATION LOGIC
    # ========================================

    def _adjacent_page_id(self, current_id: str, step: int) -> str | None:
        """Nearest page not skipped, after (step 1) or before (step -1) the given one."""
        index = self.page_order.index(current_id) + step
        while 0 <= index < len(self.page_order):
            page_id = self.page_order[index]
            if not self.pages[page_id].should_skip_page():
                return page_id
            index += step

        return None

    # ========================================
    # UI UPDATES
    # ========================================

    def _update_page_title(self) -> None:
        """Update page title and step indicator."""
        if not self.current_page_id or self.current_page_id not in self.pages:
            return

        page = self.pages[self.current_page_id]
        current_index = self.page_order.index(self.current_page_id)
        total = len(self.page_order)

        self.page_title.setText(page.get_page_title())
        self.page_step.setText(tr("app.step", current=current_index + 1, total=total))

    def _update_navigation_buttons(self) -> None:
        """Update navigation button states based on current page."""
        if not self.current_page_id or self.current_page_id not in self.pages:
            return

        page = self.pages[self.current_page_id]

        # Previous button
        prev_config = page.get_previous_button_config()
        self.btn_previous.setVisible(prev_config.visible)
        self.btn_previous.setEnabled(prev_config.enabled)
        self.btn_previous.setText(prev_config.text)

        # Next button
        next_config = page.get_next_button_config()
        self.btn_next.setVisible(next_config.visible)
        self.btn_next.setEnabled(next_config.enabled)
        self.btn_next.setText(next_config.text)
        self.btn_next.setIcon(button_icon(next_config.icon or BUTTON_ICON_NEXT))

    def _show_additional_buttons(self, buttons: list[QPushButton]) -> None:
        """Leave only the buttons of the shown page in the navigation bar."""
        while item := self._additional_buttons_layout.takeAt(0):
            item.widget().hide()

        for button in buttons:
            self._additional_buttons_layout.addWidget(button)
            button.show()

    def _update_update_button_text(self) -> None:
        if not self._current_version_info:
            return

        version = self._current_version_info.version
        self.update_button.setText(tr("app.update_available", version=version))
        self.update_button.setToolTip(tr("app.update_available_tooltip", version=version))

    def _update_ui_language(self, code: str) -> None:
        """Update all UI text for new language."""
        self._update_page_title()
        self.btn_previous.setText(tr("button.previous"))
        self.btn_next.setText(tr("button.next"))

        self.lang_button.retranslate_ui()
        self._update_update_button_text()

        for page in self.pages.values():
            page.retranslate_ui()

        # The current page may relabel the buttons ("Finish" instead of "Next")
        self._update_navigation_buttons()

        logger.info(f"UI language updated: {code}")

    # ========================================
    # EVENT HANDLERS
    # ========================================

    def _on_game_changed(self, game: GameDefinition) -> None:
        set_game_icon(self.game_label, game.get_icon())

    def _on_previous_clicked(self) -> None:
        if not self.current_page_id:
            return

        page = self.pages[self.current_page_id]
        page.save_state()
        self._leave_page(page.get_previous_page_id(), step=-1)

    def _on_next_clicked(self) -> None:
        if not self.current_page_id:
            return

        page = self.pages[self.current_page_id]
        if not page.validate():
            logger.debug("Page validation failed")
            return

        page.save_state()
        self._leave_page(page.get_next_page_id(), step=1)

    def _leave_page(self, target_id: str | None, step: int) -> None:
        """Show the page chosen by the current one, else the adjacent one in `step` direction."""
        if target_id is None:
            target_id = self._adjacent_page_id(self.current_page_id, step)

        if target_id:
            self.show_page(target_id)

    def _on_language_button_changed(self, code: str) -> None:
        self.state_manager.get_mod_manager().reload_for_language(code)
        self.state_manager.get_rule_manager().reload_for_language(code)
        get_translator().set_language(code)
        self.state_manager.set_ui_language(code)
        self._update_ui_language(code)

    def _on_version_checked(self, version_info: VersionInfo | None) -> None:
        """Handle version check result."""
        if version_info and version_info.is_newer:
            logger.info(f"Update available: {version_info.version}")

            self._current_version_info = version_info
            self.update_button.clicked.connect(
                lambda: self._open_release_page(version_info.release_url)
            )
            self._update_update_button_text()
            self.update_button.show()
        else:
            logger.debug("No update available or check failed")

    def _on_version_check_finished(self) -> None:
        """Clean up version check thread once completed."""
        if self.version_check_thread:
            self.version_check_thread.deleteLater()
            self.version_check_thread = None

    @staticmethod
    def _open_release_page(url: str) -> None:
        """Open release page in default browser."""
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        if QDesktopServices.openUrl(QUrl(url)):
            logger.info(f"Opened release page: {url}")
        else:
            logger.error(f"Failed to open release page: {url}")

    # ========================================
    # LIFECYCLE
    # ========================================

    def check_for_updates(self) -> None:
        """Check asynchronously if an update is available."""
        if self.version_check_thread is not None:
            logger.debug("Version check already in progress")
            return

        version_checker = VersionChecker()
        self.version_check_thread = VersionCheckerThread(version_checker)
        self.version_check_thread.setParent(self)
        self.version_check_thread.version_checked.connect(self._on_version_checked)
        self.version_check_thread.finished.connect(self._on_version_check_finished)
        self.version_check_thread.start()

        logger.debug("Version check started in background")

    def closeEvent(self, event) -> None:
        """Stop the pages' tasks, wait for every thread, then save and close.

        Closing is confirmed only when a page reports critical work. A second
        request while threads are still running lets the pages offer a forced
        stop again.
        """
        first_request = not self._closing
        if first_request:
            has_critical_task = any(page.has_critical_task() for page in self.pages.values())
            if has_critical_task and not self._confirm_close_during_tasks():
                event.ignore()
                return
            self._closing = True

        if first_request or self._has_running_threads():
            for page in self.pages.values():
                page.request_shutdown()

        if self._has_running_threads():
            event.ignore()
            self.centralWidget().setEnabled(False)
            self._wait_for_threads()
            return

        logger.info("Application closing, saving state")

        if self.current_page_id:
            page = self.pages[self.current_page_id]
            page.save_state()

        if not self.state_manager.save_state():
            QMessageBox.critical(
                self, tr("error.critical_title"), tr("error.state_save_failed")
            )
            self._cancel_shutdown()
            event.ignore()
            return
        super().closeEvent(event)

    def _confirm_close_during_tasks(self) -> bool:
        reply = QMessageBox.question(
            self,
            tr("app.close_title"),
            tr("app.close_tasks"),
            defaultButton=QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _has_running_threads(self) -> bool:
        return any(thread.isRunning() for thread in self.findChildren(QThread))

    def _wait_for_threads(self) -> None:
        """Poll without blocking the event loop until every thread has exited."""
        if self._waiting_for_threads:
            return
        self._waiting_for_threads = True

        def poll() -> None:
            if self._has_running_threads():
                QTimer.singleShot(SHUTDOWN_POLL_MS, self, poll)
            else:
                self._waiting_for_threads = False
                QTimer.singleShot(0, self, self.close)

        poll()

    def _cancel_shutdown(self) -> None:
        self._closing = False
        self.centralWidget().setEnabled(True)
        for page in self.pages.values():
            page.cancel_shutdown()
