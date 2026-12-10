"""Summary of a quick installation, laid over the folders and the WeiDU.log files.

General figures come first as colored lines, then a table lists the issues:
entries left out, then warnings. A mod missing from the catalogue offers, on
its row, to provide its archive.
"""

import html
import logging
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.AppServices import AppServices
from core.CustomArchiveImporter import (
    ArchiveImportError,
    CustomArchiveImporter,
    MissingMod,
    missing_mods,
)
from core.CustomModScanner import CustomModScanner, ScanReport
from core.File import format_size
from core.GameModels import GameDefinition
from core.QuickInstallIssues import IssueCause, IssueSeverity, QuickIssue, quick_issues
from core.QuickInstallSummary import FolderState, GameFolderReadiness, QuickInstallSummary
from core.TranslationManager import tr
from ui.ButtonIcons import button_icon
from ui.pages.installation_type.ArchiveImportDialog import ArchiveImportDialog
from ui.pages.mod_selection.ModScanDialog import scan_summary
from ui.Stylesheet import (
    BUTTON_ICON_PREVIOUS,
    BUTTON_ICON_PROVIDE_ARCHIVE,
    COLOR_ERROR,
    COLOR_STATUS_COMPLETE,
    COLOR_WARNING,
    ICON_ERROR,
    ICON_WARNING,
    MARGIN_STANDARD,
    SPACING_LARGE,
)
from ui.widgets.ArchiveDialogs import select_archive_file
from ui.widgets.HoverTableWidget import HoverTableWidget

logger = logging.getLogger(__name__)

# Color of each game folder state in the summary
FOLDER_STATE_COLORS: dict[FolderState, str] = {
    FolderState.CLEAN: COLOR_STATUS_COMPLETE,
    FolderState.RESTORABLE: COLOR_WARNING,
    FolderState.BLOCKED: COLOR_ERROR,
}

# Icon and color of each issue severity
SEVERITY_ICONS: dict[IssueSeverity, str] = {
    IssueSeverity.ERROR: ICON_ERROR,
    IssueSeverity.WARNING: ICON_WARNING,
}
SEVERITY_COLORS: dict[IssueSeverity, str] = {
    IssueSeverity.ERROR: COLOR_ERROR,
    IssueSeverity.WARNING: COLOR_WARNING,
}

# Columns of the issues table
COL_SEVERITY = 0
COL_GAME = 1
COL_MOD = 2
COL_COMPONENT = 3
COL_CAUSE = 4
COL_ACTION = 5
COLUMN_COUNT = 6

# Causes a version of the log differing from the catalogue one explains
VERSION_CAUSES = frozenset({IssueCause.VERSION_MISMATCH, IssueCause.UNKNOWN_COMPONENT})

# Named for the stylesheet: the action cell lets the row hover show through
ARCHIVE_BUTTON_NAME = "quick-archive-button"
ACTION_CELL_NAME = "quick-issue-action"


class QuickSummaryPanel(QFrame):
    """Shows the summary of a quick installation and its issues, row by row.

    Signals:
        back_requested: The user goes back to the folders and the WeiDU.log files
        mods_added: An archive added mods to the catalogue: the logs must be planned again
    """

    back_requested = Signal()
    mods_added = Signal()

    def __init__(self, services: AppServices, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)

        self._services = services
        self._summary: QuickInstallSummary | None = None
        self._game: GameDefinition | None = None
        self._download_dir: Path | None = None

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

        header = QHBoxLayout()
        self.title_label = QLabel()
        self.title_label.setObjectName("section-title")
        header.addWidget(self.title_label, 1)
        self.back_button = QPushButton(button_icon(BUTTON_ICON_PREVIOUS), "")
        self.back_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_button.clicked.connect(self.back_requested)
        header.addWidget(self.back_button)
        layout.addLayout(header)

        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)

        self.issues_table = self._create_issues_table()
        layout.addWidget(self.issues_table, 1)

        self.no_issue_label = QLabel()
        self.no_issue_label.setStyleSheet(f"color: {COLOR_STATUS_COMPLETE};")
        layout.addWidget(self.no_issue_label)
        layout.addStretch()

    @staticmethod
    def _create_issues_table() -> HoverTableWidget:
        table = HoverTableWidget()
        table.setObjectName("quick-issues")
        table.setSortingEnabled(False)
        table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        table.setAlternatingRowColors(False)
        table.setWordWrap(True)
        table.setColumnCount(COLUMN_COUNT)

        header = table.horizontalHeader()
        for column in (COL_SEVERITY, COL_GAME, COL_ACTION):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for column in (COL_MOD, COL_COMPONENT, COL_CAUSE):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        # Wrapped texts take the height their new width needs
        header.sectionResized.connect(lambda *_args: table.resizeRowsToContents())
        return table

    # ========================================
    # Summary
    # ========================================

    def show_summary(
        self,
        summary: QuickInstallSummary | None,
        game: GameDefinition | None,
        download_dir: Path | None,
    ) -> None:
        """Show a summary; None clears the panel."""
        self._summary = summary
        self._game = game
        self._download_dir = download_dir
        self._refresh()

    def _refresh(self) -> None:
        self.issues_table.setRowCount(0)
        summary = self._summary
        if summary is None or self._game is None:
            self.summary_label.clear()
            self.issues_table.hide()
            self.no_issue_label.hide()
            return

        self.summary_label.setText(self._summary_text(summary))
        issues = quick_issues(summary.plan, self._game, self._services.mods)
        for issue in issues:
            self._add_issue(issue)
        self.issues_table.resizeRowsToContents()
        self.issues_table.setVisible(bool(issues))
        self.no_issue_label.setVisible(not issues)

    def _summary_text(self, summary: QuickInstallSummary) -> str:
        lines = []
        if summary.plan.unresolved:
            lines.append(self._colored(tr("page.type.quick.summary.unresolved"), COLOR_ERROR))
        lines += [
            html.escape(
                tr(
                    "page.type.quick.summary.components",
                    mods=len(summary.plan.mod_ids),
                    components=summary.plan.component_count,
                )
            ),
            html.escape(
                tr(
                    "page.type.quick.summary.archives",
                    archives=summary.archive_count,
                    count=len(summary.to_download),
                    size=format_size(summary.download_bytes),
                )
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
        name = self._game_name(folder.game_code)
        if folder.state is FolderState.CLEAN and folder.clean_backup is None:
            return tr("page.type.quick.folder.backup_created", game=name)
        backup = folder.clean_backup.display_name if folder.clean_backup else ""
        return tr(f"page.type.quick.folder.{folder.state.value}", game=name, backup=backup)

    @staticmethod
    def _colored(text: str, color: str) -> str:
        return f'<span style="color: {color};">{html.escape(text)}</span>'

    def _game_name(self, game_code: str) -> str:
        game = self._services.games.get(game_code)
        return game.name if game else game_code

    # ========================================
    # Issues
    # ========================================

    def _add_issue(self, issue: QuickIssue) -> None:
        table = self.issues_table
        row = table.rowCount()
        table.insertRow(row)
        color = QColor(SEVERITY_COLORS[issue.severity])

        cause = self._cause_text(issue)
        texts = {
            COL_SEVERITY: SEVERITY_ICONS[issue.severity],
            COL_GAME: self._game_name(issue.game) if issue.game else "",
            COL_MOD: issue.mod.name,
            COL_COMPONENT: self._component_text(issue),
            COL_CAUSE: cause,
            # Painted with the row hover behind the button
            COL_ACTION: "",
        }
        tooltips = {COL_CAUSE: self._cause_tooltip(issue, cause)}
        for column, text in texts.items():
            item = QTableWidgetItem(text)
            item.setToolTip(tooltips.get(column, text))
            if column in (COL_SEVERITY, COL_CAUSE):
                item.setForeground(color)
            table.setItem(row, column, item)

        if issue.missing_mod is not None:
            table.setCellWidget(row, COL_ACTION, self._archive_button_cell(issue.missing_mod))

    @staticmethod
    def _cause_text(issue: QuickIssue) -> str:
        """The cause, followed by both versions when a different version explains it."""
        cause = tr(f"page.type.quick.cause.{issue.cause.value}")
        mod = issue.mod
        if issue.cause not in VERSION_CAUSES or not mod.logged_version:
            return cause
        return tr(
            "page.type.quick.issue.versions",
            cause=cause,
            logged=mod.logged_version,
            catalogue=mod.version,
        )

    @staticmethod
    def _cause_tooltip(issue: QuickIssue, cause: str) -> str:
        if issue.cause is not IssueCause.VERSION_MISMATCH:
            return cause
        return tr(
            "page.type.quick.cause_detail.version_mismatch",
            logged=issue.mod.logged_version,
            catalogue=issue.mod.version,
        )

    @staticmethod
    def _component_text(issue: QuickIssue) -> str:
        if not issue.component_number:
            return ""
        return tr(
            "page.type.quick.issue.component",
            number=issue.component_number,
            name=issue.component_name,
        ).strip()

    def _archive_button_cell(self, mod: MissingMod) -> QWidget:
        """Cell offering to provide the archive of a missing mod."""
        button = QPushButton(
            button_icon(BUTTON_ICON_PROVIDE_ARCHIVE), tr("page.type.quick.archive.button")
        )
        button.setObjectName(ARCHIVE_BUTTON_NAME)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setEnabled(self._download_dir is not None)
        button.setToolTip(
            tr("page.type.quick.archive.tooltip", mod=mod.tp2_name)
            if self._download_dir is not None
            else tr("page.type.quick.archive.no_download_folder")
        )
        button.clicked.connect(lambda: self._provide_archive(mod))

        cell = QWidget()
        cell.setObjectName(ACTION_CELL_NAME)
        cell_layout = QHBoxLayout(cell)
        cell_layout.setContentsMargins(MARGIN_STANDARD, 0, MARGIN_STANDARD, 0)
        cell_layout.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        return cell

    # ========================================
    # Archives of the missing mods
    # ========================================

    def _provide_archive(self, mod: MissingMod) -> None:
        """Add the missing mods of an archive the user chooses, then ask for a new plan."""
        if self._download_dir is None or self._game is None or self._summary is None:
            return
        archive_path = select_archive_file(self, self._download_dir)
        if archive_path is None:
            return

        mod_manager = self._services.mods
        importer = CustomArchiveImporter(
            CustomModScanner.for_catalogue(mod_manager, [], self._game.id),
            self._download_dir,
        )
        candidates = list(missing_mods(self._summary.plan, self._game, mod_manager).values())
        try:
            report = ArchiveImportDialog(
                importer, archive_path, mod, candidates
            ).import_archive()
        except ArchiveImportError as error:
            logger.warning("Archive %s refused for %s: %s", archive_path, mod.tp2_name, error)
            self._show_import_error(self._import_error_text(error, archive_path))
            return
        except Exception as error:
            logger.error("Import of archive %s failed: %s", archive_path, error, exc_info=True)
            self._show_import_error(
                tr("page.type.quick.archive.error.unexpected", error=str(error))
            )
            return

        if report is None:
            logger.info("Import of archive %s cancelled", archive_path)
            return

        self._publish_mods(report)
        self.mods_added.emit()

    def _publish_mods(self, report: ScanReport) -> None:
        """Load the written definitions into the catalogue and say what the archive gave."""
        unloaded = [
            mod_id
            for mod_id in report.changed_mod_ids
            if not self._services.mods.add_mod(mod_id)
        ]
        for mod_id in unloaded:
            self._show_import_error(tr("page.selection.mod_scan.load_failed", mod_id=mod_id))
        if report.failures or not report.changed_mod_ids:
            QMessageBox.information(
                self, tr("page.type.quick.archive.title"), scan_summary(report)
            )

    @staticmethod
    def _import_error_text(error: ArchiveImportError, archive_path: Path) -> str:
        details = error.details
        if error.extraction_failure is not None:
            details = tr(
                "page.extraction.error_extraction_refused",
                reason=tr(f"page.extraction.failure.{error.extraction_failure.value}"),
                detail=error.details,
            )
        return tr(
            f"page.type.quick.archive.error.{error.failure.value}",
            archive=archive_path.name,
            details=details,
        )

    def _show_import_error(self, text: str) -> None:
        QMessageBox.critical(self, tr("page.type.quick.archive.title"), text)

    # ========================================
    # Translation
    # ========================================

    def retranslate_ui(self) -> None:
        self.back_button.setText(tr("page.type.quick.btn_back"))
        self.title_label.setText(tr("page.type.quick.summary_title"))
        self.no_issue_label.setText(tr("page.type.quick.issue.none"))
        self.issues_table.setHorizontalHeaderLabels(
            [
                "",
                tr("page.type.quick.column.game"),
                tr("page.type.quick.column.mod"),
                tr("page.type.quick.column.component"),
                tr("page.type.quick.column.cause"),
                "",
            ]
        )
        self._refresh()
