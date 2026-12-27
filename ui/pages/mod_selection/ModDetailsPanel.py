"""
ModDetailsPanel - Widget displaying detailed information about a selected mod.

This module provides a collapsible panel showing mod metadata including
name, description, links, supported languages, authors, and quality indicators.
"""

from collections.abc import Iterable
import logging

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from constants import FLAGS_DIR
from core.ComponentReference import ComponentReference, IndexManager
from core.Mod import Mod
from core.TranslationManager import get_translator, tr
from core.Url import ModLinkKind, mod_links
from ui.layouts.FlowLayout import FlowLayout
from ui.layouts.LayoutHelpers import clear_layout
from ui.Pixmaps import scaled_pixmap
from ui.Stylesheet import (
    BADGE_HEIGHT,
    BADGE_MIN_WIDTH,
    COLOR_BACKGROUND_PRIMARY,
    COLOR_ERROR,
    COLOR_SUCCESS,
    COLOR_TEXT,
    COLOR_TEXT_UNSELECTED,
    COLOR_WARNING,
    ICON_ERROR,
    ICON_SUCCESS,
    ICON_WARNING,
    MARGIN_SMALL,
    SPACING_MEDIUM,
    SPACING_SMALL,
)
from ui.widgets.LinkLabels import create_link_label

logger = logging.getLogger(__name__)


class ModDetailsPanel(QWidget):
    """Panel displaying detailed mod information."""

    # Layout constants
    PANEL_MIN_WIDTH = 340
    PANEL_PREFERRED_WIDTH = 450
    FLAG_SIZE = 16
    # Indent of the badges and links under their section title
    BADGES_INDENT = 8
    BADGES_SPACING = 6

    LINK_ICONS = {
        ModLinkKind.HOMEPAGE: "🏠",
        ModLinkKind.README: "📄",
        ModLinkKind.DOWNLOAD: "📦",
        ModLinkKind.FORUM: "💬",
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self._indexes = IndexManager.get_indexes()
        self._current_mod: Mod | None = None
        self._setup_ui()

    def _setup_ui(self) -> None:
        """Initialize UI components."""
        layout = QVBoxLayout(self)
        layout.setSpacing(0)
        layout.setContentsMargins(0, 0, 0, 0)

        # Scroll area for content
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setObjectName("mod-detail-panel")

        # Content widget
        self._content_widget = QWidget()
        self._content_layout = QVBoxLayout(self._content_widget)
        self._content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._content_layout.setSpacing(SPACING_MEDIUM)
        self._content_layout.setContentsMargins(0, 0, MARGIN_SMALL, 0)

        # Create sections (initially hidden)
        self._create_header_section()
        self._create_description_section()
        self._create_authors_section()
        self._create_categories_section()
        self._create_games_section()
        self._create_links_section()

        scroll.setWidget(self._content_widget)
        layout.addWidget(scroll)

        # Set size constraints
        self.setMinimumWidth(self.PANEL_MIN_WIDTH)

        # Show placeholder initially
        self._show_placeholder()
        self.retranslate_ui()

    def _create_header_section(self) -> None:
        """Create header with mod name, TP2 name and quality indicator."""
        header_layout = QHBoxLayout()
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(SPACING_SMALL)

        # Mod name
        self._name_label = QLabel()
        self._name_label.setWordWrap(True)
        self._name_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self._name_label.setStyleSheet(f"""
            QLabel {{
                font-size: 16pt;
                font-weight: bold;
                color: {COLOR_TEXT};
            }}
        """)
        header_layout.addWidget(self._name_label, 1)

        self._version_label = QLabel()
        self._version_label.setStyleSheet(f"""
            QLabel {{
                font-size: 9pt;
                color: {COLOR_TEXT};
            }}
        """)
        header_layout.addStretch()
        header_layout.addWidget(self._version_label)

        self._tp2_label = QLabel()
        self._tp2_label.setWordWrap(True)
        self._tp2_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._tp2_label.setStyleSheet(f"""
            QLabel {{
                font-size: 9pt;
                color: {COLOR_TEXT_UNSELECTED};
            }}
        """)

        header_layout2 = QHBoxLayout()
        header_layout2.setContentsMargins(0, 0, 0, 0)
        header_layout2.setSpacing(SPACING_SMALL)

        self._languages_widget = QWidget()
        flags_layout = QHBoxLayout(self._languages_widget)
        flags_layout.setContentsMargins(0, 0, 0, 0)
        flags_layout.setSpacing(4)
        flags_layout.setAlignment(Qt.AlignmentFlag.AlignLeft)
        header_layout2.addWidget(self._languages_widget)

        self._quality_label = QLabel()
        header_layout2.addWidget(self._quality_label)

        self._content_layout.addLayout(header_layout)
        self._content_layout.addWidget(self._tp2_label)
        self._content_layout.addLayout(header_layout2)

    def _create_description_section(self) -> None:
        """Create description section."""
        # Section title
        self._description_title = QLabel()
        self._description_title.setObjectName("mod-detail-section")
        self._content_layout.addWidget(self._description_title)

        # Description text
        self._description_label = QLabel()
        self._description_label.setWordWrap(True)
        self._description_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self._content_layout.addWidget(self._description_label)

    def _create_authors_section(self) -> None:
        self._authors_label = QLabel()
        self._authors_label.setWordWrap(True)
        self._authors_widget, self._authors_title = self._add_titled_section(
            self._authors_label
        )

    def _create_categories_section(self) -> None:
        container, self._categories_badges_layout = self._create_badges_container()
        self._categories_widget, self._categories_title = self._add_titled_section(container)

    def _create_games_section(self) -> None:
        container, self._games_badges_layout = self._create_badges_container()
        self._games_widget, self._games_widget_title = self._add_titled_section(container)

    def _create_links_section(self) -> None:
        container = QWidget()
        self._links_layout = QVBoxLayout(container)
        self._links_layout.setContentsMargins(self.BADGES_INDENT, 0, 0, 0)
        self._links_layout.setSpacing(SPACING_SMALL)
        self._links_widget, self._links_widget_title = self._add_titled_section(container)

    def _add_titled_section(self, content: QWidget) -> tuple[QWidget, QLabel]:
        """Add a section showing a title above its content; both hide with the section."""
        section = QWidget()
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING_SMALL)

        title = QLabel()
        title.setObjectName("mod-detail-section")
        layout.addWidget(title)
        layout.addWidget(content)

        self._content_layout.addWidget(section)
        return section, title

    @classmethod
    def _create_badges_container(cls) -> tuple[QWidget, FlowLayout]:
        container = QWidget()
        badges = FlowLayout(container)
        badges.setContentsMargins(cls.BADGES_INDENT, 0, 0, 0)
        badges.setSpacing(cls.BADGES_SPACING)
        badges.setAlignment(Qt.AlignmentFlag.AlignLeft)
        return container, badges

    @staticmethod
    def _display_name(mod: Mod) -> str:
        """Local name of the mod, followed by its mod name when they differ."""
        if mod.local_name == mod.name:
            return mod.name
        return tr("widget.mod_details.local_name", local_name=mod.local_name, name=mod.name)

    def _update_quality_indicator(self, safe_value: int | None) -> None:
        """Update quality indicator badge."""

        quality_map = {
            2: (ICON_SUCCESS, tr("widget.mod_details.quality.safe"), COLOR_SUCCESS),
            1: (ICON_WARNING, tr("widget.mod_details.quality.caution"), COLOR_WARNING),
            0: (ICON_ERROR, tr("widget.mod_details.quality.avoid"), COLOR_ERROR),
        }

        data = quality_map.get(safe_value)

        if not data:
            self._quality_label.setVisible(False)
            return

        icon, tooltip, color = data

        self._quality_label.setText(icon)
        self._quality_label.setToolTip(tooltip)
        self._quality_label.setStyleSheet(f"""
            QLabel {{
                color: {color};
                font-weight: bold;
                font-size: 9pt;
            }}
        """)
        self._quality_label.setVisible(True)

    def _update_tp2(self, mod: Mod) -> None:
        """Show the TP2 name, except the one generated for a non-WeiDU mod."""
        self._tp2_label.setText(tr("widget.mod_details.tp2", tp2=mod.tp2))
        self._tp2_label.setVisible(mod.weidu and bool(mod.tp2))

    def _update_languages(self, mod: Mod) -> None:
        """Show a flag per language, or its name when the flag cannot be read."""
        if not mod.languages:
            self._languages_widget.setVisible(False)
            return

        flags_layout = self._languages_widget.layout()
        clear_layout(flags_layout)

        for lang_code in sorted(mod.languages.keys()):
            language_name = get_translator().get_language_name(lang_code)
            flag = scaled_pixmap(FLAGS_DIR / f"{lang_code}.png", self.FLAG_SIZE)

            if flag.isNull():
                flag_label = QLabel(language_name)
                flag_label.setStyleSheet(f"""
                    QLabel {{
                        color: {COLOR_TEXT};
                        font-size: 8pt;
                        padding: 2px 4px;
                        background-color: {COLOR_BACKGROUND_PRIMARY};
                        border-radius: 3px;
                    }}
                """)
            else:
                flag_label = QLabel()
                flag_label.setPixmap(flag)
                flag_label.setToolTip(language_name)
            flags_layout.addWidget(flag_label)

        flags_layout.addStretch()

        self._languages_widget.setVisible(True)

    def _update_authors(self, mod: Mod) -> None:
        self._authors_label.setText(", ".join(mod.authors))
        self._authors_widget.setVisible(bool(mod.authors))

    @staticmethod
    def _fill_badges(section: QWidget, badges: FlowLayout, texts: Iterable[str]) -> None:
        """Show a badge per text, or hide the section when there is none."""
        texts = list(texts)
        if not texts:
            section.setVisible(False)
            return

        clear_layout(badges)
        for text in texts:
            badge = QLabel(text)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setMinimumWidth(BADGE_MIN_WIDTH)
            badge.setFixedHeight(BADGE_HEIGHT)
            badge.setObjectName("badge")
            badges.addWidget(badge)

        section.setVisible(True)

    def _update_links(self, mod: Mod) -> None:
        clear_layout(self._links_layout)

        links = mod_links(mod)
        for link in links:
            icon = self.LINK_ICONS[link.kind]
            self._links_layout.addWidget(create_link_label(icon, link.label, link.url))

        self._links_widget.setVisible(bool(links))

    def _show_placeholder(self) -> None:
        """Show placeholder when no mod is selected."""
        self._current_mod = None
        self._content_widget.setVisible(False)

    # ========================================
    # PUBLIC API
    # ========================================

    def update_for_reference(self, reference: ComponentReference, force: bool = False) -> None:
        """Update panel with mod information."""
        resolved = self._indexes.resolve(reference)
        mod = None if not resolved else resolved if reference.is_mod() else resolved.mod

        self.update_for_mod(mod, force)

    def update_for_mod(self, mod: Mod, force: bool = False) -> None:
        """Update panel with mod information."""
        if mod is None:
            self._show_placeholder()
            return

        # Check if we're showing the same mod
        if self._current_mod == mod and not force:
            return

        self._content_widget.setVisible(True)
        self._current_mod = mod

        # Update header
        self._name_label.setText(self._display_name(mod))
        self._update_tp2(mod)
        self._update_quality_indicator(mod.safe)

        # Version (if available)
        version = mod.version
        if version:
            self._version_label.setText(version)
            self._version_label.setVisible(True)
        else:
            self._version_label.setVisible(False)

        # Update description
        description = (
            mod.description if mod.description else tr("widget.mod_details.no_description")
        )
        self._description_label.setText(description)

        # Update metadata
        self._update_languages(mod)
        self._update_authors(mod)
        self._fill_badges(
            self._categories_widget, self._categories_badges_layout, mod.categories
        )
        self._fill_badges(self._games_widget, self._games_badges_layout, mod.games)

        # Update links
        self._update_links(mod)

        logger.debug(f"Updated mod details for: {mod.name}")

    # ========================================
    # Translation Support
    # ========================================

    def retranslate_ui(self) -> None:
        """Update UI text after language change."""
        self._tp2_label.setToolTip(tr("widget.mod_details.tp2_tooltip"))
        self._description_title.setText(tr("widget.mod_details.description"))
        self._authors_title.setText(tr("widget.mod_details.authors"))
        self._categories_title.setText(tr("widget.mod_details.categories"))
        self._games_widget_title.setText(tr("widget.mod_details.games"))
        self._links_widget_title.setText(tr("widget.mod_details.links"))

        if self._current_mod:
            self.update_for_mod(self._current_mod, True)
