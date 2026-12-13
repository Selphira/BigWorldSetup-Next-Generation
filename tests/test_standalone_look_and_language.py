"""The application look is shared, and the synchronization tool keeps its own language."""

from collections.abc import Iterator
from pathlib import Path
import re

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
import pytest

from constants import RESOURCES_DIR
from ui import Stylesheet
from ui.Stylesheet import APP_QT_STYLE, apply_theme, load_stylesheet
from util.mod_sync.gui.sync_settings import MOD_SYNC_DEFAULT_LANGUAGE, read_sync_language


@pytest.fixture
def themed_app(qapp: QApplication) -> Iterator[QApplication]:
    """The shared application, given back with its former look to the other tests."""
    stylesheet = qapp.styleSheet()
    icon = qapp.windowIcon()

    # The Qt style only shows its name without a stylesheet wrapping it
    qapp.setStyleSheet("")
    style_name = qapp.style().name()

    yield qapp

    qapp.setStyle(style_name)
    qapp.setStyleSheet(stylesheet)
    qapp.setWindowIcon(icon)


@pytest.fixture
def sync_settings(tmp_path: Path) -> QSettings:
    """Tool settings in a temporary file, never in the user ones."""
    return QSettings(str(tmp_path / "mod_sync.ini"), QSettings.Format.IniFormat)


# ============================================================================
# Theme
# ============================================================================


def test_theme_gives_the_application_look(themed_app: QApplication) -> None:
    apply_theme(themed_app)

    assert themed_app.styleSheet() == load_stylesheet()
    assert not themed_app.windowIcon().isNull()

    # A stylesheet wraps the Qt style, which shows again once the stylesheet is removed
    themed_app.setStyleSheet("")
    assert themed_app.style().name().lower() == APP_QT_STYLE.lower()


def test_theme_resources_are_found_from_any_working_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Qt reads a relative url() from the working directory, not from the application one
    monkeypatch.chdir(tmp_path)
    stylesheet = load_stylesheet()
    # Double quoted, as the application folder may contain an apostrophe
    urls = re.findall(r'url\("([^"]*)"\)', stylesheet)

    assert urls
    assert len(urls) == stylesheet.count("url(")
    for url in urls:
        assert Path(url).is_absolute(), url
        assert Path(url).is_file(), url
        assert Path(url).is_relative_to(RESOURCES_DIR), url


def test_unreadable_theme_leaves_an_empty_stylesheet(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(Stylesheet, "THEMES_DIR", tmp_path)

    assert load_stylesheet() == ""


# ============================================================================
# Tool language
# ============================================================================


def test_tool_keeps_its_chosen_language(sync_settings: QSettings) -> None:
    sync_settings.setValue("language", "de_DE")

    assert read_sync_language(sync_settings) == "de_DE"


def test_tool_speaks_english_until_a_language_is_chosen(sync_settings: QSettings) -> None:
    assert read_sync_language(sync_settings) == MOD_SYNC_DEFAULT_LANGUAGE == "en_US"


def test_unsupported_language_falls_back_to_english(sync_settings: QSettings) -> None:
    sync_settings.setValue("language", "xx_XX")

    assert read_sync_language(sync_settings) == MOD_SYNC_DEFAULT_LANGUAGE
