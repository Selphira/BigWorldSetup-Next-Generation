"""Multi-selection drop-down: minimum selection, notifications and rebuilt entries."""

from unittest.mock import Mock

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QCheckBox, QLabel
import pytest
from pytestqt.qtbot import QtBot

from ui.widgets.MultiSelectComboBox import MultiSelectComboBox

LANGUAGES = {"en": "English", "fr": "Français", "de": "Deutsch"}


@pytest.fixture
def combo(qtbot: QtBot) -> MultiSelectComboBox:
    combo = MultiSelectComboBox()
    qtbot.addWidget(combo)
    combo.set_items(LANGUAGES)
    return combo


def checkbox(combo: MultiSelectComboBox, text: str) -> QCheckBox:
    return next(box for box in combo.findChildren(QCheckBox) if box.text() == text)


def live_checkboxes(combo: MultiSelectComboBox) -> list[QCheckBox]:
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    return combo.findChildren(QCheckBox)


# ========================================
# Characterization
# ========================================


def test_selected_keys_are_the_given_ones(combo: MultiSelectComboBox) -> None:
    combo.set_selected_keys(["fr", "de"])

    assert sorted(combo.selected_keys()) == ["de", "fr"]
    assert checkbox(combo, "Français").isChecked()
    assert not checkbox(combo, "English").isChecked()


def test_an_empty_selection_falls_back_to_the_first_item(combo: MultiSelectComboBox) -> None:
    combo.set_selected_keys([])

    assert combo.selected_keys() == ["en"]


def test_the_last_selected_item_cannot_be_unchecked(combo: MultiSelectComboBox) -> None:
    combo.set_selected_keys(["fr"])
    notifications = Mock()
    combo.selection_changed.connect(notifications)

    checkbox(combo, "Français").setChecked(False)

    assert checkbox(combo, "Français").isChecked()
    assert combo.selected_keys() == ["fr"]
    notifications.assert_not_called()


def test_checking_an_item_notifies_the_new_selection(combo: MultiSelectComboBox) -> None:
    combo.set_selected_keys(["fr"])
    notifications = Mock()
    combo.selection_changed.connect(notifications)

    checkbox(combo, "Deutsch").setChecked(True)

    notifications.assert_called_once()
    assert sorted(notifications.call_args.args[0]) == ["de", "fr"]


# ========================================
# Notifications and entries
# ========================================


def test_loading_items_then_selection_notifies_once(qtbot: QtBot) -> None:
    combo = MultiSelectComboBox()
    qtbot.addWidget(combo)
    notifications = Mock()
    combo.selection_changed.connect(notifications)

    combo.set_items(LANGUAGES)
    combo.set_selected_keys(["fr"])

    notifications.assert_called_once_with(["fr"])


def test_loading_items_again_replaces_them_and_keeps_the_selection(
    combo: MultiSelectComboBox,
) -> None:
    combo.set_selected_keys(["fr", "de"])

    combo.set_items({"fr": "Français", "de": "Deutsch", "it": "Italiano"})

    assert [box.text() for box in live_checkboxes(combo)] == ["Français", "Deutsch", "Italiano"]
    assert combo.selected_keys() == ["fr", "de"]


def test_selected_keys_follow_the_item_order(combo: MultiSelectComboBox) -> None:
    combo.set_selected_keys(["de", "en"])

    assert combo.selected_keys() == ["en", "de"]


def test_selection_changes_reuse_the_entries_of_the_field(combo: MultiSelectComboBox) -> None:
    combo.set_selected_keys(["fr"])
    entries = set(combo.findChildren(QLabel))

    checkbox(combo, "Deutsch").setChecked(True)
    checkbox(combo, "Français").setChecked(False)

    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert set(combo.findChildren(QLabel)) == entries
    assert combo.selected_keys() == ["de"]
