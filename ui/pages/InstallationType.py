"""Installation type selection page with game-based validation."""

from contextlib import ExitStack
import logging

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.enums.GameEnum import GameEnum
from core.GameModels import GameDefinition
from core.StateManager import StateManager
from core.TranslationManager import tr
from core.validators.FolderRelationshipValidator import FolderRelationshipValidator
from core.validators.FolderValidator import (
    GameFolderValidator,
    WritableFolderValidator,
)
from ui.pages.BasePage import BasePage, ButtonConfig
from ui.widgets.FolderSelector import FolderSelector
from ui.widgets.GameButton import GameButton
from ui.widgets.SortableLanguages import SortableLanguages

logger = logging.getLogger(__name__)


class InstallationTypePage(BasePage):
    """
    Page for selecting game type and configuring installation folders.

    Features:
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

    def __init__(self, state_manager: StateManager) -> None:
        """
        Initialize installation type page.

        Args:
            state_manager: Application state manager
        """
        super().__init__(state_manager)

        # UI state
        self.selected_game: GameDefinition | None = None
        self.game_buttons: dict[str, GameButton] = {}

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

        # Left: Game selection
        left_panel = self._create_left_panel()
        layout.addWidget(left_panel)

        # Right: Folder configuration
        self.right_panel = self._create_right_panel()
        layout.addWidget(self.right_panel, 1)

    def _create_left_panel(self) -> QWidget:
        """Create left panel with game selection buttons."""
        panel = QFrame()
        panel.setFrameShape(QFrame.Shape.StyledPanel)
        panel.setFixedWidth(self.LEFT_PANEL_WIDTH)

        layout = QVBoxLayout(panel)
        layout.setContentsMargins(15, 15, 15, 15)
        layout.setSpacing(10)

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

        game_manager = self.state_manager.get_game_manager()
        games = [game_manager.get(game.value) for game in GameEnum]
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
        game_manager = self.state_manager.get_game_manager()
        unique_folder_keys = {
            folder_keys
            for game in game_manager.get_all()
            for folder_keys in game.get_folder_keys()
        }

        order_map = {game.value: i for i, game in enumerate(GameEnum)}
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
        return "installation_type"

    def get_page_title(self) -> str:
        """Get page title."""
        return tr("page.type.title")

    def retranslate_ui(self) -> None:
        """Update all translatable UI elements."""
        self.left_title.setText(tr("page.type.select_game"))
        self.right_title.setText(tr("page.type.configure_folders"))
        self.languages_order_title.setText(tr("page.type.languages_order"))

        for selector in self._all_folder_selectors():
            selector.retranslate_ui()

    def get_previous_button_config(self) -> ButtonConfig:
        """Configure previous button (hidden on first page)."""
        return ButtonConfig(visible=False)

    def can_go_to_next_page(self) -> bool:
        """A game is selected and all its folders, downloads and backups are valid."""
        if not self.selected_game:
            logger.debug("Cannot proceed: no game selected")
            return False

        missing_keys = set(self.selected_game.get_folder_keys()) - self.folder_widgets.keys()
        if missing_keys:
            logger.error(f"Missing widgets for folder keys: {sorted(missing_keys)}")
            return False

        return all(selector.is_valid() for selector in self._active_folder_selectors())

    def validate(self) -> bool:
        """Validate page data before proceeding."""
        return self.can_go_to_next_page()

    # ========================================
    # STATE MANAGEMENT
    # ========================================

    def load_state(self) -> None:
        """Load saved configuration from state manager."""
        # Load selected game
        saved_game_code = self.state_manager.get_selected_game()
        if saved_game_code:
            game = self.state_manager.get_game_manager().get(saved_game_code)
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
        self.notify_navigation_changed()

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

        # Save languages order
        languages_order = self.languages_order.get_order()
        self.state_manager.set_languages_order(languages_order)
        logger.debug(f"Saved languages order: {languages_order}")

        logger.info("Installation configuration saved")
