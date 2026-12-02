from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from core.GameModels import GameDefinition
from ui.Pixmaps import set_game_icon
from ui.Stylesheet import FONT_SIZE_NORMAL
from ui.widgets.SelectableCard import SelectableCard

# Height of a game button
GAME_BUTTON_HEIGHT = 120


class GameButton(SelectableCard):
    """Clickable button representing a game type with icon and name.

    Signals:
        clicked: Emitted when button is clicked (GameDefinition: selected game)
    """

    clicked = Signal(GameDefinition)

    def __init__(self, game: GameDefinition, parent: QWidget | None = None) -> None:
        super().__init__("gameButtonFrame", parent)

        self.game = game

        self._create_widgets()
        self.setFixedHeight(GAME_BUTTON_HEIGHT)

    def _create_widgets(self) -> None:
        layout = QVBoxLayout(self.container)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(10)
        layout.setContentsMargins(0, 0, 0, 0)

        self.icon_label = QLabel()
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        set_game_icon(self.icon_label, self.game.get_icon())
        layout.addWidget(self.icon_label)

        self.name_label: QLabel = self._create_name_label()
        layout.addWidget(self.name_label)

    def _create_name_label(self) -> QLabel:
        """Create game name label."""
        label = QLabel(self.game.name)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(True)

        font = label.font()
        font.setBold(True)
        font.setPointSize(FONT_SIZE_NORMAL)
        label.setFont(font)

        return label

    def _clicked_value(self) -> GameDefinition:
        return self.game
