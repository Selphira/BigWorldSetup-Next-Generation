"""Details of the mod selected in the synchronization table."""

from __future__ import annotations

from PySide6.QtWidgets import QTextBrowser, QWidget

from core.TranslationManager import get_translator, tr
from util.mod_sync.gui.result_texts import mod_details_html
from util.mod_sync.models.sync_progress import ModEntry
from util.mod_sync.models.sync_result import ModSyncResult


class ModDetailsPanel(QTextBrowser):
    """Everything known of a mod: its page, versions, sources, findings and full reason.

    Without a mod, it invites to select one. The link to the page of the mod
    opens in the browser.
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setOpenExternalLinks(True)
        self.show_mod(None)

    def show_mod(self, entry: ModEntry | None, result: ModSyncResult | None = None) -> None:
        """Describe a mod in the window language, or invite to select one.

        Args:
            entry: Selected mod, None when no mod is selected
            result: Result of the mod, None while it is not processed
        """
        if entry is None:
            self.setPlainText(tr("mod_sync.details.placeholder"))
            return

        self.setHtml(mod_details_html(entry, get_translator().current_language, result))
