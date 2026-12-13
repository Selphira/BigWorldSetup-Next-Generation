"""Scan of the game folders for extracted mods, which become custom mods of the catalogue.

A TP2 found at the root of a game folder, or in one of its subfolders named
after it, is a mod. A mod missing from the catalogue gets a custom definition
built from its TP2 and INI files only: no network source is consulted. Unlike
mod_sync, which relies on LCC, the scan takes the name and description of the
mod from its INI file. A mod the catalogue already has as a custom mod gets
its definition updated; an official mod is left untouched.

Definitions are built in two passes, as mod_sync does: the requirements of a
TP2 are resolved once every found mod has its components, whatever the scan
order. Nothing is written before the scan ends, so a cancelled scan leaves
the catalogue as it was.

The mods of an archive the user provides are scanned the same way, from its
extraction: their definitions then name the archive, the first mod owning it
and the others provided by it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from enum import Enum
import logging
from pathlib import Path
from typing import Any

from constants import (
    DWN_TP2_PREFIX,
    TP2_EXTENSION,
    UNDECLARED_TP2_LANGUAGES,
    WEIDU_SETUP_PREFIX,
)
from core.atomic_io import read_json_object, write_text_atomic
from core.CompactJSONEncoder import CompactJSONEncoder
from core.ComponentRequirement import normalize_tp2_name
from core.enums.CategoryEnum import CategoryEnum
from core.mod_definition.CatalogueComponents import CatalogueComponents
from core.mod_definition.DefinitionMerger import DefinitionMerger
from core.mod_definition.IniSource import IniSource
from core.mod_definition.OrderForbids import OrderForbids
from core.mod_definition.Tp2Source import DeferredTp2Rules, TP2Source, labels_language
from core.ModManager import ModManager, select_mod_files

# Scan of the game folders for extracted mods: definition values of a mod
# found there that its TP2 and INI files do not provide
CUSTOM_MOD_CATEGORY = "custom"
CUSTOM_MOD_SAFE = 1
CUSTOM_MOD_DEFAULT_VERSION = "unknown"

CUSTOM_MOD_DEFAULT_TRANSLATION_LANGUAGE = "en_US"


logger = logging.getLogger(__name__)

# Separator of the categories an INI file declares in its Type field
INI_CATEGORY_SEPARATOR = ","

# Called with the number of mods analysed, their total and the mod being analysed
ScanProgress = Callable[[int, int, str], None]


class ScanCancelled(Exception):
    """The scan was cancelled before writing any definition."""


class ScanFailureReason(Enum):
    """Why a found mod could not be added or updated."""

    UNPARSABLE_TP2 = "unparsable_tp2"
    UNREADABLE_DEFINITION = "unreadable_definition"
    BUILD_FAILED = "build_failed"
    SAVE_FAILED = "save_failed"


@dataclass(frozen=True, slots=True)
class FoundTp2:
    """A TP2 file found in a game folder.

    Attributes:
        tp2_name: Name the mod_sync sources look the TP2 up by, in its own case
        game_dir: Game folder the sources search from
        games: Games the mod is added for besides the scanned game
    """

    tp2_name: str
    game_dir: Path
    games: tuple[str, ...] = ()

    @property
    def mod_key(self) -> str:
        """Normalized tp2 name, under which the catalogue knows the mod."""
        return normalize_tp2_name(self.tp2_name)


@dataclass(frozen=True, slots=True)
class ArchiveFile:
    """Archive delivering the scanned mods, as their definition names it."""

    filename: str
    size: int
    sha256: str

    def to_definition(self) -> dict[str, Any]:
        return {"filename": self.filename, "size": self.size, "sha256": self.sha256}


@dataclass(frozen=True, slots=True)
class CataloguedDefinition:
    """Definition file the catalogue reads a mod from."""

    path: Path
    custom: bool


@dataclass(frozen=True, slots=True)
class ScannedMod:
    """A custom mod added or updated by the scan.

    Attributes:
        mod_id: Identifier of the mod, the name of its definition file
    """

    mod_id: str
    name: str
    component_count: int


@dataclass(frozen=True, slots=True)
class ScanFailure:
    """A found mod the scan could not add or update.

    Attributes:
        details: Technical cause, for the diagnostic
    """

    tp2_name: str
    reason: ScanFailureReason
    details: str = ""


@dataclass(slots=True)
class ScanReport:
    """Result of a scan.

    Attributes:
        known_count: Found mods the catalogue already has, left unchanged
    """

    added: list[ScannedMod] = field(default_factory=list)
    updated: list[ScannedMod] = field(default_factory=list)
    failures: list[ScanFailure] = field(default_factory=list)
    known_count: int = 0

    @property
    def changed_mod_ids(self) -> list[str]:
        """Identifiers of the mods whose definition was written."""
        return [mod.mod_id for mod in (*self.added, *self.updated)]


@dataclass(slots=True)
class _ScannedDefinition:
    """Definition of a found mod between the two passes of the scan.

    Attributes:
        stored: Definition read from the file, None for a new mod
        rules: Requirements resolved by the second pass
    """

    found: FoundTp2
    path: Path
    stored: dict[str, Any] | None
    definition: dict[str, Any]
    rules: DeferredTp2Rules | None


class CustomModScanner:
    """Turn the mods extracted in the game folders into custom definitions."""

    def __init__(
        self,
        game_dirs: list[Path],
        game_code: str,
        catalogued: dict[str, CataloguedDefinition],
        definitions_dirs: list[Path],
        custom_mods_dir: Path,
        order_forbids: OrderForbids | None = None,
    ) -> None:
        """Initialize the scanner.

        Args:
            game_dirs: Game folders to scan
            game_code: Game the found mods are added for
            catalogued: Definition of each catalogued mod, by normalized tp2 name
            definitions_dirs: Directories the catalogue reads, the custom one last
            custom_mods_dir: Directory new definitions are written to
            order_forbids: FORBID_COMPONENT declarations meaning an order; without
                them, each one is an incompatibility
        """
        self._game_dirs = game_dirs
        self._game_code = game_code
        self._catalogued = catalogued
        self._definitions_dirs = definitions_dirs
        self._custom_mods_dir = custom_mods_dir
        self._order_forbids = order_forbids if order_forbids is not None else OrderForbids()

        self._catalogue = CatalogueComponents()
        self._tp2_sources: dict[Path, TP2Source] = {}
        self._ini_sources: dict[Path, IniSource] = {}

    @classmethod
    def for_catalogue(
        cls, mod_manager: ModManager, game_dirs: list[Path], game_code: str
    ) -> CustomModScanner:
        """Create a scanner comparing the found mods with the loaded catalogue."""
        files_by_id = {
            path.stem.lower(): CataloguedDefinition(path, custom)
            for path, custom in select_mod_files(
                mod_manager.mods_dir, mod_manager.custom_mods_dir
            )
        }
        catalogued = {
            normalize_tp2_name(mod.tp2 or mod.id): files_by_id[mod.id]
            for mod in mod_manager.get_all_mods().values()
            if mod.id in files_by_id
        }
        return cls(
            game_dirs,
            game_code,
            catalogued,
            [mod_manager.mods_dir, mod_manager.custom_mods_dir],
            mod_manager.custom_mods_dir,
        )

    # ========================================
    # Scan
    # ========================================

    def scan(
        self,
        progress: ScanProgress | None = None,
        is_cancelled: Callable[[], bool] = lambda: False,
    ) -> ScanReport:
        """Add the found mods missing from the catalogue and update the custom ones.

        Args:
            progress: Called before analysing each mod
            is_cancelled: Polled between two mods

        Returns:
            Added and updated mods, failures and number of mods left unchanged

        Raises:
            ScanCancelled: is_cancelled answered True before any definition was written
        """
        report = ScanReport()
        self._scan_mods(
            self._mods_to_scan(self.find_tp2_files(), report), report, progress, is_cancelled
        )
        return report

    def scan_archive(
        self,
        found_mods: list[FoundTp2],
        archive: ArchiveFile,
        progress: ScanProgress | None = None,
        is_cancelled: Callable[[], bool] = lambda: False,
    ) -> ScanReport:
        """Add or update the mods of an extracted archive, delivered by that archive.

        Args:
            found_mods: Mods of the extraction, the first one owning the archive
            archive: Archive the definitions name
            progress: Called before analysing each mod
            is_cancelled: Polled between two mods

        Returns:
            Added and updated mods, failures and number of mods left unchanged

        Raises:
            ScanCancelled: is_cancelled answered True before any definition was written
        """
        report = ScanReport()
        to_scan = self._mods_to_scan(found_mods, report)
        if to_scan:
            self._scan_mods(to_scan, report, progress, is_cancelled, archive)
        return report

    def _scan_mods(
        self,
        found_mods: list[FoundTp2],
        report: ScanReport,
        progress: ScanProgress | None,
        is_cancelled: Callable[[], bool],
        archive: ArchiveFile | None = None,
    ) -> None:
        """Build the definitions of the found mods in two passes, then write them."""
        self._catalogue.load(*self._definitions_dirs)

        # First pass: components, so that the requirements resolve against every found mod
        scanned: list[_ScannedDefinition] = []
        for index, found in enumerate(found_mods):
            if is_cancelled():
                raise ScanCancelled()
            if progress:
                progress(index, len(found_mods), found.tp2_name)

            if scanned_definition := self._build_definition(found, report):
                scanned.append(scanned_definition)
                self._catalogue.update(
                    scanned_definition.path.stem, scanned_definition.definition
                )

        if is_cancelled():
            raise ScanCancelled()

        # Second pass: rules, then the definitions are written
        for scanned_definition in scanned:
            if archive is not None:
                self._deliver_by_archive(scanned_definition, archive, scanned[0].path.stem)
            self._finalize_definition(scanned_definition, report)

        if progress:
            progress(len(found_mods), len(found_mods), "")

        logger.info(
            f"Mod scan: {len(report.added)} added, {len(report.updated)} updated, "
            f"{len(report.failures)} failed, {report.known_count} already catalogued"
        )

    def find_tp2_files(self) -> list[FoundTp2]:
        """Find the TP2 files of the game folders, one per mod.

        A mod found in several game folders is taken from the first one.
        """
        found_by_key: dict[str, FoundTp2] = {}
        for game_dir in self._game_dirs:
            if not game_dir.is_dir():
                logger.warning(f"Game folder not found, not scanned: {game_dir}")
                continue

            for found in self._tp2_files_of(game_dir):
                found_by_key.setdefault(found.mod_key, found)

        logger.info(
            f"Found {len(found_by_key)} TP2 files in {len(self._game_dirs)} game folders"
        )
        return list(found_by_key.values())

    @staticmethod
    def _tp2_files_of(game_dir: Path) -> Iterator[FoundTp2]:
        """Yield the TP2 files of a game folder, at its root and in the subfolders named after them.

        These are the places WeiDU looks a mod up: "setup-mod.tp2" or
        "mod.tp2" at the root, "mod/mod.tp2" and "mod/setup-mod.tp2".
        The installer BWS generates for downloaded components is no mod.
        """
        for entry in sorted(game_dir.iterdir()):
            if entry.is_file() and entry.suffix.lower() == TP2_EXTENSION:
                tp2_name = entry.stem
                if tp2_name.lower().startswith(WEIDU_SETUP_PREFIX):
                    tp2_name = tp2_name[len(WEIDU_SETUP_PREFIX) :]
                if not tp2_name.lower().startswith(DWN_TP2_PREFIX):
                    yield FoundTp2(tp2_name, game_dir)

            elif entry.is_dir() and any(
                candidate.is_file() and normalize_tp2_name(candidate.name) == entry.name.lower()
                for candidate in entry.glob(f"*{TP2_EXTENSION}")
            ):
                yield FoundTp2(entry.name, game_dir)

    def _mods_to_scan(self, found_mods: list[FoundTp2], report: ScanReport) -> list[FoundTp2]:
        """Keep the mods missing from the catalogue and the custom ones; count the others."""
        to_scan = []
        for found in found_mods:
            if self.is_official(found):
                report.known_count += 1
            else:
                to_scan.append(found)
        return to_scan

    def is_official(self, found: FoundTp2) -> bool:
        """Whether the catalogue has the mod from an official definition, which no scan replaces."""
        catalogued = self._catalogued.get(found.mod_key)
        return catalogued is not None and not catalogued.custom

    # ========================================
    # Definition building
    # ========================================

    def _build_definition(
        self, found: FoundTp2, report: ScanReport
    ) -> _ScannedDefinition | None:
        """Merge the TP2 and INI data of a found mod into its definition, rules aside."""
        path = self._definition_path(found)
        try:
            stored = self._read_definition(path)
        except (OSError, ValueError) as e:
            # An unreadable definition is never replaced: it may hold manual work
            logger.error(f"Unreadable custom definition {path}: {e}")
            report.failures.append(
                ScanFailure(found.tp2_name, ScanFailureReason.UNREADABLE_DEFINITION, str(e))
            )
            return None

        stored_languages = (stored or {}).get("languages")
        tp2_data = self._tp2_source(found.game_dir).extract(
            found.tp2_name,
            labels_language=labels_language(
                stored_languages if isinstance(stored_languages, dict) else None
            ),
        )
        if not tp2_data or not tp2_data.get("components"):
            report.failures.append(
                ScanFailure(found.tp2_name, ScanFailureReason.UNPARSABLE_TP2)
            )
            return None

        rules = tp2_data.pop("deferred_rules", None)
        ini_data = self._ini_sources.setdefault(
            found.game_dir, IniSource(found.game_dir)
        ).extract(found.tp2_name)

        merger = DefinitionMerger(found.mod_key)
        merger.add_source("tp2", tp2_data)
        if ini_data:
            merger.add_source("ini", ini_data)

        try:
            base = self._base_definition(found, stored, tp2_data, ini_data)
            definition = self._with_ini_texts(self._completed(merger.merge(base)), ini_data)
        except Exception as e:
            logger.error(
                f"Error building the definition of {found.tp2_name}: {e}", exc_info=True
            )
            report.failures.append(
                ScanFailure(found.tp2_name, ScanFailureReason.BUILD_FAILED, str(e))
            )
            return None

        return _ScannedDefinition(
            found,
            path,
            stored,
            definition,
            rules if isinstance(rules, DeferredTp2Rules) else None,
        )

    def _base_definition(
        self,
        found: FoundTp2,
        stored: dict[str, Any] | None,
        tp2_data: dict[str, Any],
        ini_data: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Return the definition the parsed data merge into, its games and categories completed.

        The merger takes games and categories from LCC only: without it, the
        scan gives the current game, those the TP2 restricts components to,
        the custom category and those the INI file declares.
        """
        base = dict(stored) if stored else self._new_definition(found)

        base["games"] = sorted(
            {
                *(base.get("games") or []),
                self._game_code,
                *found.games,
                *self._component_games(tp2_data),
            }
        )
        base["categories"] = list(
            dict.fromkeys(
                [
                    *(base.get("categories") or []),
                    CUSTOM_MOD_CATEGORY,
                    *self._ini_categories(ini_data),
                ]
            )
        )
        return base

    @staticmethod
    def _deliver_by_archive(
        scanned: _ScannedDefinition, archive: ArchiveFile, owner_id: str
    ) -> None:
        """Name the archive in the definition of its owner; the other mods come with it."""
        definition = scanned.definition
        if scanned.path.stem == owner_id:
            definition.pop("provided_by", None)
            definition["files"] = [archive.to_definition()]
        else:
            definition.pop("files", None)
            definition["provided_by"] = owner_id

    @staticmethod
    def _new_definition(found: FoundTp2) -> dict[str, Any]:
        """Return the values of a new custom definition the TP2 and INI files do not provide."""
        return {
            "name": found.tp2_name,
            "version": CUSTOM_MOD_DEFAULT_VERSION,
            "tp2": found.mod_key,
            "games": [],
            "categories": [],
            "languages": {},
            "components": {},
            "translations": {},
            "authors": [],
            "links": {},
            "safe": CUSTOM_MOD_SAFE,
            "custom": True,
        }

    @staticmethod
    def _completed(definition: dict[str, Any]) -> dict[str, Any]:
        """Fill the languages and translations a TP2 declaring none leaves empty."""
        if not definition["languages"]:
            definition["languages"] = dict(UNDECLARED_TP2_LANGUAGES)
        if not definition["translations"]:
            definition["translations"] = {
                CUSTOM_MOD_DEFAULT_TRANSLATION_LANGUAGE: {"description": "", "components": {}}
            }
        return definition

    @staticmethod
    def _with_ini_texts(
        definition: dict[str, Any], ini_data: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Take the name and description the INI file declares, in every language.

        mod_sync leaves the description to LCC; a custom mod has no other
        source than its INI file, which therefore prevails over stored texts.
        """
        if not ini_data:
            return definition

        if name := ini_data.get("name"):
            definition["name"] = name
        if description := ini_data.get("ini_description"):
            for translation in definition["translations"].values():
                if isinstance(translation, dict):
                    translation["description"] = description
        return definition

    @staticmethod
    def _component_games(tp2_data: dict[str, Any]) -> set[str]:
        """Return the games the TP2 restricts some of its components to."""
        return {
            game
            for component in tp2_data.get("components", {}).values()
            for game in component.get("games") or []
        }

    @staticmethod
    def _ini_categories(ini_data: dict[str, Any] | None) -> list[str]:
        """Return the known categories the Type field of the INI file declares."""
        mod_type = (ini_data or {}).get("mod_type") or ""
        values = (
            mod_type
            if isinstance(mod_type, list)
            else str(mod_type).split(INI_CATEGORY_SEPARATOR)
        )
        known = {category.value for category in CategoryEnum if category != CategoryEnum.ALL}
        declared = (str(value).strip().lower() for value in values)
        return [category for category in declared if category in known]

    def _finalize_definition(self, scanned: _ScannedDefinition, report: ScanReport) -> None:
        """Merge the resolved rules into a definition, then write it when it changed."""
        found = scanned.found
        try:
            definition = scanned.definition
            if scanned.rules is not None:
                merger = DefinitionMerger(found.mod_key)
                merger.add_source("tp2", {"requirement_rules": scanned.rules.build()})
                definition = merger.merge(definition)
        except Exception as e:
            logger.error(
                f"Error generating the TP2 rules of {found.tp2_name}: {e}", exc_info=True
            )
            report.failures.append(
                ScanFailure(found.tp2_name, ScanFailureReason.BUILD_FAILED, str(e))
            )
            return

        if scanned.stored == definition:
            report.known_count += 1
            return

        try:
            self._write_definition(scanned.path, definition)
        except OSError as e:
            logger.error(f"Error saving the custom definition {scanned.path}: {e}")
            report.failures.append(
                ScanFailure(found.tp2_name, ScanFailureReason.SAVE_FAILED, str(e))
            )
            return

        scanned_mod = ScannedMod(
            scanned.path.stem, definition["name"], len(definition["components"])
        )
        if scanned.stored is None:
            logger.info(f"Custom mod added from {found.game_dir}: {scanned_mod.mod_id}")
            report.added.append(scanned_mod)
        else:
            logger.info(f"Custom mod updated from {found.game_dir}: {scanned_mod.mod_id}")
            report.updated.append(scanned_mod)

    # ========================================
    # Sources and files
    # ========================================

    def _tp2_source(self, game_dir: Path) -> TP2Source:
        """Return the TP2 source of a game folder, its rules resolved by the second pass."""
        if game_dir not in self._tp2_sources:
            self._tp2_sources[game_dir] = TP2Source(
                game_dir,
                self._catalogue,
                self._order_forbids,
                defer_rules=True,
            )
        return self._tp2_sources[game_dir]

    def _definition_path(self, found: FoundTp2) -> Path:
        """Return the definition file of a catalogued custom mod, or the one to create."""
        catalogued = self._catalogued.get(found.mod_key)
        if catalogued is not None:
            return catalogued.path
        return self._custom_mods_dir / f"{found.mod_key}.json"

    @staticmethod
    def _read_definition(path: Path) -> dict[str, Any] | None:
        """Read a stored definition; None when the mod has none yet.

        Raises:
            OSError: The file cannot be read
            ValueError: The file is no JSON object
        """
        try:
            return read_json_object(path)
        except FileNotFoundError:
            return None

    @staticmethod
    def _write_definition(path: Path, definition: dict[str, Any]) -> None:
        """Write a definition in the format of the catalogue."""
        content = CompactJSONEncoder(indent=2, ensure_ascii=False).encode(definition)
        write_text_atomic(path, content + "\n")
