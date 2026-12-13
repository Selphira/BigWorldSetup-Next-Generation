"""Quick installation chosen on the first page: WeiDU.log files, summary, then Install."""

import html
from pathlib import Path
from unittest.mock import Mock

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton
import pytest
from pytestqt.qtbot import QtBot

from constants import QUICK_INSTALL_PAGE_ID
from core.ComponentReference import IndexManager
from core.GameManager import GameManager
from core.GameModels import GameDefinition
from core.InstallationConfig import InstallationConfig
from core.ModManager import ModManager
from core.TranslationManager import tr
from tests.conftest import ModCatalogue, services_for
from ui.pages.installation_type.QuickSummaryPanel import COL_ACTION, COL_CAUSE
from ui.pages.InstallationType import InstallationTypePage
from ui.Stylesheet import ICON_ERROR, ICON_WARNING

MODS = [
    {
        "id": mod_id,
        "tp2": mod_id,
        "version": "1.0",
        "games": ["eet"],
        "components": {"0": {"type": "std"}},
        "files": [{"filename": f"{mod_id}.zip", "size": 10, "download": "https://x.invalid"}],
    }
    for mod_id in ("early", "late")
]


@pytest.fixture
def state(tmp_path: Path) -> Mock:
    games = {
        key: GameDefinition.from_dict({"id": key, "name": key, "sequences": [{"game": key}]})
        for key in ("sod", "bg2ee")
    }
    games["eet"] = GameDefinition.from_dict(
        {"id": "eet", "name": "EET", "sequences": [{"game": "sod"}, {"game": "bg2ee"}]}
    )
    mods = {}
    for mod_data in MODS:
        ModManager._register_components(
            {"links": {}, **mod_data}, mods, IndexManager.get_indexes()
        )

    game_manager = GameManager(tmp_path)
    game_manager.games.update(games)
    state = Mock()
    state.config = InstallationConfig()
    state.services = services_for(
        state, tmp_path, mods=ModCatalogue(list(mods.values())), games=game_manager
    )
    state.get_game_folders.return_value = {}
    state.get_download_folder.return_value = None
    state.get_backup_folder.return_value = None
    state.get_selected_game.return_value = None
    state.get_languages_order.return_value = ["en_US"]
    return state


@pytest.fixture
def page(qtbot: QtBot, tmp_path: Path, state: Mock) -> InstallationTypePage:
    """EET chosen with valid folders, in quick mode."""
    page = InstallationTypePage(state, state.services)
    qtbot.addWidget(page)
    page.retranslate_ui()
    page._on_game_selected(page.services.games.get("eet"))
    selectors = {**page.folder_widgets, "downloads": page.download_folder}
    selectors["backups"] = page.backup_folder
    for name, selector in selectors.items():
        folder = tmp_path / name
        folder.mkdir()
        selector.set_path(str(folder))
    page._on_mode_selected(True)
    return page


def write_log(path: Path, *lines: str) -> str:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


def choose_logs(page: InstallationTypePage, tmp_path: Path, second: str) -> None:
    first = write_log(tmp_path / "sod.log", "~EARLY/EARLY.TP2~ #0 #0 // Early: 1.0")
    page.quick_panel.set_log_paths({0: first, 1: write_log(tmp_path / "bg2ee.log", second)})


def test_quick_mode_asks_one_weidu_log_per_sequence_before_installing(
    page: InstallationTypePage,
) -> None:
    assert page.quick_panel.isVisibleTo(page)
    assert list(page.quick_panel.log_paths()) == [0, 1]
    assert not page.can_go_to_next_page()
    config = page.get_next_button_config()
    assert config.text == tr("page.type.quick.btn_install")
    assert not config.enabled

    page._on_mode_selected(False)

    assert not page.quick_panel.isVisibleTo(page)
    assert page.can_go_to_next_page()
    assert page.get_next_page_id() is None


def test_install_replaces_the_selection_and_order_by_those_of_the_logs(
    page: InstallationTypePage, state: Mock, tmp_path: Path
) -> None:
    replaced = []
    page.state_replaced.connect(lambda: replaced.append(True))
    choose_logs(page, tmp_path, "~LATE/LATE.TP2~ #0 #0 // Late: 1.0")

    assert page.quick_panel.summary.archive_count == 2
    assert page.can_go_to_next_page()
    assert page.validate()

    state.set_selected_components.assert_called_once_with(["early:0", "late:0"])
    state.set_install_order.assert_called_once_with({0: ["early:0"], 1: ["late:0"]})
    assert replaced == [True]
    assert page.get_next_page_id() == QUICK_INSTALL_PAGE_ID
    # The quick installation page starts a new run, with an empty report
    options = state.config.quick_install
    assert options.start_requested
    assert options.set_aside_entries == []
    assert options.left_out_mods == []


def test_custom_mode_takes_the_selection_and_order_of_the_logs(
    page: InstallationTypePage, state: Mock, tmp_path: Path
) -> None:
    choose_logs(page, tmp_path, "~LATE/LATE.TP2~ #0 #0 // Late: 1.0")

    page._on_mode_selected(False)

    state.set_selected_components.assert_called_once_with(["early:0", "late:0"])
    state.set_install_order.assert_called_once_with({0: ["early:0"], 1: ["late:0"]})
    page._on_mode_selected(False)
    state.set_install_order.assert_called_once()


def issue_rows(page: InstallationTypePage) -> list[tuple[str, ...]]:
    table = page.summary_panel.issues_table
    return [
        tuple(table.item(row, column).text() for column in range(COL_ACTION))
        for row in range(table.rowCount())
    ]


def archive_buttons(page: InstallationTypePage) -> list[QPushButton]:
    table = page.summary_panel.issues_table
    cells = (table.cellWidget(row, COL_ACTION) for row in range(table.rowCount()))
    return [button for cell in cells if cell for button in cell.findChildren(QPushButton)]


def test_summary_is_laid_over_the_folders_once_the_logs_give_a_plan(
    page: InstallationTypePage, tmp_path: Path
) -> None:
    assert page.content_stack.currentWidget() is not page.summary_panel
    assert not page.quick_panel.show_summary_button.isEnabled()

    choose_logs(page, tmp_path, "~LATE/LATE.TP2~ #0 #0 // Late: 1.0")

    assert page.content_stack.currentWidget() is page.summary_panel
    # Laid over the game selection too
    assert page.content_stack.isAncestorOf(page.mode_title)
    page.summary_panel.back_button.click()
    assert page.content_stack.currentWidget() is not page.summary_panel
    # Installing needs no summary on screen
    assert page.can_go_to_next_page()
    page.quick_panel.show_summary_button.click()
    assert page.content_stack.currentWidget() is page.summary_panel


def test_unknown_entries_are_reported_by_mod_and_skipped(
    page: InstallationTypePage, state: Mock, tmp_path: Path
) -> None:
    choose_logs(
        page,
        tmp_path,
        "~GONE/GONE.TP2~ #0 #0 // Gone: v2.0\n"
        "~GONE/GONE.TP2~ #0 #4 // Gone again: v2.0\n"
        "~SETUP-LATE.TP2~ #0 #7 // Renumbered: v0.9",
    )

    assert html.escape(tr("page.type.quick.summary.unresolved")) in (
        page.summary_panel.summary_label.text()
    )
    assert issue_rows(page) == [
        # A mod missing from the catalogue takes one row, whatever its components
        (ICON_ERROR, "bg2ee", "GONE/GONE.TP2", "", tr("page.type.quick.cause.unknown_mod")),
        (
            ICON_ERROR,
            "bg2ee",
            "late",
            tr("page.type.quick.issue.component", number="7", name="Renumbered"),
            tr(
                "page.type.quick.issue.versions",
                cause=tr("page.type.quick.cause.unknown_component"),
                logged="v0.9",
                catalogue="1.0",
            ),
        ),
    ]
    assert page.can_go_to_next_page()
    assert page.validate()
    state.set_selected_components.assert_called_once_with(["early:0"])
    # Skipped entries are kept for the report of the run
    assert state.config.quick_install.set_aside_entries == ["gone:0", "gone:4", "late:7"]


def test_version_differing_from_the_catalogue_is_a_warning_detailed_by_its_tooltip(
    page: InstallationTypePage, tmp_path: Path
) -> None:
    choose_logs(page, tmp_path, "~LATE/LATE.TP2~ #0 #0 // Late: v2.0")

    cause = tr(
        "page.type.quick.issue.versions",
        cause=tr("page.type.quick.cause.version_mismatch"),
        logged="v2.0",
        catalogue="1.0",
    )
    assert issue_rows(page) == [(ICON_WARNING, "", "late", "", cause)]
    assert page.summary_panel.issues_table.item(0, COL_CAUSE).toolTip() == tr(
        "page.type.quick.cause_detail.version_mismatch", logged="v2.0", catalogue="1.0"
    )


def test_mod_missing_from_the_catalogue_offers_once_to_provide_its_archive(
    page: InstallationTypePage, tmp_path: Path
) -> None:
    first = write_log(tmp_path / "sod.log", "~GONE/GONE.TP2~ #0 #0 // Gone: v2.0")
    second = write_log(
        tmp_path / "bg2ee.log",
        "~GONE/GONE.TP2~ #0 #1 // Gone: v2.0",
        "~LATE/LATE.TP2~ #0 #9 // L",
    )
    page.quick_panel.set_log_paths({0: first, 1: second})

    buttons = archive_buttons(page)

    # The catalogue knows LATE: its missing component offers nothing
    assert [button.text() for button in buttons] == [tr("page.type.quick.archive.button")]
    assert buttons[0].isEnabled()
    assert buttons[0].cursor().shape() == Qt.CursorShape.PointingHandCursor


def test_archive_is_looked_for_in_the_download_folder_first(
    page: InstallationTypePage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    start_dirs = []
    monkeypatch.setattr(
        "ui.pages.installation_type.QuickSummaryPanel.select_archive_file",
        lambda _parent, start_dir: start_dirs.append(start_dir),
    )
    choose_logs(page, tmp_path, "~GONE/GONE.TP2~ #0 #0 // Gone: v2.0")

    archive_buttons(page)[0].click()

    assert start_dirs == [tmp_path / "downloads"]


def test_archive_cannot_be_provided_without_a_download_folder(
    page: InstallationTypePage, tmp_path: Path
) -> None:
    page.download_folder.set_path("")

    choose_logs(page, tmp_path, "~GONE/GONE.TP2~ #0 #0 // Gone: v2.0")

    (button,) = archive_buttons(page)
    assert not button.isEnabled()
    assert button.toolTip() == tr("page.type.quick.archive.no_download_folder")


def test_modded_game_without_backup_blocks_the_installation(
    page: InstallationTypePage, tmp_path: Path
) -> None:
    (Path(page.folder_widgets["bg2ee"].get_path()) / "WeiDU.log").write_text(
        "~OLD/OLD.TP2~ #0 #0 // Old\n", encoding="utf-8"
    )

    choose_logs(page, tmp_path, "~LATE/LATE.TP2~ #0 #0 // Late: 1.0")

    assert not page.quick_panel.summary.can_install
    assert not page.can_go_to_next_page()
    assert html.escape(tr("page.type.quick.folder.blocked", game="bg2ee")) in (
        page.summary_panel.summary_label.text()
    )


def test_weidu_logs_are_kept_in_memory_only_until_a_new_run(
    page: InstallationTypePage, state: Mock, tmp_path: Path
) -> None:
    choose_logs(page, tmp_path, "~LATE/LATE.TP2~ #0 #0 // Late: 1.0")
    chosen = page.quick_panel.log_paths()

    page.save_state()
    page.load_state()

    assert str(tmp_path / "sod.log") not in str(state.config.to_dict())
    assert page.quick_panel.log_paths() == chosen

    page.on_workflow_reset()

    assert page.quick_panel.log_paths() == {0: "", 1: ""}
    assert page.quick_panel.plan is None
