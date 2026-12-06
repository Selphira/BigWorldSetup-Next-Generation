"""Card choosing how the installation is prepared: from WeiDU.log files, or step by step."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from core.TranslationManager import tr
from ui.Stylesheet import MODE_BUTTON_HEIGHT
from ui.widgets.SelectableCard import SelectableCard


class ModeButton(SelectableCard):
    """Selectable card of an installation mode: its short title, its description as tooltip.

    Signals:
        clicked: Emitted when the card is clicked (bool: whether it is the quick mode)
    """

    clicked = Signal(bool)

    def __init__(
        self, quick: bool, title_key: str, description_key: str, parent: QWidget | None = None
    ) -> None:
        super().__init__("modeButtonFrame", parent)

        self.quick = quick
        self._title_key = title_key
        self._description_key = description_key

        self.setFixedHeight(MODE_BUTTON_HEIGHT)
        layout = QVBoxLayout(self.container)

        self.title_label = QLabel()
        self.title_label.setObjectName("modeButtonTitle")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.title_label)

    def retranslate_ui(self) -> None:
        self.title_label.setText(tr(self._title_key))
        self.setToolTip(tr(self._description_key))

    def _clicked_value(self) -> bool:
        return self.quick
