"""Data read from a WeiDU TP2 file: languages, components and the whole mod."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath
import re
import unicodedata

from core.ComponentRequirement import ComponentOrder, ComponentRequirement

LANG_MAP: dict[str, str] = {
    "american": "en_US",
    "english": "en_US",
    "english_original": "en_US",
    "english_revision": "en_US",
    "en-us": "en_US",
    "en_us": "en_US",
    "franais": "fr_FR",
    "francais": "fr_FR",
    "french": "fr_FR",
    "frenchbg2": "fr_FR",
    "frenchee": "fr_FR",
    "deutsch": "de_DE",
    "dutch": "nl_NL",
    "german": "de_DE",
    "german-sh": "de_DE",
    "italian": "it_IT",
    "italiano": "it_IT",
    "polish": "pl_PL",
    "polski": "pl_PL",
    "castellano": "es_ES",
    "castilian": "es_ES",
    "espanol": "es_ES",
    "spanish": "es_ES",
    "russian": "ru_RU",
    "ru_ru": "ru_RU",
    "chinese": "zh_CN",
    "chinese(simplified)": "zh_CN",
    "chs": "zh_CN",
    "schinese": "zh_CN",
    "schineseee": "zh_CN",
    "simchinese": "zh_CN",
    "simplifiedchinese": "zh_CN",
    "chinese simplified": "zh_CN",
    "chineset": "zh_TW",
    "cht": "zh_TW",
    "tchinese": "zh_TW",
    "traditionalchinese": "zh_TW",
    "korean": "ko_KR",
    "cesky": "cs_CZ",
    "czech": "cs_CZ",
    "bportuguese": "pt_BR",
    "brazilianportuguese": "pt_BR",
    "brazilian_portuguese": "pt_BR",
    "ptbr": "pt_BR",
    "portugues": "pt_PT",
    "portuguese": "pt_PT",
    "faroese": "fo_FO",
    "latin": "la_LA",
    "swedish": "sv_SE",
    "japan": "ja_JP",
    "japanese": "ja_JP",
    "turkce": "tr_TR",
}

# Label of a translation made for the Enhanced Editions, when the mod also
# declares one for the classic games ("Francais pour BG2EE", "pour les EE",
# "BG2EE/EET", "l'edition Enhanced"); "EE" is matched in capitals only.
RE_ENHANCED_EDITION_LABEL = re.compile(r"EE\b|\bEET\b|(?i:\benhanced\b)")


class Tp2ParseError(Exception):
    """Raised when a TP2 file cannot be found, read or parsed."""


def known_language_code(name: str) -> str | None:
    """Return the ISO code LANG_MAP gives a language name, None if it has none."""
    name_lower = name.lower().strip()
    # LANG_MAP spells names without accents: "français" is "francais".
    unaccented = unicodedata.normalize("NFKD", name_lower).encode("ascii", "ignore").decode()
    return LANG_MAP.get(name_lower) or LANG_MAP.get(unaccented)


@dataclass
class LanguageDeclaration:
    """A LANGUAGE declaration of a TP2.

    Attributes:
        display_name: Human-readable language name
        language_code: Normalized ISO language code
        tra_files: Translation file paths
        index: Position in language declaration order
    """

    display_name: str
    language_code: str
    tra_files: list[str]
    index: int

    def __post_init__(self) -> None:
        folder_name = self.language_code.split("/")[-1]
        tra_names = [
            PurePosixPath(tra_file.replace("\\", "/")).stem for tra_file in self.tra_files
        ]
        for name in [folder_name, self.display_name, *tra_names]:
            if language_code := known_language_code(name):
                self.language_code = language_code
                return

        self.language_code = folder_name

    @property
    def is_enhanced_edition(self) -> bool:
        """Whether the label marks a translation made for the Enhanced Editions."""
        return RE_ENHANCED_EDITION_LABEL.search(self.display_name) is not None


@dataclass
class Component:
    """A component of a mod.

    Attributes:
        designated: Unique component identifier
        text_ref: Reference to translation string ID
        text: Direct text (if not using translation reference)
        label: LABEL of the component, by which ID_OF_LABEL designates it
        games: Game codes (lowercase) the component installs on, None when
            unrestricted, empty when on no known game
        requirements: Requirements on other components, in declaration order
        orders: Installation orders its METADATA declares on other mods
        no_log_record: Whether the component is excluded from WeiDU.log
    """

    designated: str
    text_ref: str | None = None
    text: str | None = None
    label: str | None = None
    games: list[str] | None = None
    requirements: list[ComponentRequirement] = field(default_factory=list)
    orders: list[ComponentOrder] = field(default_factory=list)
    no_log_record: bool = False

    def __post_init__(self) -> None:
        if not self.designated:
            raise ValueError("Component designated cannot be empty")


@dataclass
class MucComponent(Component):
    """A mutually exclusive choice: only one of its components can be installed.

    Attributes:
        components: The choices
    """

    components: list[Component] = field(default_factory=list)


@dataclass
class WeiDUTp2:
    """A parsed TP2 file.

    Attributes:
        name: Mod name
        version: Mod version string
        languages: Available language declarations
        components: Components of the mod, the choices of a MUC inside it
        translations: Raw TRA translations {language_code: {ref_id: text}}
        component_translations: Resolved translations {language_code: {designated: text}}
        untranslated_component_labels: Literal labels of a TP2 declaring no
            LANGUAGE, whose language is unknown {designated: text}
    """

    name: str | None = None
    version: str | None = None
    languages: list[LanguageDeclaration] = field(default_factory=list)
    components: list[Component] = field(default_factory=list)
    translations: dict[str, dict[str, str]] = field(default_factory=dict)
    component_translations: dict[str, dict[str, str]] = field(default_factory=dict)
    untranslated_component_labels: dict[str, str] = field(default_factory=dict)

    def installable_components(self) -> list[Component]:
        """List the components that can be installed, the choices of a MUC in its place."""
        return [
            item
            for component in self.components
            for item in (
                component.components if isinstance(component, MucComponent) else [component]
            )
        ]

    def unlogged_components(self) -> set[str]:
        """Identify installable component numbers explicitly excluded from WeiDU.log."""
        return {item.designated for item in self.installable_components() if item.no_log_record}

    def preferred_languages(self) -> list[LanguageDeclaration]:
        """Keep one declaration per language code, in declaration order.

        Among several translations of a language, the one made for the
        Enhanced Editions wins; otherwise the first declared one, which
        is the order of preference of the author.
        """
        preferred: dict[str, LanguageDeclaration] = {}
        for language in self.languages:
            kept = preferred.get(language.language_code)
            if kept is None or (language.is_enhanced_edition and not kept.is_enhanced_edition):
                preferred[language.language_code] = language

        return sorted(preferred.values(), key=lambda language: language.index)
