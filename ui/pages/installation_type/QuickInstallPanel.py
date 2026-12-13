"""Panel of the quick installation: one WeiDU.log per sequence, and the plan they describe."""

import logging
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout, QWidget

from constants import WEIDU_LOG_FILE_FILTER
from core.AppServices import AppServices
from core.BackupManager import BackupManager
from core.ComponentReference import IndexManager
from core.GameModels import GameDefinition
from core.Platform import current_platform
from core.QuickInstallPlan import QuickInstallPlan, QuickInstallPlanner
from core.QuickInstallSummary import QuickInstallSummarizer, QuickInstallSummary
from core.TranslationManager import tr
from core.validators.WeiDULogValidator import WeiDULogValidator
from ui.ButtonIcons import button_icon
from ui.Stylesheet import BUTTON_ICON_SHOW_SUMMARY, MARGIN_STANDARD, SPACING_LARGE
from ui.widgets.FolderSelector import FolderSelector

logger = logging.getLogger(__name__)


class QuickInstallPanel(QFrame):
    """Chooses the WeiDU.log of each sequence and builds the plan and summary they describe.

    Signals:
        logs_changed: The logs changed, and with them the plan; folders decide the summary
        summary_changed: The summary was built again, or cleared
        summary_requested: The user asks to see the summary
    """

    logs_changed = Signal()
    summary_changed = Signal()
    summary_requested = Signal()

    def __init__(self, services: AppServices, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)

        self._services = services
        self._game: GameDefinition | None = None
        self._log_selectors: dict[int, FolderSelector] = {}
        self.plan: QuickInstallPlan | None = None
        self.summary: QuickInstallSummary | None = None
        self._plan_error = ""
        self.download_dir: Path | None = None

        self._create_widgets()

    @property
    def game(self) -> GameDefinition | None:
        return self._game

    # ========================================
    # UI creation
    # ========================================

    def _create_widgets(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            MARGIN_STANDARD, MARGIN_STANDARD, MARGIN_STANDARD, MARGIN_STANDARD
        )
        layout.setSpacing(SPACING_LARGE)

        self.title_label = QLabel()
        self.title_label.setObjectName("section-title")
        layout.addWidget(self.title_label)

        # Spaced as the game folders, each log facing the folder of its game
        self.logs_layout = QVBoxLayout()
        self.logs_layout.setSpacing(SPACING_LARGE)
        layout.addLayout(self.logs_layout)

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.show_summary_button = QPushButton(button_icon(BUTTON_ICON_SHOW_SUMMARY), "")
        self.show_summary_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.show_summary_button.clicked.connect(self.summary_requested)
        layout.addWidget(self.show_summary_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addStretch()

        self._show_status()

    def _create_log_selector(self, game_name: str) -> FolderSelector:
        selector = FolderSelector(
            "page.type.quick.weidu_log",
            "page.type.quick.select_weidu_log_title",
            WeiDULogValidator(),
            text_args={"game": game_name},
            file_filter=WEIDU_LOG_FILE_FILTER,
        )
        selector.validation_changed.connect(self.replan)
        selector.retranslate_ui()
        return selector

    # ========================================
    # Logs and plan
    # ========================================

    def set_game(self, game: GameDefinition | None) -> None:
        """Offer one WeiDU.log per sequence of the game; the logs chosen before are dropped."""
        if game == self._game:
            return
        self._game = game

        for selector in self._log_selectors.values():
            self.logs_layout.removeWidget(selector)
            selector.deleteLater()
        self._log_selectors.clear()

        game_manager = self._services.games
        for index, sequence in enumerate(game.sequences if game else ()):
            referenced = game_manager.get(sequence.game)
            selector = self._create_log_selector(
                referenced.name if referenced else sequence.game
            )
            self.logs_layout.addWidget(selector)
            self._log_selectors[index] = selector

        self.replan()

    def log_paths(self) -> dict[int, str]:
        """Path chosen for each sequence, valid or not."""
        return {index: selector.get_path() for index, selector in self._log_selectors.items()}

    def clear_logs(self) -> None:
        for selector in self._log_selectors.values():
            selector.set_path("")

    def set_log_paths(self, paths: dict[int, str]) -> None:
        for index, path in paths.items():
            selector = self._log_selectors.get(index)
            if selector is not None and path:
                selector.set_path(path)

    def replan(self, *_args: object) -> None:
        """Plan again from the logs once every sequence has a valid one."""
        self.plan = None
        self._plan_error = ""
        selectors = self._log_selectors
        if (
            self._game
            and selectors
            and all(selector.is_valid() for selector in selectors.values())
        ):
            logs = {index: Path(selector.get_path()) for index, selector in selectors.items()}
            try:
                self.plan = QuickInstallPlanner(self._game, IndexManager.get_indexes()).plan(
                    logs
                )
            except (OSError, ValueError) as error:
                logger.error("Quick installation plan failed: %s", error)
                self._plan_error = str(error)
        self.logs_changed.emit()

    # ========================================
    # Summary
    # ========================================

    @property
    def can_install(self) -> bool:
        return self.summary is not None and self.summary.can_install

    def update_summary(
        self, game_dirs: dict[int, Path], download_dir: Path | None, backup_root: Path | None
    ) -> None:
        """Summarize the plan for the folders currently chosen."""
        self.summary = None
        self.download_dir = download_dir
        if self.plan is not None and self._game is not None:
            # Folders the user is choosing, not saved yet: the shared manager keeps its own
            backups = BackupManager()
            if backup_root is not None:
                backups.set_backup_root(backup_root)
            summarizer = QuickInstallSummarizer(
                self._game,
                self._services.mods,
                self._services.archives,
                backups,
                current_platform(),
            )
            self.summary = summarizer.summarize(self.plan, game_dirs, download_dir)
        self._show_status()
        self.summary_changed.emit()

    def _show_status(self) -> None:
        self.show_summary_button.setEnabled(self.summary is not None)
        if self.summary is not None:
            self.status_label.clear()
            self.status_label.hide()
            return

        key = "page.type.quick.plan_error" if self._plan_error else "page.type.quick.no_logs"
        self.status_label.setText(tr(key, error=self._plan_error))
        self.status_label.show()

    # ========================================
    # Translation
    # ========================================

    def retranslate_ui(self) -> None:
        self.title_label.setText(tr("page.type.quick.title"))
        self.show_summary_button.setText(tr("page.type.quick.btn_show_summary"))
        for selector in self._log_selectors.values():
            selector.retranslate_ui()
        self._show_status()
