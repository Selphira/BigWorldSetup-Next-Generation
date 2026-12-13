"""Notifications drawing the attention of a user who left the window."""

from unittest.mock import Mock

from PySide6.QtWidgets import QApplication, QSystemTrayIcon, QWidget
import pytest
from pytestqt.qtbot import QtBot

from ui.DesktopNotifier import DesktopNotifier


@pytest.fixture
def window(qtbot: QtBot) -> QWidget:
    window = QWidget()
    qtbot.addWidget(window)
    return window


@pytest.fixture
def alerts(monkeypatch: pytest.MonkeyPatch) -> Mock:
    alert = Mock()
    monkeypatch.setattr(QApplication, "alert", alert)
    return alert


@pytest.fixture
def messages(monkeypatch: pytest.MonkeyPatch) -> Mock:
    show_message = Mock()
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: True)
    monkeypatch.setattr(QSystemTrayIcon, "show", lambda tray: None)
    monkeypatch.setattr(QSystemTrayIcon, "showMessage", show_message)
    return show_message


def test_inactive_window_flashes_and_shows_a_notification(
    window: QWidget, alerts: Mock, messages: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(window, "isActiveWindow", lambda: False)

    DesktopNotifier(lambda: window).notify("BWS-NG", "Installation complete")

    alerts.assert_called_once_with(window)
    assert messages.call_args.args[:2] == ("BWS-NG", "Installation complete")


def test_active_window_needs_no_notification(
    window: QWidget, alerts: Mock, messages: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(window, "isActiveWindow", lambda: True)

    DesktopNotifier(lambda: window).notify("BWS-NG", "Installation complete")

    alerts.assert_called_once_with(window)
    messages.assert_not_called()


def test_without_system_tray_the_window_still_flashes(
    window: QWidget, alerts: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(window, "isActiveWindow", lambda: False)
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: False)

    DesktopNotifier(lambda: window).notify("BWS-NG", "Installation complete")

    alerts.assert_called_once_with(window)
