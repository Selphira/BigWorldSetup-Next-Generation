from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QComboBox, QWidget


class RoundedComboBox(QComboBox):
    """Combo box whose drop-down list keeps the rounded corners of the theme."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        # The popup is an opaque rectangular window: its corners would show
        # around the border-radius given to the list in style.qss.
        popup = self.view().window()
        popup.setWindowFlags(
            popup.windowFlags()
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def showPopup(self) -> None:
        """Open the list with a popup background cleared around its rounded corners."""
        self._clear_popup_background()
        super().showPopup()

    def _clear_popup_background(self) -> None:
        # Fusion fills the whole popup with these colors before the list draws itself.
        # The style sheet restores them whenever it polishes the combo box, hence
        # clearing them at each opening rather than once.
        popup = self.view().window()
        palette = popup.palette()
        palette.setColor(QPalette.ColorRole.Window, Qt.GlobalColor.transparent)
        palette.setColor(QPalette.ColorRole.Base, Qt.GlobalColor.transparent)
        popup.setPalette(palette)
