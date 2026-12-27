"""Building blocks shared by the pages: validation overrides, confirmation, import button, folders."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtCore import QCoreApplication, QEvent, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMessageBox
import pytest
import shiboken6

from core.InstallationConfig import InstallationConfig
from core.TranslationManager import tr
from ui.pages.BasePage import BasePage
from ui.pages.InstallOrder import InstallOrderPage
from ui.widgets.ValidationOverrides import ValidationOverrides


class StubPage(BasePage):
    def get_page_title(self) -> str:
        return "Stub"

    def get_page_id(self) -> str:
        return "stub"


@pytest.fixture
def page(qtbot) -> StubPage:
    page = StubPage(Mock(), Mock())
    qtbot.addWidget(page)
    return page


@pytest.fixture
def overrides(qtbot) -> ValidationOverrides:
    widget = ValidationOverrides("page.order.ignore_warnings", "page.order.ignore_errors")
    qtbot.addWidget(widget)
    return widget


# ========================================
# Validation overrides
# ========================================


def test_unignored_problems_block_and_ignored_ones_do_not(overrides) -> None:
    assert not overrides.blocks(has_errors=False, has_warnings=False)
    assert overrides.blocks(has_errors=True, has_warnings=False)
    assert overrides.blocks(has_errors=False, has_warnings=True)

    overrides._chk_ignore_warnings.setChecked(True)
    assert not overrides.blocks(has_errors=False, has_warnings=True)
    assert overrides.blocks(has_errors=True, has_warnings=True)

    overrides._chk_ignore_errors.setChecked(True)
    assert not overrides.blocks(has_errors=True, has_warnings=True)


def test_ignoring_errors_alone_still_blocks_on_warnings(overrides) -> None:
    overrides._chk_ignore_errors.setChecked(True)

    assert overrides.blocks(has_errors=True, has_warnings=True)
    assert not overrides.blocks(has_errors=True, has_warnings=False)


def test_toggling_a_checkbox_reports_a_change(qtbot, overrides) -> None:
    with qtbot.waitSignal(overrides.changed, timeout=100):
        overrides._chk_ignore_errors.setChecked(True)


def test_labels_count_the_violations_and_omit_zero(overrides) -> None:
    label = tr("page.order.ignore_warnings")
    error = SimpleNamespace(is_error=True, is_warning=False)
    warning = SimpleNamespace(is_error=False, is_warning=True)

    overrides.show_counts([warning, warning, error])
    overrides.retranslate()
    assert overrides._chk_ignore_warnings.text() == f"{label} (2)"
    assert overrides._chk_ignore_errors.text() == f"{tr('page.order.ignore_errors')} (1)"

    overrides.show_counts([])
    assert overrides._chk_ignore_warnings.text() == label


def test_overrides_are_kept_under_the_existing_option_keys(overrides) -> None:
    config = InstallationConfig.from_dict(
        {"install_order_ignore_errors": True, "install_order_ignore_warnings": False}
    )

    overrides.load_state(config.order)
    overrides._chk_ignore_warnings.setChecked(True)
    overrides.save_state(config.order)

    assert overrides._chk_ignore_errors.isChecked()
    saved = config.to_dict()
    assert saved["install_order_ignore_errors"] is True
    assert saved["install_order_ignore_warnings"] is True


# ========================================
# Base page helpers
# ========================================


@pytest.mark.parametrize(
    ("refusal", "refuse_by_default", "buttons", "default"),
    [
        (
            QMessageBox.StandardButton.No,
            False,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.NoButton,
        ),
        (
            QMessageBox.StandardButton.No,
            True,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ),
        (
            QMessageBox.StandardButton.Cancel,
            True,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ),
    ],
)
def test_confirmation_offers_yes_and_the_refusal_button(
    page, monkeypatch, refusal, refuse_by_default, buttons, default
) -> None:
    question = Mock(return_value=QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "question", question)

    assert page._confirm("Title", "Message", refusal, refuse_by_default)
    question.assert_called_once_with(page, "Title", "Message", buttons, default)


def test_any_answer_but_yes_is_a_refusal(page, monkeypatch) -> None:
    monkeypatch.setattr(
        QMessageBox, "question", Mock(return_value=QMessageBox.StandardButton.Cancel)
    )

    assert not page._confirm("Title", "Message")


def test_menu_button_triggers_the_chosen_action(qtbot) -> None:
    import_file, import_weidu = Mock(), Mock()

    button, action_file, action_weidu = BasePage._create_menu_button(import_file, import_weidu)
    qtbot.addWidget(button)

    assert button.menu().actions() == [action_file, action_weidu]
    action_weidu.trigger()
    import_weidu.assert_called_once()
    import_file.assert_not_called()


@pytest.mark.parametrize("opened", [True, False])
def test_local_folder_is_opened_through_the_desktop(
    monkeypatch, tmp_path: Path, opened
) -> None:
    open_url = Mock(return_value=opened)
    monkeypatch.setattr(QDesktopServices, "openUrl", open_url)

    assert BasePage._open_local_folder(tmp_path) is opened
    open_url.assert_called_once_with(QUrl.fromLocalFile(str(tmp_path)))


# ========================================
# Order page rebuilt for another game
# ========================================


def test_order_overrides_survive_rebuilds_between_one_and_several_sequences(
    qtbot, rules, catalogue
) -> None:
    games = {
        "eet": SimpleNamespace(
            name="EET",
            has_multiple_sequences=True,
            sequence_count=2,
            sequences=[SimpleNamespace(game="bgee"), SimpleNamespace(game="bg2ee")],
        ),
        "bg2ee": SimpleNamespace(name="BG2EE", has_multiple_sequences=False, sequence_count=1),
        "bgee": SimpleNamespace(name="BGEE"),
    }
    services = Mock()
    state = Mock()
    services.rules = rules
    services.mods = catalogue
    services.games.get.side_effect = games.get
    page = InstallOrderPage(state, services)
    qtbot.addWidget(page)
    overrides = page._validation_overrides

    for game in ("eet", "bg2ee", "eet"):
        state.get_selected_game.return_value = game
        page._rebuild_ui_for_game()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

        assert shiboken6.isValid(overrides)
        assert overrides.window() is page

    assert page._phase_tabs.cornerWidget().isAncestorOf(overrides)
