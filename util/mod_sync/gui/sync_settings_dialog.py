"""Settings dialog of the synchronization tool: archives, GitHub token and new mods."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.TranslationManager import tr
from ui.Stylesheet import SPACING_SMALL
from util.mod_sync.constants import MOD_SYNC_ARCHIVES_DIR
from util.mod_sync.gui.sync_settings import ToolSettings

# Width of the settings dialog
MOD_SYNC_SETTINGS_DIALOG_WIDTH = 520


class SyncSettingsDialog(QDialog):
    """Edits the options of the tool kept between sessions.

    The GitHub status shown is the last one the window read; the window
    reads it again once a changed token is accepted.
    """

    def __init__(
        self, tool_settings: ToolSettings, github_status: str, parent: QWidget | None = None
    ):
        super().__init__(parent)
        self.setWindowTitle(tr("mod_sync.settings.title"))
        self.setMinimumWidth(MOD_SYNC_SETTINGS_DIALOG_WIDTH)

        self.archives_edit = QLineEdit(tool_settings.archives_dir)
        # The default directory is shown, not written: it follows the variable directory
        self.archives_edit.setPlaceholderText(str(MOD_SYNC_ARCHIVES_DIR))
        browse_button = QPushButton(tr("button.browse"))
        browse_button.setCursor(Qt.CursorShape.PointingHandCursor)
        browse_button.clicked.connect(self._browse_archives)
        archives_layout = QHBoxLayout()
        archives_layout.setSpacing(SPACING_SMALL)
        archives_layout.addWidget(self.archives_edit, 1)
        archives_layout.addWidget(browse_button)

        self.token_edit = QLineEdit(tool_settings.github_token)
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText(tr("mod_sync.options.github_token_placeholder"))
        self.github_status_label = QLabel(github_status)

        self.create_new_checkbox = QCheckBox(tr("mod_sync.options.create_new"))
        self.create_new_checkbox.setChecked(tool_settings.create_new)
        self.skip_new_without_files_checkbox = QCheckBox(
            tr("mod_sync.option.skip_new_without_files")
        )
        self.skip_new_without_files_checkbox.setToolTip(
            tr("mod_sync.option.skip_new_without_files_tooltip")
        )
        self.skip_new_without_files_checkbox.setChecked(tool_settings.skip_new_without_files)
        # Only applies to the creation of definitions: disabled without it
        self.skip_new_without_files_checkbox.setEnabled(tool_settings.create_new)
        self.create_new_checkbox.toggled.connect(
            self.skip_new_without_files_checkbox.setEnabled
        )
        new_mods_layout = QVBoxLayout()
        new_mods_layout.addWidget(self.create_new_checkbox)
        new_mods_layout.addWidget(self.skip_new_without_files_checkbox)

        form = QFormLayout()
        form.addRow(tr("mod_sync.options.archives_dir"), archives_layout)
        form.addRow(tr("mod_sync.options.github_token"), self.token_edit)
        form.addRow("", self.github_status_label)
        form.addRow(tr("mod_sync.settings.new_mods"), new_mods_layout)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

    def tool_settings(self) -> ToolSettings:
        """Options as edited in the dialog."""
        return ToolSettings(
            archives_dir=self.archives_edit.text().strip(),
            github_token=self.token_edit.text().strip(),
            create_new=self.create_new_checkbox.isChecked(),
            skip_new_without_files=self.skip_new_without_files_checkbox.isChecked(),
        )

    def _browse_archives(self) -> None:
        start_dir = self.archives_edit.text() or str(MOD_SYNC_ARCHIVES_DIR)
        selected_dir = QFileDialog.getExistingDirectory(
            self, tr("mod_sync.options.select_directory"), start_dir
        )
        if selected_dir:
            self.archives_edit.setText(selected_dir)
