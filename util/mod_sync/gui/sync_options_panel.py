"""Side panel of the synchronization window holding the options of the next run."""

from __future__ import annotations

from pathlib import Path
import re

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from constants import (
    MOD_SYNC_DEPENDENT_OPTION_INDENT,
    MOD_SYNC_GAME_FILTER_COLUMNS,
    MOD_SYNC_GITHUB_CHECK_INTERVAL_HOURS,
    MOD_SYNC_MAX_CHECK_INTERVAL_HOURS,
    MOD_SYNC_OPTIONS_PANEL_WIDTH,
    MOD_SYNC_WEASEL_CHECK_INTERVAL_HOURS,
    SPACING_SMALL,
)
from core.enums.GameEnum import GameEnum
from core.TranslationManager import tr
from ui.ButtonIcons import button_icon
from util.mod_sync.models.sync_result import ModFilter, SyncConfig


class PathRow(QWidget):
    """Directory of the run: its label above its field and browse button."""

    def __init__(self, label_key: str, default_path: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self._label_key = label_key

        self._label = QLabel()
        self.edit = QLineEdit(default_path)
        self._browse_button = QPushButton()
        self._browse_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._browse_button.clicked.connect(self._browse)

        field_layout = QHBoxLayout()
        field_layout.setSpacing(SPACING_SMALL)
        field_layout.addWidget(self.edit, 1)
        field_layout.addWidget(self._browse_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING_SMALL)
        layout.addWidget(self._label)
        layout.addLayout(field_layout)

    def path_text(self) -> str:
        return self.edit.text().strip()

    def retranslate_ui(self) -> None:
        self._label.setText(tr(self._label_key))
        self._browse_button.setText(tr("button.browse"))

    def _browse(self) -> None:
        title = tr("mod_sync.options.select_directory")
        selected_dir = QFileDialog.getExistingDirectory(self, title, self.edit.text())
        if selected_dir:
            self.edit.setText(selected_dir)


class SyncOptionsPanel(QFrame):
    """Options of the next run, in a panel collapsing to its toggle button.

    The panel keeps its options in the settings of the tool, except the
    filters: a forgotten filter would silently restrict the next run.
    While a run goes on, the options stay visible but cannot be changed.
    """

    def __init__(self, settings: QSettings, parent: QWidget | None = None):
        super().__init__(parent)
        self._settings = settings
        self._collapsed = False

        self._setup_ui()
        self._load_settings()
        self.retranslate_ui()
        self._apply_collapsed()

    # ========================================
    # PUBLIC API
    # ========================================

    def is_collapsed(self) -> bool:
        return self._collapsed

    def set_collapsed(self, collapsed: bool) -> None:
        """Show only the toggle button, or every option."""
        if collapsed != self._collapsed:
            self._collapsed = collapsed
            self._apply_collapsed()

    def set_locked(self, locked: bool) -> None:
        """Forbid changing the options while a run uses them; the panel still folds."""
        self._content.setEnabled(not locked)

    def validation_error(self) -> str | None:
        """Translated reason why no run can start with these options, None when it can."""
        # Archives are downloaded there to be validated: no synchronization without it
        if not self.archives_row.path_text():
            return tr("mod_sync.error.archives_dir_required")

        definitions_dir = Path(self.definitions_row.path_text())
        if not definitions_dir.is_dir():
            return tr("mod_sync.error.definitions_dir_missing", path=str(definitions_dir))
        return None

    def build_config(self) -> SyncConfig:
        """Configuration of a run with the current options; validate them first."""
        mods_dir = self.mods_row.path_text()
        return SyncConfig(
            definitions_dir=Path(self.definitions_row.path_text()),
            archives_dir=Path(self.archives_row.path_text()),
            mods_dir=Path(mods_dir) if mods_dir else None,
            force_lcc_refresh=self.force_lcc_checkbox.isChecked(),
            github_token=self.token_edit.text() or None,
            create_new=self.create_new_checkbox.isChecked(),
            skip_new_without_files=self.skip_new_without_files_checkbox.isChecked(),
            update_existing=self.update_existing_checkbox.isChecked(),
            extract_tp2=self.extract_tp2_checkbox.isChecked(),
            extract_ini=self.extract_ini_checkbox.isChecked(),
            extract_archives=self.extract_archives_checkbox.isChecked(),
            check_sources=self.check_sources_checkbox.isChecked(),
            github_check_interval_hours=self.github_interval_spinbox.value(),
            weasel_check_interval_hours=self.weasel_interval_spinbox.value(),
            mod_filter=self._build_mod_filter(),
        )

    def save_settings(self) -> None:
        """Remember the options, but not the filters."""
        self._settings.setValue("definitions_dir", self.definitions_row.edit.text())
        self._settings.setValue("archives_dir", self.archives_row.edit.text())
        self._settings.setValue("mods_dir", self.mods_row.edit.text())
        self._settings.setValue("github_token", self.token_edit.text())

        self._settings.setValue("force_lcc_refresh", self.force_lcc_checkbox.isChecked())
        self._settings.setValue("create_new", self.create_new_checkbox.isChecked())
        self._settings.setValue(
            "skip_new_without_files", self.skip_new_without_files_checkbox.isChecked()
        )
        self._settings.setValue("update_existing", self.update_existing_checkbox.isChecked())
        self._settings.setValue("extract_tp2", self.extract_tp2_checkbox.isChecked())
        self._settings.setValue("extract_ini", self.extract_ini_checkbox.isChecked())
        self._settings.setValue("extract_archives", self.extract_archives_checkbox.isChecked())
        self._settings.setValue("check_github", self.check_sources_checkbox.isChecked())
        self._settings.setValue("github_interval_hours", self.github_interval_spinbox.value())
        self._settings.setValue("weasel_interval_hours", self.weasel_interval_spinbox.value())

    def retranslate_ui(self) -> None:
        self._title.setText(tr("mod_sync.options.title"))
        self._update_toggle_button()

        self._paths_group.setTitle(tr("mod_sync.options.paths"))
        for row in (self.definitions_row, self.archives_row, self.mods_row):
            row.retranslate_ui()
        self._token_label.setText(tr("mod_sync.options.github_token"))
        self.token_edit.setPlaceholderText(tr("mod_sync.options.github_token_placeholder"))

        self._filters_group.setTitle(tr("mod_sync.options.filters"))
        self._only_mods_label.setText(tr("mod_sync.options.only_mods"))
        self.only_mods_edit.setPlaceholderText(tr("mod_sync.options.only_mods_placeholder"))
        self._games_label.setText(tr("mod_sync.options.games"))

        self._actions_group.setTitle(tr("mod_sync.options.actions"))
        self.force_lcc_checkbox.setText(tr("mod_sync.options.force_lcc_refresh"))
        self.extract_archives_checkbox.setText(tr("mod_sync.options.extract_archives"))
        self.create_new_checkbox.setText(tr("mod_sync.options.create_new"))
        self.skip_new_without_files_checkbox.setText(
            tr("mod_sync.option.skip_new_without_files")
        )
        self.skip_new_without_files_checkbox.setToolTip(
            tr("mod_sync.option.skip_new_without_files_tooltip")
        )
        self.update_existing_checkbox.setText(tr("mod_sync.options.update_existing"))
        self.extract_tp2_checkbox.setText(tr("mod_sync.options.extract_tp2"))
        self.extract_ini_checkbox.setText(tr("mod_sync.options.extract_ini"))

        self._sources_group.setTitle(tr("mod_sync.options.sources"))
        self.check_sources_checkbox.setText(tr("mod_sync.options.check_sources"))
        self.check_sources_checkbox.setToolTip(tr("mod_sync.options.check_sources_tooltip"))
        self._github_interval_label.setText(tr("mod_sync.options.github_interval"))
        self._weasel_interval_label.setText(tr("mod_sync.options.weasel_interval"))
        for spinbox in (self.github_interval_spinbox, self.weasel_interval_spinbox):
            spinbox.setSuffix(tr("mod_sync.options.hours_suffix"))
            spinbox.setToolTip(tr("mod_sync.options.interval_tooltip"))

    # ========================================
    # UI CREATION
    # ========================================

    def _setup_ui(self) -> None:
        """Build the title row above the scrollable options."""
        self._title = QLabel()
        self._title.setObjectName("section-title")
        self._toggle_button = QToolButton()
        self._toggle_button.setAutoRaise(True)
        self._toggle_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle_button.clicked.connect(lambda: self.set_collapsed(not self._collapsed))

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.addWidget(self._title, 1)
        title_row.addWidget(self._toggle_button, 0, Qt.AlignmentFlag.AlignTop)

        self._content = QWidget()
        content_layout = QVBoxLayout(self._content)
        content_layout.setContentsMargins(0, 0, SPACING_SMALL, 0)
        content_layout.addWidget(self._create_paths_group())
        content_layout.addWidget(self._create_filters_group())
        content_layout.addWidget(self._create_actions_group())
        content_layout.addWidget(self._create_sources_group())
        content_layout.addStretch()

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setWidget(self._content)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING_SMALL)
        layout.addLayout(title_row)
        layout.addWidget(self._scroll, 1)
        # Keeps the toggle button at the top once the options are hidden
        layout.addStretch(0)

    def _create_paths_group(self) -> QGroupBox:
        self._paths_group = QGroupBox()
        self.definitions_row = PathRow("mod_sync.options.definitions_dir", "data/mods")
        self.archives_row = PathRow("mod_sync.options.archives_dir")
        self.mods_row = PathRow("mod_sync.options.mods_dir")

        self._token_label = QLabel()
        self.token_edit = QLineEdit()
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)

        layout = QVBoxLayout(self._paths_group)
        for row in (self.definitions_row, self.archives_row, self.mods_row):
            layout.addWidget(row)
        layout.addWidget(self._token_label)
        layout.addWidget(self.token_edit)
        return self._paths_group

    def _create_filters_group(self) -> QGroupBox:
        self._filters_group = QGroupBox()
        self._only_mods_label = QLabel()
        self.only_mods_edit = QLineEdit()
        self._games_label = QLabel()

        games_layout = QGridLayout()
        self.game_checkboxes: dict[str, QCheckBox] = {}
        for index, game in enumerate(GameEnum):
            # Game identifiers, as written in the definitions: not translated
            checkbox = QCheckBox(game.value)
            self.game_checkboxes[game.value] = checkbox
            games_layout.addWidget(
                checkbox,
                index // MOD_SYNC_GAME_FILTER_COLUMNS,
                index % MOD_SYNC_GAME_FILTER_COLUMNS,
            )

        layout = QVBoxLayout(self._filters_group)
        layout.addWidget(self._only_mods_label)
        layout.addWidget(self.only_mods_edit)
        layout.addWidget(self._games_label)
        layout.addLayout(games_layout)
        return self._filters_group

    def _create_actions_group(self) -> QGroupBox:
        self._actions_group = QGroupBox()
        self.force_lcc_checkbox = QCheckBox()
        self.extract_archives_checkbox = QCheckBox()
        self.create_new_checkbox = QCheckBox()
        self.skip_new_without_files_checkbox = QCheckBox()
        self.update_existing_checkbox = QCheckBox()
        self.extract_tp2_checkbox = QCheckBox()
        self.extract_ini_checkbox = QCheckBox()

        # Only applies to the creation of definitions: indented under it, and disabled without it
        self.create_new_checkbox.toggled.connect(
            self.skip_new_without_files_checkbox.setEnabled
        )

        layout = QVBoxLayout(self._actions_group)
        layout.addWidget(self.force_lcc_checkbox)
        layout.addWidget(self.extract_archives_checkbox)
        layout.addWidget(self.create_new_checkbox)
        layout.addLayout(self._indented(self.skip_new_without_files_checkbox))
        layout.addWidget(self.update_existing_checkbox)
        layout.addWidget(self.extract_tp2_checkbox)
        layout.addWidget(self.extract_ini_checkbox)
        return self._actions_group

    def _create_sources_group(self) -> QGroupBox:
        self._sources_group = QGroupBox()
        self.check_sources_checkbox = QCheckBox()
        self._github_interval_label = QLabel()
        self.github_interval_spinbox = self._interval_spinbox()
        self._weasel_interval_label = QLabel()
        self.weasel_interval_spinbox = self._interval_spinbox()

        intervals_layout = QFormLayout()
        intervals_layout.addRow(self._github_interval_label, self.github_interval_spinbox)
        intervals_layout.addRow(self._weasel_interval_label, self.weasel_interval_spinbox)

        layout = QVBoxLayout(self._sources_group)
        layout.addWidget(self.check_sources_checkbox)
        layout.addLayout(self._indented(intervals_layout))
        return self._sources_group

    @staticmethod
    def _indented(item: QWidget | QFormLayout) -> QHBoxLayout:
        """Lay an option out under the one it depends on."""
        layout = QHBoxLayout()
        layout.addSpacing(MOD_SYNC_DEPENDENT_OPTION_INDENT)
        if isinstance(item, QWidget):
            layout.addWidget(item)
        else:
            layout.addLayout(item)
        return layout

    @staticmethod
    def _interval_spinbox() -> QSpinBox:
        spinbox = QSpinBox()
        spinbox.setRange(0, MOD_SYNC_MAX_CHECK_INTERVAL_HOURS)
        return spinbox

    # ========================================
    # SETTINGS AND FILTERS
    # ========================================

    def _load_settings(self) -> None:
        self.definitions_row.edit.setText(self._settings.value("definitions_dir", "data/mods"))
        self.archives_row.edit.setText(self._settings.value("archives_dir", ""))
        self.mods_row.edit.setText(self._settings.value("mods_dir", ""))
        self.token_edit.setText(self._settings.value("github_token", ""))

        checkbox_settings = (
            (self.force_lcc_checkbox, "force_lcc_refresh", False),
            (self.create_new_checkbox, "create_new", True),
            (self.skip_new_without_files_checkbox, "skip_new_without_files", True),
            (self.update_existing_checkbox, "update_existing", True),
            (self.extract_tp2_checkbox, "extract_tp2", True),
            (self.extract_ini_checkbox, "extract_ini", True),
            (self.extract_archives_checkbox, "extract_archives", False),
            # The setting keeps its former name: GitHub was the only source checked
            (self.check_sources_checkbox, "check_github", False),
        )
        for checkbox, key, default in checkbox_settings:
            checkbox.setChecked(self._settings.value(key, default, type=bool))

        self.github_interval_spinbox.setValue(
            self._settings.value(
                "github_interval_hours", int(MOD_SYNC_GITHUB_CHECK_INTERVAL_HOURS), type=int
            )
        )
        self.weasel_interval_spinbox.setValue(
            self._settings.value(
                "weasel_interval_hours", int(MOD_SYNC_WEASEL_CHECK_INTERVAL_HOURS), type=int
            )
        )
        self.skip_new_without_files_checkbox.setEnabled(self.create_new_checkbox.isChecked())

    def _build_mod_filter(self) -> ModFilter:
        """Build the mod filter from the filter widgets."""
        tp2_names = re.split(r"[\s,;]+", self.only_mods_edit.text().strip())
        games = [
            game for game, checkbox in self.game_checkboxes.items() if checkbox.isChecked()
        ]
        return ModFilter(tp2_names=frozenset(filter(None, tp2_names)), games=frozenset(games))

    # ========================================
    # COLLAPSE
    # ========================================

    def _apply_collapsed(self) -> None:
        self._title.setVisible(not self._collapsed)
        self._scroll.setVisible(not self._collapsed)
        self.setFixedWidth(
            self._toggle_button.sizeHint().width()
            if self._collapsed
            else MOD_SYNC_OPTIONS_PANEL_WIDTH
        )
        self._update_toggle_button()

    def _update_toggle_button(self) -> None:
        """Show the action the toggle button performs next."""
        if self._collapsed:
            self._toggle_button.setIcon(button_icon("fa6s.angles-right"))
            self._toggle_button.setToolTip(tr("mod_sync.options.expand"))
        else:
            self._toggle_button.setIcon(button_icon("fa6s.angles-left"))
            self._toggle_button.setToolTip(tr("mod_sync.options.collapse"))
