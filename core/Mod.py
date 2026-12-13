"""Type-safe classes for representing mods and their components."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
import logging
from typing import Any, Protocol

from core.NonWeiDUCopyRules import CopyRule, declared_copy_rules
from core.Platform import current_platform

logger = logging.getLogger(__name__)


class ModLookup(Protocol):
    """Catalogue read access by mod identifier."""

    def get_mod_by_id(self, mod_id: str) -> Mod | None: ...


class ComponentType(Enum):
    """Component type classification."""

    STD = "std"  # Standard single component
    MUC = "muc"  # Mutually Exclusive Choices
    SUB = "sub"  # Component with sub-prompts
    DWN = "dwn"  # Download component

    def __str__(self) -> str:
        return self.value


def component_text_keys(comp_key: str, comp_data: dict[str, Any]) -> list[str]:
    """Translation keys of a raw component: its own, its MUC options, its SUB prompts and answers."""
    keys = [comp_key]
    comp_type = comp_data.get("type")

    if comp_type == ComponentType.MUC.value:
        keys.extend(comp_data.get("components", []))

    elif comp_type == ComponentType.SUB.value:
        for prompt_key, prompt_data in comp_data.get("prompts", {}).items():
            prompt_ref = f"{comp_key}.{prompt_key}"
            keys.append(prompt_ref)
            keys.extend(f"{prompt_ref}.{option}" for option in prompt_data.get("options", []))

    return keys


@dataclass(frozen=True, slots=True)
class Prompt:
    """
    Represents a prompt in a SUB component.

    Attributes:
        key: Prompt identifier
        default: Default option key
        options: Available options for this prompt
    """

    key: str
    default: str
    options: tuple[str, ...]  # Tuple for immutability and memory efficiency

    def has_option(self, option: str) -> bool:
        """Check if an option exists in this prompt."""
        return option in self.options


@dataclass(slots=True)
class Component:
    """
    Base class for all component types.

    Attributes:
        key: Unique component identifier
        text: Translated component text
        comp_type: Component type (std, muc, sub, dwn)
    """

    key: str
    text: str
    category: str
    comp_type: ComponentType
    games: list[str]
    mod: Mod

    def get_name(self):
        return self.text

    def is_muc(self) -> bool:
        """Check if component is MUC type."""
        return self.comp_type == ComponentType.MUC

    def is_sub(self) -> bool:
        """Check if component is SUB type."""
        return self.comp_type == ComponentType.SUB

    def is_dwn(self) -> bool:
        """Check if component is DWN type."""
        return self.comp_type == ComponentType.DWN

    def supports_game(self, game: str) -> bool:
        """Check if mod supports a game."""
        if self.games:
            return game in self.games

        return game in self.mod.games

    def get_categories(self) -> tuple[str, ...]:
        """Categories listing the component: its own, otherwise its mod's declared ones."""
        if self.category:
            return (self.category,)

        return self.mod.declared_categories

    def __hash__(self) -> int:
        """Make component hashable for use in sets/dicts."""
        return hash(self.key)

    def __eq__(self, other: object) -> bool:
        """Compare components by key."""
        if not isinstance(other, Component):
            return NotImplemented
        return self.key == other.key


@dataclass(slots=True)
class MucComponent(Component):
    """
    Component with mutually exclusive choices.

    Additional attributes:
        default: Default option key
        options: Keys of the options this choice owns
        components: Options by key, labelled "Parent text -> Option text"
    """

    default: str
    options: list[str]
    components: dict[str, Component]

    def has_option(self, option_key: str) -> bool:
        """Check if an option exists."""
        return option_key in self.options


@dataclass(slots=True)
class SubComponent(Component):
    """
    Component with sub-prompts (question/answer pairs).

    Additional attributes:
        prompts: Dictionary of available prompts
    """

    prompts: dict[str, Prompt]

    def ordered_answers(self, selected_keys: set[str]) -> list[str]:
        """Require one declared option per prompt in catalogue order."""
        answers: dict[str, str] = {}
        for key in selected_keys:
            parts = key.split(".")
            if parts[0] != self.key:
                continue
            if len(parts) != 3 or parts[1] not in self.prompts:
                raise ValueError(f"{self.mod.id}:{key}")
            _, question, answer = parts
            if question in answers or not self.prompts[question].has_option(answer):
                raise ValueError(f"{self.mod.id}:{self.key}.{question}")
            answers[question] = answer
        for question in self.prompts:
            if question not in answers:
                raise ValueError(f"{self.mod.id}:{self.key}.{question}")
        return [answers[question] for question in self.prompts]

    def get_prompt(self, prompt_key: str) -> Prompt | None:
        """Get a prompt by its key."""
        return self.prompts.get(prompt_key)

    def answer_keys(self) -> list[str]:
        """Keys "component.prompt.option" of every answer, in catalogue order."""
        return [
            f"{self.key}.{prompt.key}.{option}"
            for prompt in self.prompts.values()
            for option in prompt.options
        ]

    def get_prompt_text(self, prompt_key: str) -> str:
        """Get translated text for a prompt."""
        return self.mod.get_component_text(f"{self.key}.{prompt_key}")

    def get_prompt_option_text(self, prompt_key: str, option: str) -> str:
        """Get translated text for a prompt option."""
        return self.mod.get_component_text(f"{self.key}.{prompt_key}.{option}")


@dataclass(frozen=True, slots=True)
class ModFile:
    """Represents information about a downloadable mod file."""

    filename: str
    size: int
    sha256: str | None
    download: str | None
    platforms: tuple[str, ...] = ("windows", "linux", "macos")

    def supports_platform(self, platform: str) -> bool:
        """Check if this file supports the given platform."""
        return platform in self.platforms

    def has_download_url(self) -> bool:
        """Check if file has a download URL."""
        return self.download is not None and self.download != ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ModFile:
        platforms = data.get("platforms")
        if platforms is None:
            platforms = ["windows", "linux", "macos"]

        return cls(
            filename=data.get("filename", ""),
            size=int(data.get("size", 0)),
            sha256=data.get("sha256"),
            download=data.get("download"),
            platforms=tuple(platforms),
        )


class Mod:
    """
    Represents a mod with all its data and components.

    Root components and MUC options are built with the mod; a SUB prompt or
    answer is resolved on demand from its parent.
    """

    __slots__ = (
        "id",
        "name",
        "local_name",
        "tp2",
        "weidu",
        "categories",
        "declared_categories",
        "games",
        "languages",
        "version",
        "description",
        "readme",
        "homepage",
        "forums",
        "safe",
        "authors",
        "_components_raw",
        "_translations",
        "_components",
        "files",
        "provided_by",
        "custom",
        "extract_recipe",
        "rules",
        "copy_rules",
    )

    def __init__(self, data: dict[str, Any]) -> None:
        """
        Construct a Mod from JSON cache data.

        Args:
            data: Dictionary containing mod data from cache
        """
        # Core data (required)
        self.id: str = data.get("id", "").lower()
        self.name: str = data.get("name", "")
        # Name in the current language, displayed by the interface; logs keep the mod name
        self.local_name: str = data.get("local_name") or self.name
        # A non-WeiDU mod is installed by a TP2 generated in a folder named after its id
        self.weidu: bool = data.get("weidu", True)
        self.tp2: str = data.get("tp2", "").lower() if self.weidu else self.id
        self.version: str = data.get("version", "")

        # Lists (convert to tuples for immutability where appropriate)
        self.games: tuple[str, ...] = tuple(data.get("games", []))
        self.languages: dict[str, int] = data.get("languages", {})
        self.authors: tuple[str, ...] = tuple(data.get("authors", {}))

        # Translations
        translations = data.get("translations", {})
        self.description: str = translations.get("description", "")
        self._translations: dict[str, str] = translations.get("components", {})

        # Optional links
        links = data.get("links")
        self.homepage: str | None = links.get("homepage")
        self.readme: str | None = links.get("readme")
        self.forums: tuple[str, ...] = tuple(links.get("forums", []))

        # Other
        self.safe: int = data.get("safe", 2)

        self._components_raw: dict[str, Any] = data.get("components", {})

        self.declared_categories: tuple[str, ...] = tuple(data.get("categories", []))
        self.categories: tuple[str, ...] = self._get_listed_categories()

        self.files: list[ModFile] = [ModFile.from_dict(f) for f in data.get("files", [])]

        # The TP2 ships inside another mod's archive instead of an archive of its own.
        provided_by = data.get("provided_by")
        self.provided_by: str | None = provided_by.lower() if provided_by else None

        # Defined by the user, or added by the application from the mod files, not by the catalogue
        self.custom: bool = bool(data.get("custom", False))

        # Arguments of a self-extracting executable that 7-Zip cannot read
        recipe = data.get("extract_recipe") or {}
        self.extract_recipe: tuple[str, ...] | None = tuple(recipe.get("args", ())) or None

        # Rules the definition states, by rule type, in the notation of the rule files
        self.rules: dict[str, list[dict[str, Any]]] = data.get("rules") or {}

        # Files of a non-WeiDU archive each selectable component copies, when declared
        self.copy_rules: dict[str, list[CopyRule]] = declared_copy_rules(self._components_raw)

        # Root components, then the options of each MUC
        self._components: dict[str, Component] = {
            key: self._create_component(key, raw_data)
            for key, raw_data in self._components_raw.items()
        }
        for component in list(self._components.values()):
            if isinstance(component, MucComponent):
                self._attach_muc_options(component)

    def get_file_for_platform(self, platform: str) -> ModFile | None:
        """Get the first compatible file for the given platform."""
        for file in self.files:
            if file.supports_platform(platform):
                return file
        return None

    def has_file(self) -> bool:
        """Check if mod has at least one file."""
        return len(self.files) > 0

    def archive_owner(self, catalogue: ModLookup) -> Mod | None:
        """Mod whose archive delivers this one: its provider, or itself.

        Returns:
            None when the provider is missing from the catalogue
        """
        if not self.provided_by:
            return self

        provider = catalogue.get_mod_by_id(self.provided_by)
        if provider is None:
            logger.error("Provider %s of %s not in catalogue", self.provided_by, self.id)
        return provider

    def get_download_url(self, platform: str | None = None) -> str | None:
        """Get download URL for the mod, optionally filtered by platform."""
        if not self.files:
            return None

        if platform is None:
            platform = current_platform()

        file = self.get_file_for_platform(platform)

        if file and file.has_download_url():
            return file.download

        return None

    def get_component(self, key: str) -> Component | None:
        """
        Get a component by key.

        Supports:
        - Simple keys: "comp1" → Standard/MUC/SUB component
        - MUC option key: "opt_key" → option of the MUC owning it
        - SUB nested: "comp1.2.1" → Prompt 2, Option 1 of SUB component 1

        Args:
            key: Component key

        Returns:
            Component instance with appropriate text concatenation, or None if not found
        """
        if "." in key:
            return self._get_sub_component(key)

        return self._components.get(key)

    def get_selectable_keys(self) -> list[str]:
        """Return the keys of the selectable components: std, sub and sub options, MUC options."""
        keys = []

        for component in self.get_components():
            if isinstance(component, MucComponent):
                keys.extend(component.options)
                continue

            keys.append(component.key)
            if isinstance(component, SubComponent):
                keys.extend(component.answer_keys())

        return keys

    def _get_sub_component(self, key: str) -> Component | None:
        """Resolve a declared parent.prompt or parent.prompt.option reference."""
        parts = key.split(".")
        parent = self.get_component(parts[0])
        if not isinstance(parent, SubComponent) or len(parts) not in (2, 3):
            return None

        prompt = parent.get_prompt(parts[1])
        if prompt is None:
            return None
        combined_text = parent.get_prompt_text(prompt.key)
        if len(parts) == 3:
            if not prompt.has_option(parts[2]):
                return None
            combined_text = parent.get_prompt_option_text(prompt.key, parts[2])

        return Component(
            key=key,
            text=combined_text,
            category=parent.category,
            comp_type=parent.comp_type,
            games=parent.games,
            mod=self,
        )

    def _attach_muc_options(self, parent: MucComponent) -> None:
        """Build the options of a MUC; a key already declared keeps its first owner."""
        for option_key in parent.options:
            if option_key in self._components:
                logger.warning(
                    "Option %s of %s:%s already declared, kept by its first owner",
                    option_key,
                    self.id,
                    parent.key,
                )
                continue
            option = self._muc_option(parent, option_key)
            parent.components[option_key] = self._components[option_key] = option

        parent.options = list(parent.components)

    def _muc_option(self, parent: MucComponent, option_key: str) -> Component:
        """Option of a MUC, labelled "Parent text -> Option text"."""
        return Component(
            key=option_key,
            text=f"{parent.text} -> {self.get_component_text(option_key)}",
            category=parent.category,
            comp_type=parent.comp_type,
            games=parent.games,
            mod=self,
        )

    def _create_component(self, key: str, raw_data: dict[str, Any]) -> Component:
        """
        Create a Component instance of the appropriate type.

        Args:
            key: Component key
            raw_data: Raw component data

        Returns:
            Appropriate Component instance
        """
        comp_type_str = raw_data.get("type", "std")
        comp_type = ComponentType(comp_type_str)

        # Common attributes
        text = self._translations.get(key, "")
        category = raw_data.get("category", "")
        games = raw_data.get("games", [])

        # MUC Component: its options are attached once every root component exists
        if comp_type == ComponentType.MUC:
            return MucComponent(
                key=key,
                text=text,
                category=category,
                comp_type=comp_type,
                games=games,
                mod=self,
                default=raw_data.get("default", ""),
                options=list(raw_data.get("components", [])),
                components={},
            )

        # SUB Component
        if comp_type == ComponentType.SUB:
            prompts = {
                prompt_key: Prompt(
                    key=prompt_key,
                    options=tuple(prompt_data.get("options", [])),
                    default=prompt_data.get("default", ""),
                )
                for prompt_key, prompt_data in raw_data.get("prompts", {}).items()
            }

            return SubComponent(
                key=key,
                text=text,
                category=category,
                comp_type=comp_type,
                games=games,
                mod=self,
                prompts=prompts,
            )

        # Standard Component
        return Component(
            key=key,
            text=text,
            category=category,
            comp_type=comp_type,
            games=games,
            mod=self,
        )

    def _get_listed_categories(self) -> tuple[str, ...]:
        """
        Get the categories listing at least one component of the mod.

        Declared categories only hold the components without a category of
        their own, so a mod whose components all override it is not listed
        under them. A mod without components keeps its declared categories.

        Returns:
            Sorted tuple of unique category names
        """
        components_raw = self._components_raw.values()
        categories = {raw["category"] for raw in components_raw if raw.get("category")}

        if not components_raw or any(not raw.get("category") for raw in components_raw):
            categories.update(self.declared_categories)

        return tuple(sorted(categories))

    def get_component_text(self, key: str) -> str:
        """
        Quickly get component text without instantiating the object.

        Args:
            key: Component key

        Returns:
            Translated text or empty string
        """
        return self._translations.get(key, "")

    def get_components(self) -> list[Component]:
        """
        Return the root components in catalogue order.

        Returns:
            List of the root components
        """
        return [self._components[key] for key in self._components_raw]

    def supports_game(self, game: str) -> bool:
        """Check if mod supports a game."""
        return game in self.games

    def get_language_index(self, lang_codes: str | Iterable[str]) -> int | None:
        if isinstance(lang_codes, str):
            lang_codes = (lang_codes,)

        for lang_code in lang_codes:
            if lang_code in self.languages:
                return self.languages[lang_code]

        return self.languages.get("all")

    def supports_language(self, languages: str | Iterable[str]) -> bool:
        """
        Return True if the mod supports at least one of the given languages.

        Accepts:
            - a single language code (str)
            - multiple language codes (list, set, tuple...)
        """
        if "all" in self.languages:
            return True

        if isinstance(languages, str):
            # Single language
            return languages in self.languages

        # Case: iterable of languages
        langs = list(languages)
        if not langs:  # empty iterable
            return False

        return any(lang in self.languages for lang in langs)

    def __repr__(self) -> str:
        return (
            f"Mod(id={self.id!r}, name={self.name!r}, "
            f"tp2={self.tp2!r}, components={len(self._components_raw)})"
        )

    def __str__(self) -> str:
        return f"{self.name} ({self.tp2})"

    def __hash__(self) -> int:
        """Make mod hashable for use in sets/dicts."""
        return hash(self.id)

    def __eq__(self, other: object) -> bool:
        """Compare mods by ID."""
        if not isinstance(other, Mod):
            return NotImplemented
        return self.id == other.id
