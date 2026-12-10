"""Installation type selection page with game-based validation."""

from contextlib import ExitStack
import logging
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from constants import INSTALLATION_TYPE_PAGE_ID, QUICK_INSTALL_PAGE_ID, SUPPORTED_GAMES
from core.AppServices import AppServices
from core.GameModels import GameDefinition
from core.QuickInstallPlan import logged_component_id
from core.StateManager import StateManager
from core.TranslationManager import tr
from core.validators.FolderRelationshipValidator import FolderRelationshipValidator
from core.validators.FolderValidator import (
    GameFolderValidator,
    WritableFolderValidator,
)
from ui.pages.BasePage import BasePage, ButtonConfig
from ui.pages.installation_type.QuickInstallPanel import QuickInstallPanel
from ui.pages.installation_type.QuickSummaryPanel import QuickSummaryPanel
from ui.Stylesheet import BUTTON_ICON_START
from ui.widgets.FolderSelector import FolderSelector
from ui.widgets.GameButton import GameButton
from ui.widgets.ModeButton import ModeButton
from ui.widgets.SortableLanguages import SortableLanguages

logger = logging.getLogger(__name__)


class InstallationTypePage(BasePage):
    """
    Page for selecting game type and configuring installation folders.

    Features:
    - Installation mode: quick, from the WeiDU.log of each sequence, or step by step
    - Game type selection from available options
    - Game folder path configuration with validation
    - Download and backup folder configuration
    - Language preference ordering

    Uses folder sharing: multiple games can reference the same folder widget
    (e.g., EET sequences reference SOD and BG2EE folder widgets).
    """

    # Layout constants
    LEFT_PANEL_WIDTH = 400
    GRID_COLUMNS = 2

    def __init__(self, state_manager: StateManager, services: AppServices) -> None:
        """
        Initialize installation type page.

        Args:
            state_manager: Application state manager
        """
        super().__init__(state_manager, services)

        # UI state
        self.selected_game: GameDefinition | None = None
        self.game_buttons: dict[str, GameButton] = {}
        self.quick_mode = False
        self.mode_buttons: list[ModeButton] = []

        # Folder widgets indexed by folder key (not game)
        # This supports folder sharing (e.g., EET uses "sod" and "bg2ee" keys)
        self.folder_widgets: dict[str, FolderSelector] = {}

        # UI components
        self.right_panel: QWidget | None = None
        self.folders_content: QWidget | None = None
        self.folders_layout: QVBoxLayout | None = None
        self.download_folder: FolderSelector | None = None
        self.backup_folder: FolderSelector | None = None
        self.languages_order: SortableLanguages | None = None
        self.quick_panel: QuickInstallPanel | None = None

        # Create UI
        self._create_widgets()
        self._initialize_folder_widgets()

        logger.info("InstallationTypePage initialized")

    # ========================================
    # UI CREATION
    # ========================================

    def _create_widgets(self) -> None:
        """Create page UI layout."""
        layout = QHBoxLayout(self)
        layout.setSpacing(0)
        layout.setContentsMargins(0, 0, 0, 0)

        # Game, folders and WeiDU.log files, or the quick summary laid over them
        self.content_stack = QStackedWidget()
        layout.addWidget(self.content_stack)

        configuration = QWidget()
        configuration_layout = QHBoxLayout(configuration)
        configuration_layout.setSpacing(0)
        configuration_layout.setContentsMargins(0, 0, 0, 0)
        self.content_stack.addWidget(configuration)

        # Game selection
        left_panel = self._create_left_panel()
        configuration_layout.addWidget(left_panel)

        # Folder configuration
        self.right_panel = self._create_right_panel()
        configuration_layout.addWidget(self.right_panel, 1)

        # Quick installation: WeiDU.log files
        self.quick_panel = QuickInstallPanel(self.services)
        self.quick_panel.logs_changed.connect(self._on_quick_logs_changed)
        self.quick_panel.summary_changed.connect(self._on_quick_summary_changed)
        self.quick_panel.summary_requested.connect(self._show_quick_summary)
        self.quick_panel.hide()
        configuration_layout.addWidget(self.quick_panel, 1)

        # Quick installation: summary
        self.summary_panel = QuickSummaryPanel(self.services)
        self.summary_panel.back_requested.connect(self._show_configuration)
        self.summary_panel.mods_added.connect(self.quick_panel.replan)
        self.content_stack.addWidget(self.summary_panel)

    def _create_left_panel(self) -> QWidget:
        """Create left panel with game selection buttons."""
        panel = QFrame()
        panel.setFrameShape(QFrame.Shape.StyledPanel)
        panel.setFixedWidth(self.LEFT_PANEL_WIDTH)

        layout = QVBoxLayout(panel)
        layout.setContentsMargins(15, 15, 15, 15)
        layout.setSpacing(10)

        # Installation mode
        self.mode_title = self._create_section_title()
        layout.addWidget(self.mode_title)
        modes = QHBoxLayout()
        for quick, title_key, description_key in (
            (True, "page.type.mode.quick", "page.type.mode.quick_description"),
            (False, "page.type.mode.custom", "page.type.mode.custom_description"),
        ):
            button = ModeButton(quick, title_key, description_key, parent=self)
            button.clicked.connect(self._on_mode_selected)
            button.set_selected(quick == self.quick_mode)
            self.mode_buttons.append(button)
            modes.addWidget(button)
        layout.addLayout(modes)

        # Title
        self.left_title = self._create_section_title()
        layout.addWidget(self.left_title)

        layout.addWidget(self._create_scroll_area(self._create_game_grid()))

        return panel

    def _create_game_grid(self) -> QWidget:
        content = QWidget()
        grid_layout = QGridLayout(content)
        grid_layout.setSpacing(10)
        grid_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        grid_layout.setContentsMargins(0, 0, 0, 0)

        game_manager = self.services.games
        games = [game_manager.get(game_id) for game_id in SUPPORTED_GAMES]
        for index, game in enumerate(game for game in games if game):
            button = GameButton(game, parent=self)
            button.clicked.connect(self._on_game_selected)
            self.game_buttons[game.id] = button
            grid_layout.addWidget(button, *divmod(index, self.GRID_COLUMNS))

        return content

    @staticmethod
    def _create_scroll_area(content: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(content)
        return scroll

    def _create_right_panel(self) -> QWidget:
        """Create right panel for folder configuration."""
        panel = QFrame()
        panel.setFrameShape(QFrame.Shape.StyledPanel)

        layout = QVBoxLayout(panel)
        layout.setContentsMargins(15, 15, 15, 15)
        layout.setSpacing(15)

        # Title
        self.right_title = self._create_section_title()
        layout.addWidget(self.right_title)

        # Scrollable game folders
        self.folders_content = QWidget()
        self.folders_layout = QVBoxLayout(self.folders_content)
        self.folders_layout.setContentsMargins(0, 0, 0, 0)
        self.folders_layout.setSpacing(15)
        self.folders_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self._create_scroll_area(self.folders_content))

        # Download folder
        self.download_folder = FolderSelector(
            "page.type.download_folder",
            "page.type.select_download_folder_title",
            WritableFolderValidator(),
        )
        self.download_folder.validation_changed.connect(self._on_folder_validation_changed)
        layout.addWidget(self.download_folder)

        # Backup folder
        self.backup_folder = FolderSelector(
            "page.type.backup_folder",
            "page.type.select_backup_folder_title",
            WritableFolderValidator(),
        )
        self.backup_folder.validation_changed.connect(self._on_folder_validation_changed)
        layout.addWidget(self.backup_folder)

        # Separator
        separator = self._create_separator()
        layout.addWidget(separator)

        # Languages order section
        self.languages_order_title = self._create_section_title()
        layout.addWidget(self.languages_order_title)

        self.languages_order = SortableLanguages()
        layout.addWidget(self.languages_order)

        return panel

    # ========================================
    # GAME FOLDER INITIALIZATION
    # ========================================

    def _initialize_folder_widgets(self) -> None:
        """
        Initialize folder selector widgets efficiently.

        Creates ONE widget per unique folder key, supporting folder sharing.
        For example, EET references "sod" and "bg2ee", so those widgets are
        created/reused rather than creating EET-specific widgets.
        """
        # Collect all unique folder keys across all games
        game_manager = self.services.games
        unique_folder_keys = {
            folder_keys
            for game in game_manager.get_all()
            for folder_keys in game.get_folder_keys()
        }

        order_map = {game_id: i for i, game_id in enumerate(SUPPORTED_GAMES)}
        unique_folder_keys = sorted(unique_folder_keys, key=order_map.get)

        # Create one widget per unique folder key
        for folder_key in unique_folder_keys:
            # Get the game this folder key represents
            ref_game = game_manager.get(folder_key)
            if not ref_game:
                logger.error(f"Invalid folder key: {folder_key}")
                continue

            # Get validation rules for this game's first sequence
            # (assuming shared folders use consistent validation)
            sequence = ref_game.get_sequence(0)
            if not sequence:
                logger.error(f"No validation sequence for {folder_key}")
                continue

            selector = FolderSelector(
                "page.type.game_folder",
                "page.type.select_game_folder_title",
                GameFolderValidator(sequence.validation),
                text_args={"game": ref_game.name},
            )
            selector.validation_changed.connect(self._on_folder_validation_changed)

            # Add to layout but hide initially
            self.folders_layout.addWidget(selector)
            selector.hide()

            # Store by folder key
            self.folder_widgets[folder_key] = selector

            logger.debug(f"Created folder widget for key '{folder_key}' ({ref_game.name})")

        logger.info(f"Initialized {len(self.folder_widgets)} unique folder widgets")

    # ========================================
    # EVENT HANDLERS
    # ========================================

    def _on_game_selected(self, game: GameDefinition) -> None:
        """Handle game selection."""
        # Don't do anything if clicking on already selected game
        if self.selected_game == game:
            return

        # Update button states
        for g, button in self.game_buttons.items():
            button.set_selected(g == game.id)

        self.selected_game = game
        self._update_visible_folder_selectors()
        self._update_folder_relationship_errors()
        self.quick_panel.set_game(game)
        self.notify_navigation_changed()
        self.game_changed.emit(game)

        logger.info(f"Game selected: {game.id}")

    def _update_visible_folder_selectors(self) -> None:
        game_selectors = self._game_folder_selectors()
        for selector in self.folder_widgets.values():
            selector.setVisible(selector in game_selectors)

    def _on_folder_validation_changed(self, is_valid: bool) -> None:
        """Handle folder validation state change."""
        self._update_folder_relationship_errors()
        self._refresh_quick_summary()
        self.notify_navigation_changed()
        logger.debug(f"Folder validation changed: {is_valid}")

    def _update_folder_relationship_errors(self) -> None:
        valid_selectors = [
            selector for selector in self._active_folder_selectors() if selector.is_path_valid()
        ]
        paths = [selector.get_path() for selector in valid_selectors]
        errors = FolderRelationshipValidator().find_errors(paths)
        selector_errors = {valid_selectors[index]: message for index, message in errors.items()}

        for selector in self._all_folder_selectors():
            # Apply the whole result before notifying navigation, without recursive validation.
            with QSignalBlocker(selector):
                selector.set_external_error(selector_errors.get(selector, ""))

    def _on_mode_selected(self, quick: bool) -> None:
        """Show the WeiDU.log files and the summary of the quick mode, or hide them.

        Leaving the quick mode with logs carries their selection and order to the custom mode.
        """
        if self.quick_mode and not quick and self.quick_panel.plan is not None:
            self._apply_quick_plan()
        self.quick_mode = quick
        for button in self.mode_buttons:
            button.set_selected(button.quick == quick)
        self.quick_panel.setVisible(quick)
        if not quick:
            self._show_configuration()
        self._refresh_quick_summary()
        self.notify_navigation_changed()
        logger.info("Installation mode: %s", "quick" if quick else "custom")

    def _refresh_quick_summary(self) -> None:
        """Summarize the plan of the logs for the folders currently valid."""
        if not self.quick_mode or not self.selected_game:
            return

        game_dirs = {}
        for index, sequence in enumerate(self.selected_game.sequences):
            selector = self.folder_widgets.get(sequence.game)
            if selector and selector.is_valid():
                game_dirs[index] = Path(selector.get_path())
        self.quick_panel.update_summary(
            game_dirs,
            self._valid_path(self.download_folder),
            self._valid_path(self.backup_folder),
        )

    def _on_quick_logs_changed(self) -> None:
        """Summarize the new plan, and show it as soon as the logs give one."""
        self._refresh_quick_summary()
        if self.quick_mode and self.quick_panel.summary is not None:
            self._show_quick_summary()

    def _on_quick_summary_changed(self) -> None:
        summary = self.quick_panel.summary
        self.summary_panel.show_summary(
            summary, self.quick_panel.game, self.quick_panel.download_dir
        )
        if summary is None:
            self._show_configuration()
        self.notify_navigation_changed()

    def _show_quick_summary(self) -> None:
        self.content_stack.setCurrentWidget(self.summary_panel)

    def _show_configuration(self) -> None:
        self.content_stack.setCurrentIndex(0)

    @staticmethod
    def _valid_path(selector: FolderSelector) -> Path | None:
        return Path(selector.get_path()) if selector.is_valid() else None

    def _apply_quick_plan(self) -> None:
        """Replace the selection and the order by those of the logs."""
        plan = self.quick_panel.plan
        self.state_manager.set_selected_components(plan.selected_components())
        self.state_manager.set_install_order(plan.install_order())
        self.state_replaced.emit()
        logger.info("Selection and order replaced by the WeiDU.log plan")

    def _game_folder_selectors(self) -> list[FolderSelector]:
        """Selectors of the selected game's folders, without duplicates."""
        if not self.selected_game:
            return []

        folder_keys = dict.fromkeys(self.selected_game.get_folder_keys())
        return [self.folder_widgets[key] for key in folder_keys if key in self.folder_widgets]

    def _active_folder_selectors(self) -> list[FolderSelector]:
        return [*self._game_folder_selectors(), self.download_folder, self.backup_folder]

    def _all_folder_selectors(self) -> list[FolderSelector]:
        return [*self.folder_widgets.values(), self.download_folder, self.backup_folder]

    # ========================================
    # BasePage Implementation
    # ========================================

    def get_page_id(self) -> str:
        """Get page identifier."""
        return INSTALLATION_TYPE_PAGE_ID

    def get_page_title(self) -> str:
        """Get page title."""
        return tr("page.type.title")

    def retranslate_ui(self) -> None:
        """Update all translatable UI elements."""
        self.mode_title.setText(tr("page.type.mode.title"))
        for button in self.mode_buttons:
            button.retranslate_ui()
        self.quick_panel.retranslate_ui()
        self.summary_panel.retranslate_ui()
        self.left_title.setText(tr("page.type.select_game"))
        self.right_title.setText(tr("page.type.configure_folders"))
        self.languages_order_title.setText(tr("page.type.languages_order"))

        for selector in self._all_folder_selectors():
            selector.retranslate_ui()

    def get_previous_button_config(self) -> ButtonConfig:
        """Configure previous button (hidden on first page)."""
        return ButtonConfig(visible=False)

    def get_next_button_config(self) -> ButtonConfig:
        """The quick mode installs from here."""
        if not self.quick_mode:
            return super().get_next_button_config()
        return ButtonConfig(
            enabled=self.can_go_to_next_page(),
            text=tr("page.type.quick.btn_install"),
            icon=BUTTON_ICON_START,
        )

    def get_next_page_id(self) -> str | None:
        return QUICK_INSTALL_PAGE_ID if self.quick_mode else None

    def can_go_to_next_page(self) -> bool:
        """A game is selected and all its folders, downloads and backups are valid.

        The quick mode also needs a plan that nothing prevents from being installed.
        """
        if self.quick_mode and not self.quick_panel.can_install:
            return False

        if not self.selected_game:
            logger.debug("Cannot proceed: no game selected")
            return False

        missing_keys = set(self.selected_game.get_folder_keys()) - self.folder_widgets.keys()
        if missing_keys:
            logger.error(f"Missing widgets for folder keys: {sorted(missing_keys)}")
            return False

        return all(selector.is_valid() for selector in self._active_folder_selectors())

    def validate(self) -> bool:
        """Validate page data before proceeding; the quick mode then takes its plan."""
        if not self.can_go_to_next_page():
            return False
        if self.quick_mode:
            self._apply_quick_plan()
            self._prepare_quick_install()
        return True

    def _prepare_quick_install(self) -> None:
        """Ask the quick installation page to start a new run, its report empty but for
        the WeiDU.log entries set aside here."""
        options = self.state_manager.config.quick_install
        options.start_requested = True
        options.set_aside_entries = [
            logged_component_id(item.entry) for item in self.quick_panel.plan.unresolved
        ]
        options.left_out_mods = []

    # ========================================
    # STATE MANAGEMENT
    # ========================================

    def load_state(self) -> None:
        """Load saved configuration from state manager."""
        # Load selected game
        saved_game_code = self.state_manager.get_selected_game()
        if saved_game_code:
            game = self.services.games.get(saved_game_code)
            if game:
                self._on_game_selected(game)
            else:
                logger.warning(f"Unknown game code in saved state: {saved_game_code}")

        # Relationships are checked once all the paths are restored
        with ExitStack() as blockers:
            for selector in self._all_folder_selectors():
                blockers.enter_context(QSignalBlocker(selector))
            self._restore_folder_paths()

        self._update_folder_relationship_errors()

        self._on_mode_selected(self.state_manager.config.quick_install.enabled)

        # Initialized once at startup from the UI language, then only changed by the user
        self.languages_order.set_order(self.state_manager.get_languages_order())

        logger.info("Saved state loaded")

    def _restore_folder_paths(self) -> None:
        saved_folders = self.state_manager.get_game_folders()
        for folder_key, path in saved_folders.items():
            selector = self.folder_widgets.get(folder_key)
            if selector and path:
                selector.set_path(path)
                logger.debug(f"Restored path for '{folder_key}': {path}")
            else:
                logger.warning(f"No widget for saved folder key: {folder_key}")

        for selector, path in (
            (self.download_folder, self.state_manager.get_download_folder()),
            (self.backup_folder, self.state_manager.get_backup_folder()),
        ):
            if path:
                selector.set_path(path)

    def on_workflow_reset(self) -> None:
        """A new run starts: the WeiDU.log files of the previous one are dropped."""
        self.quick_panel.clear_logs()

    def save_state(self) -> None:
        """Save page data to state manager."""
        super().save_state()

        # Save selected game
        if self.selected_game:
            self.state_manager.set_selected_game(self.selected_game.id)
            logger.debug(f"Saved selected game: {self.selected_game.id}")

        # Valid paths only, by folder key
        game_folders = {
            folder_key: selector.get_path()
            for folder_key, selector in self.folder_widgets.items()
            if selector.is_valid() and selector.get_path()
        }
        if game_folders:
            self.state_manager.set_game_folders(game_folders)
            logger.debug(f"Saved game folders: {game_folders}")

        for selector, save in (
            (self.download_folder, self.state_manager.set_download_folder),
            (self.backup_folder, self.state_manager.set_backup_folder),
        ):
            if selector.is_valid():
                save(selector.get_path())
                logger.debug(f"Saved folder: {selector.get_path()}")

        self.state_manager.config.quick_install.enabled = self.quick_mode

        # Save languages order
        languages_order = self.languages_order.get_order()
        self.state_manager.set_languages_order(languages_order)
        logger.debug(f"Saved languages order: {languages_order}")

        logger.info("Installation configuration saved")
