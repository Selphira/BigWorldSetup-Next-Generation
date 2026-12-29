"""Merge mod data from multiple sources with priority rules.

Field contract: an absent, null or empty value (string, list, dict) from a
source never replaces stored data, while zero and False are genuine values.
Source values are copied, so merging never mutates the sources.

Component labels follow the TP2, except those of MUC groups: their
``choice_N`` key depends on the group rank, so the stored label is kept.
Labels the TP2 does not provide (SUB prompts, manual components) are kept
while their component remains in the definition.

The LABEL of a component (``label``, ``labels`` of the choices of a MUC)
always follows the TP2: a LABEL the TP2 no longer declares is removed.

Files come from the archive source, which lists every entry, or else from the
pinned GitHub commit or the GitHub release. Their hashes are trusted: the archive source hashes what is
served at the current link, and the release keeps a stored hash only for the
very same asset.

A mod no source versions is versioned by the fingerprint of its archive
("sha-98e637f"): a version stored by hand is kept, a stored fingerprint
follows the archive.

Generated rules are marked with their origin: the order rules of
the INI origin are replaced by those the parsed INI file declares, the
dependencies and incompatibilities of the TP2 origin by those the parsed TP2
requires. The other rules of the definition are manual and kept.
"""

from __future__ import annotations

import copy
import logging
from typing import Any

from constants import (
    INI_RULE_ORIGIN,
    NON_WEIDU_COMPONENT,
    ORDER_RULES,
    TP2_RULE_ORIGIN,
    UNDECLARED_TP2_LANGUAGES,
)
from core.mod_definition.ComponentChanges import ComponentChanges
from core.mod_definition.Tp2Rules import Tp2Rules

# Language of the component label of a non-WeiDU mod, the mod name: the others fall back on it
NON_WEIDU_LABEL_LANGUAGE = "en_US"


logger = logging.getLogger(__name__)

# Separates a SUB component key from its prompt and option ("0.1.2").
SUB_LABEL_SEPARATOR = "."

# Component fields holding the LABEL the TP2 declares: of the component, of the choices of a MUC.
TP2_LABEL_FIELDS = ("label", "labels")

# Origins of generated rules, in their order within a section, after the manual rules
GENERATED_RULE_ORIGINS = (INI_RULE_ORIGIN, TP2_RULE_ORIGIN)

# Version of a mod no source versions: prefix and SHA-256 digits of its archive ("sha-98e637f")
ARCHIVE_FINGERPRINT_PREFIX = "sha-"
ARCHIVE_FINGERPRINT_LENGTH = 7

# Sources of the links of a mod, by priority
LINK_SOURCES = ("ini", "lcc")

# Mods that may be installed before EET, on a folder that is still BGEE, SoD or BG2EE: those
# EET/tbl/compatibility.tbl accepts on BGEE (its 0/1 only tells whether EET patches them), and
# the BWS fixpack and correctfrbg2ee, which data/games/eet.json places before EET
PRE_EET_MODS = frozenset(
    {
        "bg1aerie",
        "bg1npc",
        "bg1npcmusic",
        "bg1ub",
        "bgeetextpack",
        "bgeetextpackeetnames",
        "bws-fr-fixpack",
        "correctfrbg1ee",
        "correctfrbg2ee",
        "darkhorizonsbgee",
        "dlcmerger",
        "drake",
        "drizztsaga",
        "eefixpack",
        "garrick-tt",
        "k9roughworld",
        "k9sharteelnpc",
        "karatur",
        "margarita",
        "saradas_magic",
        "sirene",
        "soa",
        "sodrus",
        "tenyathermidor",
        "verrsza",
        "white",
    }
)

# Among them, those data/games/eet.json blocks once EET is installed: their TP2 only ever
# runs on a BGEE or SoD folder, never on EET itself
BG1_SIDE_MODS = frozenset({"bg1ub", "correctfrbg1ee", "dlcmerger", "drizztsaga", "soa"})
PRE_EET_GAMES = frozenset({"bgee", "sod", "bg2ee"})
BG1_SIDE_GAMES = frozenset({"bgee", "sod"})


def _rule_origin(rule: Any) -> str | None:
    """Origin of a stored rule; a manual rule has none."""
    return rule.get("origin") if isinstance(rule, dict) else None


def has_value(value: Any) -> bool:
    """Tell whether a source value carries information worth applying."""
    if value is None:
        return False
    if isinstance(value, (str, list, tuple, set, dict)):
        return len(value) > 0
    return True


def stored_tp2_version(version: Any) -> str | None:
    """Return the TP2 part of a stored pinned version ("4.5.1 (master@a1b2c3d)" → "4.5.1")."""
    if not isinstance(version, str) or not version.endswith(")"):
        return None
    tp2_version, separator, _reference = version[:-1].rpartition(" (")
    return tp2_version if separator and tp2_version else None


class DefinitionMerger:
    """Merge mod data from multiple sources according to priority rules."""

    # Priority rules: first source in list has highest priority
    SOURCE_PRIORITY = {
        "name": ["lcc"],
        # The pin identifies the archive; the TP2 version is added after merging.
        # A Weasel Mods page announces the version: a stale TP2 never replaces it.
        "version": ["pin", "weasel", "tp2", "github", "lcc"],
        "tp2": ["tp2", "lcc"],
        "safe": ["lcc"],
        "games": ["lcc"],
        "categories": ["lcc"],
        "authors": ["lcc", "ini"],
        "weidu": ["lcc"],
    }

    def __init__(self, tp2_name):
        """Initialize merger."""
        self.sources: dict[str, dict[str, Any]] = {}
        self.tp2_name = tp2_name
        self.component_changes = ComponentChanges()

    def add_source(self, name: str, data: dict[str, Any]) -> None:
        """Add a data source.

        Args:
            name: Source name (lcc, pin, github, weasel, direct, tp2, ini, archive)
            data: Source data dictionary
        """
        if data:
            self.sources[name] = data
            logger.debug(f"Added source '{name}' with {len(data)} keys")

    def merge(self, existing: dict[str, Any] | None = None) -> dict[str, Any]:
        """Merge all sources according to priority rules.

        Args:
            existing: Existing definition to merge into (or None for new)

        Returns:
            Merged definition dictionary
        """
        result = self._base_definition(existing)

        # Merge simple fields
        for field, priority in self.SOURCE_PRIORITY.items():
            self._merge_simple(result, field, priority)

        self._merge_pinned_version(result, existing)
        self._derive_games(result)

        # Special handling for complex fields; labels depend on merged components
        self._merge_languages(result)
        self._merge_components(result)
        self._complete_non_weidu(result)
        self._drop_redundant_component_games(result)
        self._merge_translations(result)
        self._merge_links(result)
        self._merge_files(result)
        self._merge_fingerprint_version(result)
        self._merge_rules(result)

        return result

    @staticmethod
    def _base_definition(existing: dict[str, Any] | None) -> dict[str, Any]:
        """Return a copy of the existing definition whose container fields are usable.

        Missing or null containers of an incomplete definition are replaced by
        empty ones so the merge never fails; stored scalar values are untouched.
        """
        definition: dict[str, Any] = {
            "name": None,
            "version": None,
            "links": {},
            "files": [],
            "games": [],
            "categories": [],
            "components": {},
            "languages": {},
            "translations": {},
            "tp2": "",
            "safe": None,
            "authors": [],
        }
        if not existing:
            return definition

        result = copy.deepcopy(existing)
        for field, default in definition.items():
            if isinstance(default, (list, dict)) and not isinstance(
                result.get(field), type(default)
            ):
                result[field] = default
        return result

    def _merge_pinned_version(
        self, result: dict[str, Any], existing: dict[str, Any] | None
    ) -> None:
        """Display the author's TP2 version alongside the selected GitHub reference.

        When the TP2 was not parsed during this run, the TP2 version stored
        with a previous pinned reference ("4.5.1 (master@a1b2c3d)") is kept.
        """
        pinned_version = self.sources.get("pin", {}).get("version")
        if "tp2" in self.sources:
            tp2_version = self.sources["tp2"].get("version")
        else:
            tp2_version = stored_tp2_version((existing or {}).get("version"))
        if has_value(pinned_version) and has_value(tp2_version):
            result["version"] = f"{tp2_version} ({pinned_version})"

    def _derive_games(self, result: dict) -> None:
        """Add the games implied by the supported ones and by known EET mods."""
        games = set(result["games"])

        if self.tp2_name in ["bg1ub", "drizztsaga", "soa"]:
            games.add("eet")

        if self.tp2_name in ["eet", "eet_end", "eet_gui"]:
            games = {"eet"}

        if "bgee" in games:
            games.add("sod")

        result["games"] = sorted(games)

    def _merge_simple(self, result: dict, field: str, priority: list[str]) -> None:
        """Merge simple field with priority.

        Args:
            result: Result dictionary to update
            field: Field name
            priority: List of source names in priority order
        """
        for source_name in priority:
            if source_name not in self.sources:
                continue

            value = self.sources[source_name].get(field)
            if has_value(value):
                result[field] = copy.deepcopy(value)
                logger.debug(f"Set '{field}' from source '{source_name}'")
                return

    def _merge_languages(self, result: dict) -> None:
        """Take the languages the TP2 declares, keeping the manual "all".

        A TP2 declaring none is offered in the languages LCC lists, all with
        index 0, the one WeiDU uses without LANGUAGE; failing those, in any
        language ("all").
        """
        tp2_languages = self.sources.get("tp2", {}).get("languages")
        if not has_value(tp2_languages):
            return

        lcc_languages = self.sources.get("lcc", {}).get("languages")
        if tp2_languages == UNDECLARED_TP2_LANGUAGES and has_value(lcc_languages):
            undeclared_index = UNDECLARED_TP2_LANGUAGES["all"]
            result["languages"] = dict.fromkeys(lcc_languages, undeclared_index)
            logger.debug("Set languages from lcc: the TP2 declares none")
            return

        all_language = result["languages"].get("all")
        result["languages"] = copy.deepcopy(tp2_languages)
        logger.debug("Set languages from tp2")
        if all_language is not None:
            result["languages"]["all"] = all_language

    def _merge_translations(self, result: dict) -> None:
        """Merge translations from multiple sources.

        Translations structure:
        {
            "en_US": {
                "name": "Local mod name",
                "description": "...",
                "components": {
                    "0": "Component name",
                    ...
                }
            }
        }
        """
        translations = result["translations"]

        # Description: LCC is the reference, its changes replace the stored text
        if "lcc" in self.sources:
            lcc_descriptions = self.sources["lcc"].get("descriptions") or {}
            for lang_code, desc in lcc_descriptions.items():
                if not has_value(desc):
                    continue
                self._translation_entry(translations, lang_code)["description"] = desc
                logger.debug(f"Set description for {lang_code} from LCC")

            self._merge_local_names(translations, result.get("name"))

        # Component translations: TP2 only
        if "tp2" in self.sources:
            tp2_translations = self.sources["tp2"].get("component_translations") or {}
            for lang_code, tp2_labels in tp2_translations.items():
                entry = self._translation_entry(translations, lang_code)
                stored_labels = entry.get("components")
                entry["components"] = self._merge_component_labels(
                    stored_labels if isinstance(stored_labels, dict) else {},
                    tp2_labels,
                    result["components"],
                )
                logger.debug(f"Set {len(tp2_labels)} component translations for {lang_code}")

    def _merge_local_names(self, translations: dict, mod_name: str | None) -> None:
        """Make the local names follow LCC, the reference for them.

        A local name LCC no longer provides is removed; one equal to the mod
        name is not written, the mod name being used when none is stored.
        """
        local_names = {
            lang_code: local_name
            for lang_code, local_name in (self.sources["lcc"].get("local_names") or {}).items()
            if has_value(local_name) and local_name != mod_name
        }

        for lang_code, entry in list(translations.items()):
            if lang_code in local_names or not isinstance(entry, dict):
                continue
            if entry.pop("name", None) is not None and not entry:
                del translations[lang_code]

        for lang_code, local_name in local_names.items():
            self._translation_entry(translations, lang_code)["name"] = local_name
            logger.debug(f"Set local name for {lang_code} from LCC")

    @staticmethod
    def _translation_entry(translations: dict, lang_code: str) -> dict:
        """Return the translation entry of a language, replacing an unusable one."""
        if not isinstance(translations.get(lang_code), dict):
            translations[lang_code] = {}
        return translations[lang_code]

    @classmethod
    def _merge_component_labels(
        cls,
        stored_labels: dict[str, str],
        tp2_labels: dict[str, str],
        components: dict[str, Any],
    ) -> dict[str, str]:
        """Merge the component labels of one language, in TP2 order.

        Stored labels the TP2 does not provide stay right after their owning
        component; labels of components removed from the definition are dropped.
        """
        owners = {*components, *cls._installable_keys(components)}
        kept_labels = {
            key: label
            for key, label in stored_labels.items()
            if key not in tp2_labels and has_value(label) and cls._label_owner(key) in owners
        }

        labels: dict[str, str] = {}
        for key, tp2_label in tp2_labels.items():
            stored_label = stored_labels.get(key)
            keep_stored = cls._is_muc_group(components.get(key)) or not has_value(tp2_label)
            labels[key] = stored_label if keep_stored and has_value(stored_label) else tp2_label
            labels.update(
                {
                    extra: label
                    for extra, label in kept_labels.items()
                    if cls._label_owner(extra) == key
                }
            )

        labels.update(kept_labels)
        return labels

    @staticmethod
    def _label_owner(label_key: str) -> str:
        """Return the component key a label belongs to (a SUB prompt belongs to its SUB)."""
        return label_key.split(SUB_LABEL_SEPARATOR, 1)[0]

    @staticmethod
    def _is_muc_group(component: Any) -> bool:
        return isinstance(component, dict) and component.get("type") == "muc"

    @classmethod
    def _installable_keys(cls, components: dict[str, Any]) -> list[str]:
        """Return the installable component keys: MUC groups stand for their choices."""
        keys: dict[str, None] = {}
        for key, component in components.items():
            if cls._is_muc_group(component):
                keys.update(
                    dict.fromkeys(str(choice) for choice in component.get("components") or [])
                )
            else:
                keys[key] = None
        return list(keys)

    def _merge_components(self, result: dict) -> None:
        """Merge component definitions (TP2 only).

        Components are ONLY extracted from TP2, never from LCC.
        """
        self.component_changes = ComponentChanges()
        if "tp2" not in self.sources or "components" not in self.sources["tp2"]:
            return

        existing_components = result["components"]

        # TP2 components in TP2 order, then the SUB components added manually
        merged_components = {
            component_key: self._merged_component(
                component_key,
                existing_components.get(component_key),
                copy.deepcopy(tp2_component),
                result["games"],
            )
            for component_key, tp2_component in self.sources["tp2"]["components"].items()
        }
        kept_subs = [
            component_key
            for component_key, component_data in existing_components.items()
            if isinstance(component_data, dict)
            and component_data.get("type") == "sub"
            and component_key not in merged_components
        ]
        for component_key in kept_subs:
            merged_components[component_key] = existing_components[component_key].copy()
            logger.debug(f"Preserved SUB component {component_key} (not in TP2)")

        result["components"] = merged_components
        self.component_changes = self._component_changes(
            existing_components, merged_components, kept_subs
        )
        if self.component_changes:
            logger.info(f"{self.tp2_name}: {self.component_changes.describe()}")

    @classmethod
    def _complete_non_weidu(cls, result: dict) -> None:
        """Give a non-WeiDU mod the single component and language of its generated TP2.

        The single component is labelled with the mod name, followed when LCC
        renames the mod; components declared by hand keep their own labels.
        """
        if result.get("weidu") is not False:
            return

        if not result["components"]:
            result["components"] = {NON_WEIDU_COMPONENT: {"type": "std"}}
        if not result["languages"]:
            # The generated TP2 declares no LANGUAGE: WeiDU uses index 0
            result["languages"] = dict(UNDECLARED_TP2_LANGUAGES)
        if has_value(result["name"]) and list(result["components"]) == [NON_WEIDU_COMPONENT]:
            entry = cls._translation_entry(result["translations"], NON_WEIDU_LABEL_LANGUAGE)
            labels = entry.get("components")
            if not isinstance(labels, dict):
                labels = entry["components"] = {}
            labels[NON_WEIDU_COMPONENT] = result["name"]

    def _merged_component(
        self, component_key: str, existing: Any, tp2_component: dict, mod_games: list[str]
    ) -> dict:
        """Existing component with its manual metadata and TP2 labels, or the new TP2 one."""
        if not isinstance(existing, dict):
            if tp2_component.get("games"):
                tp2_component["games"] = self._with_implied_games(
                    tp2_component["games"], mod_games
                )
            else:
                tp2_component.pop("games", None)
            logger.debug(f"Added new component {component_key} from TP2")
            return tp2_component

        merged_component = existing.copy()

        # A MUC takes its choices from TP2 when it provides some (it should not)
        if merged_component.get("type") == "muc" and "components" in tp2_component:
            merged_component["components"] = tp2_component["components"]

        for label_field in TP2_LABEL_FIELDS:
            merged_component.pop(label_field, None)
            if label_field in tp2_component:
                merged_component[label_field] = tp2_component[label_field]

        if tp2_component.get("games"):
            merged_component["games"] = self._with_implied_games(
                tp2_component["games"], mod_games
            )

        logger.debug(f"Preserved component {component_key} with manual metadata")
        return merged_component

    @classmethod
    def _component_changes(
        cls,
        existing_components: dict[str, Any],
        merged_components: dict[str, Any],
        kept_subs: list[str],
    ) -> ComponentChanges:
        """Compare installable components before and after the TP2 merge."""
        existing_keys = cls._installable_keys(existing_components)
        merged_keys = cls._installable_keys(merged_components)
        return ComponentChanges(
            added=tuple(key for key in merged_keys if key not in existing_keys),
            removed=tuple(key for key in existing_keys if key not in merged_keys),
            kept_subs=tuple(kept_subs),
        )

    def _with_implied_games(self, games: list[str], mod_games: list[str]) -> list[str]:
        """Return the component games completed by those they imply (sod, eet before EET).

        A TP2 refusing BGEE seems to accept EET, but a mod of the BG1 side meets BGEE or
        SoD there: its components only support EET through one of these games.
        """
        implied = set(games)
        tp2_name = self.tp2_name.lower()
        is_bg1_side = tp2_name in BG1_SIDE_MODS
        folder_games = BG1_SIDE_GAMES if is_bg1_side else PRE_EET_GAMES

        if tp2_name in PRE_EET_MODS and folder_games & implied and "eet" in mod_games:
            implied.add("eet")
        elif is_bg1_side:
            implied.discard("eet")
        if "bgee" in implied:
            implied.add("sod")
        return sorted(implied)

    def _drop_redundant_component_games(self, result: dict) -> None:
        """Remove the component games that add nothing to those of the mod.

        A component without games supports every game of its mod, so an empty
        list or one matching the mod games once completed is not written.
        """
        mod_games = set(result["games"])
        for component in result["components"].values():
            if not isinstance(component, dict) or "games" not in component:
                continue

            games = component["games"]
            if not games or set(self._with_implied_games(games, result["games"])) == mod_games:
                component.pop("games")

    def _merge_links(self, result: dict) -> None:
        """Fill the links of a definition that has none yet, or else only its missing homepage.

        Links kept by hand are never replaced: a definition that already has
        links only gains the homepage of a source, moved out of its forums.
        """
        links = result["links"]
        if len(links) > 0:
            self._complete_homepage(links)
            return

        # Merge links from sources
        for source_name in LINK_SOURCES:
            source_links = self._source_links(source_name)
            for key, value in source_links.items():
                if has_value(value) and not has_value(links.get(key)):
                    links[key] = copy.deepcopy(value)

    def _complete_homepage(self, links: dict) -> None:
        """Give a definition without homepage the first one of the sources, out of its forums."""
        if has_value(links.get("homepage")):
            return

        homepage = next(
            (
                homepage
                for source_name in LINK_SOURCES
                if has_value(homepage := self._source_links(source_name).get("homepage"))
            ),
            None,
        )
        if homepage is None:
            return

        links["homepage"] = homepage
        forums = [
            url for url in links.get("forums") or [] if url.rstrip("/") != homepage.rstrip("/")
        ]
        if forums:
            links["forums"] = forums
        else:
            links.pop("forums", None)
        logger.info(f"Homepage of {self.tp2_name} completed: {homepage}")

    def _source_links(self, source_name: str) -> dict:
        """Return the links a source gives, if any."""
        source_links = (self.sources.get(source_name) or {}).get("links")
        return source_links if isinstance(source_links, dict) else {}

    def _merge_files(self, result: dict) -> None:
        """Replace the stored files by those of the archive source, or else of the publication."""
        # A provided mod comes with the archive of its provider and lists none of its own
        if result.get("provided_by"):
            result.pop("files", None)
            return

        source_files = next(
            (
                files
                for source_name in ("archive", "pin", "github", "weasel", "direct")
                if has_value(files := (self.sources.get(source_name) or {}).get("files"))
            ),
            None,
        )
        if source_files is None:
            return

        result["files"] = copy.deepcopy(source_files)

    @staticmethod
    def _merge_fingerprint_version(result: dict) -> None:
        """Version a mod by the fingerprint of its archive when no source versions it.

        A version found by a source or written by hand is kept. A stored
        fingerprint is recomputed, so a republished archive shows as a new version.
        """
        version = result.get("version")
        if has_value(version) and not str(version).startswith(ARCHIVE_FINGERPRINT_PREFIX):
            return

        archive_hash = next(
            (
                file["sha256"]
                for file in result.get("files") or []
                if isinstance(file, dict) and has_value(file.get("sha256"))
            ),
            None,
        )
        if archive_hash is None:
            return

        result["version"] = (
            f"{ARCHIVE_FINGERPRINT_PREFIX}{archive_hash[:ARCHIVE_FINGERPRINT_LENGTH].lower()}"
        )

    def _merge_rules(self, result: dict) -> None:
        """Replace the rules each parsed source generated by those it generates now.

        A section it changes is laid out in a fixed order, whatever sources
        were parsed: the manual rules in their order, then the rules of each
        generating origin (GENERATED_RULE_ORIGINS). An origin not parsed keeps
        its stored rules; an empty section is not written.
        """
        generated_sections = self._generated_rules()
        if not generated_sections:
            return

        rules = result.get("rules") if isinstance(result.get("rules"), dict) else {}
        for rule_type, generated_by_origin in generated_sections.items():
            stored = rules.get(rule_type) if isinstance(rules.get(rule_type), list) else []
            section = [
                rule for rule in stored if _rule_origin(rule) not in GENERATED_RULE_ORIGINS
            ]
            for origin in GENERATED_RULE_ORIGINS:
                if origin in generated_by_origin:
                    section.extend(copy.deepcopy(generated_by_origin[origin]))
                else:
                    section.extend(rule for rule in stored if _rule_origin(rule) == origin)

            if section:
                rules[rule_type] = section
            else:
                rules.pop(rule_type, None)

        if rules:
            result["rules"] = rules
        else:
            result.pop("rules", None)

    def _generated_rules(self) -> dict[str, dict[str, list[dict[str, Any]]]]:
        """Return the rules of the parsed sources by section, then by origin.

        A section can hold the rules of several origins: the order section
        gets those of the INI file and those of the TP2.
        """
        generated: dict[str, dict[str, list[dict[str, Any]]]] = {}

        ini_rules = (self.sources.get("ini") or {}).get("order_rules")
        if ini_rules is not None:
            generated.setdefault(ORDER_RULES, {})[INI_RULE_ORIGIN] = ini_rules

        tp2_rules = (self.sources.get("tp2") or {}).get("requirement_rules")
        if isinstance(tp2_rules, Tp2Rules):
            for rule_type, section in tp2_rules.sections().items():
                generated.setdefault(rule_type, {})[TP2_RULE_ORIGIN] = section

        return generated

    def has_changes(self, existing: dict, merged: dict) -> bool:
        """Check if merged data differs from existing.

        Args:
            existing: Existing definition
            merged: Merged definition

        Returns:
            True if there are differences
        """
        # Simple comparison - could be made more sophisticated
        return existing != merged
