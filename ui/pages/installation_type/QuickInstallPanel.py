"""Panel of the quick installation: one WeiDU.log per sequence, then what will be done."""

import html
import logging
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from constants import WEIDU_LOG_FILE_FILTER
from core.ArchiveService import ArchiveService
from core.BackupManager import BackupManager
from core.ComponentReference import IndexManager
from core.File import format_size
from core.GameModels import GameDefinition
from core.Platform import current_platform
from core.QuickInstallPlan import QuickInstallPlan, QuickInstallPlanner, UnresolvedMod
from core.QuickInstallSummary import (
    FolderState,
    GameFolderReadiness,
    QuickInstallSummarizer,
    QuickInstallSummary,
)
from core.StateManager import StateManager
from core.TranslationManager import tr
from core.validators.WeiDULogValidator import WeiDULogValidator
from ui.Stylesheet import (
    COLOR_ERROR,
    COLOR_STATUS_COMPLETE,
    COLOR_WARNING,
    MARGIN_STANDARD,
    SPACING_LARGE,
)
from ui.widgets.FolderSelector import FolderSelector

logger = logging.getLogger(__name__)

# Color of each game folder state in the summary
FOLDER_STATE_COLORS: dict[FolderState, str] = {
    FolderState.CLEAN: COLOR_STATUS_COMPLETE,
    FolderState.RESTORABLE: COLOR_WARNING,
    FolderState.BLOCKED: COLOR_ERROR,
}

# Components of a mod left out, under the line naming the mod
ISSUE_COMPONENT_INDENT = "    "


class QuickInstallPanel(QFrame):
    """Chooses the WeiDU.log of each sequence and summarizes the installation they describe.

    Signals:
        logs_changed: The logs changed, and with them the plan; folders decide the summary
        summary_changed: The summary was built again, or cleared
    """

    logs_changed = Signal()
    summary_changed = Signal()

    def __init__(self, state_manager: StateManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)

        self._state = state_manager
        self._game: GameDefinition | None = None
        self._log_selectors: dict[int, FolderSelector] = {}
        self.plan: QuickInstallPlan | None = None
        self.summary: QuickInstallSummary | None = None
        self._plan_error = ""

        self._create_widgets()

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

        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)

        self.issues_list = QListWidget()
        self.issues_list.setObjectName("quick-issues")
        # Entries quote whole WeiDU.log lines
        self.issues_list.setWordWrap(True)
        layout.addWidget(self.issues_list, 1)
        # Takes the free space only while the issues list is hidden: everything stays on top
        layout.addStretch()

        self._show_summary()

    def _create_log_selector(self, game_name: str) -> FolderSelector:
        selector = FolderSelector(
            "page.type.quick.weidu_log",
            "page.type.quick.select_weidu_log_title",
            WeiDULogValidator(),
            text_args={"game": game_name},
            file_filter=WEIDU_LOG_FILE_FILTER,
        )
        selector.validation_changed.connect(self._on_logs_changed)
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

        game_manager = self._state.get_game_manager()
        for index, sequence in enumerate(game.sequences if game else ()):
            referenced = game_manager.get(sequence.game)
            selector = self._create_log_selector(
                referenced.name if referenced else sequence.game
            )
            self.logs_layout.addWidget(selector)
            self._log_selectors[index] = selector

        self._on_logs_changed()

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

    def _on_logs_changed(self, *_args: object) -> None:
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
        if self.plan is not None and self._game is not None:
            backups = BackupManager()
            if backup_root is not None:
                backups.set_backup_root(backup_root)
            summarizer = QuickInstallSummarizer(
                self._game,
                self._state.get_mod_manager(),
                ArchiveService(self._state.get_archive_registry()),
                backups,
                current_platform(),
            )
            self.summary = summarizer.summarize(self.plan, game_dirs, download_dir)
        self._show_summary()
        self.summary_changed.emit()

    def _show_summary(self) -> None:
        summary = self.summary
        self.issues_list.clear()
        self.issues_list.setVisible(summary is not None)

        if summary is None:
            key = (
                "page.type.quick.plan_error" if self._plan_error else "page.type.quick.no_logs"
            )
            self.summary_label.setText(tr(key, error=self._plan_error))
            return

        self.summary_label.setText(self._summary_text(summary))
        self._list_issues(summary)

    def _summary_text(self, summary: QuickInstallSummary) -> str:
        lines = []
        if summary.plan.unresolved:
            lines.append(self._colored(tr("page.type.quick.summary.unresolved"), COLOR_ERROR))
        lines += [
            tr(
                "page.type.quick.summary.components",
                mods=len(summary.plan.mod_ids),
                components=summary.plan.component_count,
            ),
            tr(
                "page.type.quick.summary.archives",
                archives=summary.archive_count,
                count=len(summary.to_download),
                size=format_size(summary.download_bytes),
            ),
        ]
        if summary.manual_archives:
            lines.append(
                self._colored(
                    tr(
                        "page.type.quick.summary.manual_archives",
                        mods=", ".join(summary.manual_archives),
                    ),
                    COLOR_WARNING,
                )
            )
        lines += [
            self._colored(self._folder_text(folder), FOLDER_STATE_COLORS[folder.state])
            for folder in summary.folders
        ]
        return "<br>".join(lines)

    def _folder_text(self, folder: GameFolderReadiness) -> str:
        game = self._state.get_game_manager().get(folder.game_code)
        name = game.name if game else folder.game_code
        if folder.state is FolderState.CLEAN and folder.clean_backup is None:
            return tr("page.type.quick.folder.backup_created", game=name)
        backup = folder.clean_backup.display_name if folder.clean_backup else ""
        return tr(f"page.type.quick.folder.{folder.state.value}", game=name, backup=backup)

    @staticmethod
    def _colored(text: str, color: str) -> str:
        return f'<span style="color: {color};">{html.escape(text)}</span>'

    def _list_issues(self, summary: QuickInstallSummary) -> None:
        plan = summary.plan
        game_names = self._sequence_names()
        for group in plan.unresolved_by_mod():
            self._add_issue(
                self._unresolved_text(group, game_names.get(group.sequence_index, "")),
                COLOR_ERROR,
            )
        for mismatch in plan.version_mismatches:
            self._add_issue(
                tr(
                    "page.type.quick.issue.version",
                    mod=mismatch.mod_id,
                    logged=mismatch.logged_version,
                    catalogue=mismatch.catalogue_version,
                ),
                COLOR_WARNING,
            )
        for prompt in sorted(plan.defaulted_prompts, key=str):
            self._add_issue(
                tr("page.type.quick.issue.default_answer", prompt=str(prompt)), COLOR_WARNING
            )
        if not self.issues_list.count():
            self._add_issue(tr("page.type.quick.issue.none"), COLOR_STATUS_COMPLETE)

    @staticmethod
    def _unresolved_text(group: UnresolvedMod, game_name: str) -> str:
        """Mod as the log records it, then one line per component left out."""
        if group.version:
            mod = tr(
                "page.type.quick.issue.mod_version",
                mod=group.mod_name,
                version=group.version,
                tp2=group.tp2_path,
            )
        else:
            mod = tr("page.type.quick.issue.mod", mod=group.mod_name, tp2=group.tp2_path)
        lines = [tr(f"page.type.quick.issue.{group.reason.value}", game=game_name, mod=mod)]
        for entry in group.entries:
            component = tr(
                "page.type.quick.issue.component",
                number=entry.component_number,
                name=entry.component_name,
                line=entry.line_number,
            )
            lines.append(ISSUE_COMPONENT_INDENT + component)
        return "\n".join(lines)

    def _sequence_names(self) -> dict[int, str]:
        game_manager = self._state.get_game_manager()
        names = {}
        for index, sequence in enumerate(self._game.sequences if self._game else ()):
            referenced = game_manager.get(sequence.game)
            names[index] = referenced.name if referenced else sequence.game
        return names

    def _add_issue(self, text: str, color: str) -> None:
        item = QListWidgetItem(text)
        item.setToolTip(text)
        item.setForeground(QColor(color))
        self.issues_list.addItem(item)

    # ========================================
    # Translation
    # ========================================

    def retranslate_ui(self) -> None:
        self.title_label.setText(tr("page.type.quick.title"))
        for selector in self._log_selectors.values():
            selector.retranslate_ui()
        self._show_summary()
