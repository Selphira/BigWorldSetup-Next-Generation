"""Main window shell and shared widgets: navigation, languages, folders, flow layout."""

from pathlib import Path
from unittest.mock import Mock

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QColor, QMouseEvent, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QLabel,
    QPushButton,
    QTableWidgetItem,
    QWidget,
)
import pytest
from pytestqt.qtbot import QtBot

from core.GameModels import GameDefinition
from core.TaskRunner import TaskRunner
from core.TranslationManager import get_translator, tr
from core.validators.FolderValidator import ExistingFolderValidator, ValidationResult
from ui.layouts.FlowLayout import FlowLayout
from ui.MainWindow import MainWindow
from ui.pages.BasePage import BasePage, ButtonConfig
from ui.pages.InstallationType import InstallationTypePage
from ui.Stylesheet import COLOR_BACKGROUND_SECONDARY, COLOR_ERROR
from ui.widgets.FolderSelector import FolderSelector
from ui.widgets.GameButton import GameButton
from ui.widgets.HoverTableWidget import HoverTableWidget
from ui.widgets.InstallationLogPanel import STDERR_STREAM, InstallationLogPanel
from ui.widgets.LanguageSelector import LanguageSelector
from ui.widgets.SortableLanguages import SortableIcon, SortableLanguages

FINISH = "Finish"


class FinishPage(BasePage):
    """Last page relabelling the next button."""

    def get_page_title(self) -> str:
        return "Last"

    def get_page_id(self) -> str:
        return "last"

    def get_next_button_config(self) -> ButtonConfig:
        return ButtonConfig(text=FINISH)


@pytest.fixture(autouse=True)
def translator_without_application(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests have no Qt translator to swap: only the texts change language."""
    monkeypatch.setattr(get_translator(), "_set_ui_language", lambda _code: None)


@pytest.fixture
def window(qtbot: QtBot) -> MainWindow:
    services = Mock(tasks=TaskRunner())
    state = Mock()
    state.get_ui_language.return_value = get_translator().current_language
    window = MainWindow(state, services)
    qtbot.addWidget(window)
    return window


def _two_languages() -> tuple[str, str]:
    current = get_translator().current_language
    other = next(code for code in get_translator().get_available_languages() if code != current)
    return current, other


# ========================================
# MAIN WINDOW
# ========================================


def test_window_starts_on_the_saved_language_without_reloading_it(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    reloads: list[str] = []
    monkeypatch.setattr(
        MainWindow, "_on_language_button_changed", lambda _self, code: reloads.append(code)
    )
    services = Mock(tasks=TaskRunner())
    state = Mock()
    state.get_ui_language.return_value = get_translator().current_language

    window = MainWindow(state, services)
    qtbot.addWidget(window)

    assert reloads == []
    assert not window.lang_button.icon().isNull()
    assert window.lang_button.toolTip() == tr("widget.language_selector.tooltip")


def test_language_change_keeps_the_page_label_of_the_next_button(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = FinishPage(window.state_manager, window.services)
    window.register_page(page)
    window.show_page("last")
    current, other = _two_languages()

    try:
        window.lang_button.select_language(other)
        assert window.btn_next.text() == FINISH
        assert window.btn_previous.text() == tr("button.previous")
    finally:
        get_translator().set_language(current)


def test_navigation_skips_pages_in_both_directions(window: MainWindow) -> None:
    pages = [FinishPage(window.state_manager, window.services) for _ in range(3)]
    for index, page in enumerate(pages):
        page.get_page_id = lambda index=index: f"page{index}"
        window.register_page(page)
    pages[1].should_skip_page = lambda: True

    window.show_page("page0")
    window.btn_next.click()
    assert window.current_page_id == "page2"

    window.btn_previous.click()
    assert window.current_page_id == "page0"


def test_page_buttons_are_shown_only_on_their_page(window: MainWindow) -> None:
    first, second = (
        FinishPage(window.state_manager, window.services),
        FinishPage(window.state_manager, window.services),
    )
    second.get_page_id = lambda: "other"
    button = QPushButton("extra")
    first.get_additional_buttons = lambda: [button]
    window.register_page(first)
    window.register_page(second)
    window.show()

    window.show_page("last")
    assert button.isVisible()

    window.show_page("other")
    assert not button.isVisible()

    window.show_page("last")
    assert button.isVisible()


def test_game_icon_falls_back_to_the_default_symbol(window: MainWindow) -> None:
    game = GameDefinition.from_dict(
        {"id": "unknown_game", "name": "Unknown", "sequences": [{"game": "bg2ee"}]}
    )

    window._on_game_changed(game)

    assert window.game_label.pixmap().isNull()
    assert window.game_label.text()


# ========================================
# LANGUAGE SELECTOR
# ========================================


def test_language_selector_notifies_only_real_changes(qtbot: QtBot) -> None:
    current, other = _two_languages()
    selector = LanguageSelector(get_translator().get_available_languages())
    qtbot.addWidget(selector)
    changes: list[str] = []
    selector.language_changed.connect(changes.append)

    selector.select_language(other)
    selector.select_language(other)
    selector.select_language("xx_XX")
    selector.select_language(current)

    assert changes == [other, current]
    assert not selector.icon().isNull()


# ========================================
# SORTABLE LANGUAGES
# ========================================


def test_sortable_languages_follow_the_given_order(qtbot: QtBot) -> None:
    languages = SortableLanguages()
    qtbot.addWidget(languages)
    order = languages.get_order()

    languages.set_order([order[-1], order[0]])

    assert languages.get_order() == [order[-1], order[0], *order[1:-1]]


def _drop(languages: SortableLanguages, dragged_code: str, before_code: str) -> None:
    """Drop an icon just left of another one, as a mouse drag would."""
    QApplication.processEvents()  # lays the icons out at their current positions
    icons = {icon.code: icon for icon in languages.findChildren(SortableIcon)}
    target = icons[before_code]
    event = Mock()
    event.source.return_value = icons[dragged_code]
    event.position.return_value.toPoint.return_value = QPoint(target.x() + 1, 5)
    languages.dropEvent(event)


def test_dropping_an_icon_moves_it_before_the_hovered_one(qtbot: QtBot) -> None:
    languages = SortableLanguages()
    qtbot.addWidget(languages)
    languages.resize(1000, languages.height())
    languages.show()
    qtbot.waitExposed(languages)
    first, second, third, *rest = languages.get_order()

    _drop(languages, third, first)
    assert languages.get_order() == [third, first, second, *rest]

    _drop(languages, third, second)
    assert languages.get_order() == [first, third, second, *rest]


# ========================================
# FOLDERS AND GAMES
# ========================================


@pytest.fixture
def type_page(qtbot: QtBot) -> InstallationTypePage:
    game = GameDefinition.from_dict(
        {"id": "bg2ee", "name": "Shadows", "sequences": [{"game": "bg2ee"}]}
    )
    services = Mock()
    state = Mock()
    services.games.get.side_effect = {"bg2ee": game}.get
    services.games.get_all.return_value = [game]
    page = InstallationTypePage(state, services)
    qtbot.addWidget(page)
    page.retranslate_ui()
    return page


def test_game_folder_texts_name_the_game(
    type_page: InstallationTypePage, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    selector = type_page.folder_widgets["bg2ee"]
    browse = Mock(return_value=str(tmp_path))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", browse)

    selector.browse_btn.click()

    assert selector.label.text() == tr("page.type.game_folder", game="Shadows")
    assert browse.call_args.args[1] == tr("page.type.select_game_folder_title", game="Shadows")
    assert selector.get_path() == str(tmp_path)


def test_folder_icon_follows_the_path_state(
    type_page: InstallationTypePage, tmp_path: Path
) -> None:
    selector = type_page.download_folder

    assert selector.icon_action.icon().isNull()
    selector.set_path(str(tmp_path))
    valid_icon = selector.icon_action.icon().pixmap(16, 16).toImage()
    selector.set_path(str(tmp_path / "missing" / "folder"))
    error_icon = selector.icon_action.icon().pixmap(16, 16).toImage()
    selector.set_path("")

    assert not valid_icon.isNull()
    assert not error_icon.isNull()
    assert valid_icon != error_icon
    assert selector.icon_action.icon().isNull()


class CountingValidator(ExistingFolderValidator):
    def __init__(self) -> None:
        self.paths: list[str] = []

    def validate(self, path: str) -> ValidationResult:
        self.paths.append(path)
        return super().validate(path)


@pytest.fixture
def typed_selector(qtbot: QtBot) -> FolderSelector:
    selector = FolderSelector(
        "page.type.game_folder", "page.type.select_game_folder_title", CountingValidator()
    )
    qtbot.addWidget(selector)
    return selector


def test_typed_path_is_validated_once_the_typing_pauses(
    qtbot: QtBot, typed_selector: FolderSelector, tmp_path: Path
) -> None:
    validator = typed_selector.validator

    qtbot.keyClicks(typed_selector.path_input, str(tmp_path))

    assert validator.paths == []
    qtbot.waitUntil(lambda: validator.paths == [str(tmp_path)])
    assert typed_selector.icon_action.toolTip() == ""


def test_typed_path_is_validated_before_its_state_is_read(
    typed_selector: FolderSelector, tmp_path: Path
) -> None:
    typed_selector.set_path(str(tmp_path))
    assert typed_selector.is_valid()

    typed_selector.path_input.setText(str(tmp_path / "missing"))

    assert not typed_selector.is_valid()


def test_hover_paints_the_row_without_changing_its_cells(qtbot: QtBot) -> None:
    table = HoverTableWidget()
    qtbot.addWidget(table)
    table.setRowCount(2)
    table.setColumnCount(2)
    for row in range(2):
        for column in range(2):
            table.setItem(row, column, QTableWidgetItem(""))
    table.resize(300, 200)
    table.show()
    changes = []
    table.model().dataChanged.connect(lambda *args: changes.append(args))

    pointed = QPointF(table.visualRect(table.model().index(1, 0)).center())
    QApplication.sendEvent(
        table.viewport(),
        QMouseEvent(
            QEvent.Type.MouseMove,
            pointed,
            table.viewport().mapToGlobal(pointed),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        ),
    )
    image = table.viewport().grab().toImage()

    def color_of(row: int, column: int) -> str:
        cell = table.visualRect(table.model().index(row, column))
        return image.pixelColor(cell.left() + 2, cell.center().y()).name()

    hover = QColor(COLOR_BACKGROUND_SECONDARY).name()
    assert (color_of(1, 0), color_of(1, 1)) == (hover, hover)
    assert color_of(0, 1) != hover
    assert changes == []


def test_weidu_output_is_written_together_in_the_order_received(qtbot: QtBot) -> None:
    panel = InstallationLogPanel()
    qtbot.addWidget(panel)
    document = panel._text.document()

    panel.append_stream("Installing ", "stdout")
    panel.append_stream("[Core]\n", "stdout")
    panel.append_stream("ERROR\n", STDERR_STREAM)
    assert document.toPlainText() == ""
    qtbot.waitUntil(lambda: document.toPlainText() == "Installing [Core]\nERROR\n")

    panel.append_stream("SUCCESSFULLY INSTALLED\n", "stdout")
    panel.append("Stopped")

    assert panel.text() == "Installing [Core]\nERROR\nSUCCESSFULLY INSTALLED\nStopped\n"
    error = QTextCursor(document.findBlockByNumber(1))
    error.movePosition(QTextCursor.MoveOperation.Right)
    assert error.charFormat().foreground().color() == QColor(COLOR_ERROR)


def test_game_button_without_icon_shows_the_default_symbol(qtbot: QtBot) -> None:
    game = GameDefinition.from_dict(
        {"id": "unknown_game", "name": "Unknown", "sequences": [{"game": "bg2ee"}]}
    )

    button = GameButton(game)
    qtbot.addWidget(button)

    assert button.icon_label.pixmap().isNull()
    assert button.icon_label.text()
    assert button.name_label.text() == "Unknown"


# ========================================
# FLOW LAYOUT
# ========================================


def test_flow_layout_wraps_its_items(qtbot: QtBot) -> None:
    container = QWidget()
    qtbot.addWidget(container)
    layout = FlowLayout(container, spacing=10)
    labels = [QLabel("x") for _ in range(3)]
    for label in labels:
        label.setFixedSize(40, 20)
        layout.addWidget(label)

    assert layout.heightForWidth(200) == 20
    assert layout.heightForWidth(95) == 50
    layout.setGeometry(QRect(0, 0, 95, 50))
    assert [label.pos().toTuple() for label in labels] == [(0, 0), (50, 0), (0, 30)]
