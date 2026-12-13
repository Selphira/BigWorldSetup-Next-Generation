"""Archive the user provides to add mods missing from the catalogue.

The archive is extracted into a temporary folder to find the TP2 of these
mods. Those it holds become custom mods delivered by the archive, which is
copied into the download folder: the installation then prepares them like
any mod whose archive is already downloaded.

For the mods of a WeiDU.log, the mod asked for need not be in the archive:
any other missing mod of the logs it holds is taken. Without a mod asked
for, every mod of the archive the catalogue has no official definition of
is taken.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
import logging
import os
from pathlib import Path
import shutil
import tempfile

from constants import CACHE_DIR, TP2_EXTENSION, WEIDU_SETUP_PREFIX
from core.ArchiveExtractor import (
    ExtractionFailure,
    ExtractionLimits,
    ExtractionResult,
    extract_archive,
    extract_nested_archives,
)
from core.ArchiveStatus import sha256_file
from core.ComponentRequirement import normalize_tp2_name
from core.CustomModScanner import (
    ArchiveFile,
    CustomModScanner,
    FoundTp2,
    ScanCancelled,
    ScanProgress,
    ScanReport,
)
from core.GameModels import GameDefinition
from core.Mod import ModLookup
from core.QuickInstallPlan import QuickInstallPlan, UnresolvedReason
from core.validators.StructureValidator import StructureValidator

logger = logging.getLogger(__name__)

# Temporary folders of the archive analysis, removed once it ends
IMPORT_STAGING_PREFIX = "bws_archive_import_"
# Suffix of the copy being written into the download folder
PARTIAL_COPY_SUFFIX = ".part"


class ArchiveImportFailure(Enum):
    """Why an archive gave no mod."""

    EXTRACTION_REFUSED = "extraction_refused"
    NO_MISSING_MOD = "no_missing_mod"
    NO_NEW_MOD = "no_new_mod"
    COPY_FAILED = "copy_failed"


class ArchiveImportError(Exception):
    """The archive cannot deliver any missing mod; nothing was written.

    Attributes:
        details: Technical cause, or the missing mods the archive does not hold
        extraction_failure: Why the extraction was refused, for EXTRACTION_REFUSED
    """

    def __init__(
        self,
        failure: ArchiveImportFailure,
        details: str = "",
        extraction_failure: ExtractionFailure | None = None,
    ) -> None:
        super().__init__(f"{failure.value}: {details}")
        self.failure = failure
        self.details = details
        self.extraction_failure = extraction_failure


class ArchiveImportCancelled(Exception):
    """The import was cancelled before writing any definition."""


@dataclass(frozen=True, slots=True)
class MissingMod:
    """Mod the user may provide the archive of.

    Attributes:
        tp2_name: TP2 name as the log or the archive records it, without setup prefix
        games: Games of the sequences whose log installs it, none for a mod of the archive
    """

    tp2_name: str
    games: tuple[str, ...]

    @property
    def mod_key(self) -> str:
        return normalize_tp2_name(self.tp2_name)


# Entries an archive the user provides may deliver
MISSING_REASONS = frozenset({UnresolvedReason.UNKNOWN_MOD, UnresolvedReason.UNKNOWN_COMPONENT})


def missing_mods(
    plan: QuickInstallPlan, game: GameDefinition, catalogue: ModLookup
) -> dict[str, MissingMod]:
    """Mods of the logs the catalogue does not know, or knows as custom mods only.

    An official mod missing some logged components is no candidate: its
    definition is never replaced by the content of a user archive.

    Returns:
        The mods by logged mod identifier, in log order
    """
    games: dict[str, dict[str, None]] = {}
    tp2_names: dict[str, str] = {}
    for group in plan.unresolved_by_mod():
        if group.reason not in MISSING_REASONS:
            continue
        catalogued = catalogue.get_mod_by_id(group.mod_id)
        if catalogued is not None and not catalogued.custom:
            continue
        tp2_names.setdefault(group.mod_id, group.entries[0].tp2_stem)
        games.setdefault(group.mod_id, {})[game.sequences[group.sequence_index].game] = None

    return {
        mod_id: MissingMod(tp2_name, tuple(games[mod_id]))
        for mod_id, tp2_name in tp2_names.items()
    }


class CustomArchiveImporter:
    """Turns an archive the user provides into custom mods delivered by it."""

    def __init__(
        self,
        scanner: CustomModScanner,
        download_dir: Path,
        staging_root: Path = CACHE_DIR,
    ) -> None:
        """Initialize the importer.

        Args:
            scanner: Scanner of the catalogue, for the game of the logs
            download_dir: Folder the archive is copied into
            staging_root: Folder of the temporary extraction
        """
        self._scanner = scanner
        self._download_dir = download_dir
        self._staging_root = staging_root

    def import_archive(
        self,
        archive_path: Path,
        requested: MissingMod | None = None,
        candidates: list[MissingMod] | None = None,
        progress: ScanProgress | None = None,
        is_cancelled: Callable[[], bool] = lambda: False,
    ) -> ScanReport:
        """Add or update the missing mods the archive holds.

        Args:
            archive_path: Archive chosen by the user
            requested: Mod the user provides the archive for, owner of the archive
                when the archive holds it; None takes every mod of the archive
            candidates: Every missing mod of the logs, with a requested mod
            progress: Called before analysing each mod; without total while extracting
            is_cancelled: Polled between two steps

        Returns:
            Added and updated mods, and those the scan could not build

        Raises:
            ArchiveImportError: The archive holds no missing mod or cannot be used
            ArchiveImportCancelled: Cancelled before any definition was written
        """
        wanted = (
            None
            if requested is None
            else [
                requested,
                *(mod for mod in candidates or [] if mod.mod_key != requested.mod_key),
            ]
        )
        self._staging_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix=IMPORT_STAGING_PREFIX, dir=self._staging_root
        ) as staging:
            if progress:
                progress(0, 0, archive_path.name)
            found_mods = self._extract_missing_mods(archive_path, Path(staging), wanted)
            if is_cancelled():
                raise ArchiveImportCancelled()

            archive = self._store_archive(archive_path)
            logger.info(
                "Archive %s delivers %s",
                archive.filename,
                ", ".join(found.tp2_name for found in found_mods),
            )
            try:
                return self._scanner.scan_archive(found_mods, archive, progress, is_cancelled)
            except ScanCancelled as cancelled:
                raise ArchiveImportCancelled() from cancelled

    # ========================================
    # Extraction
    # ========================================

    def _extract_missing_mods(
        self, archive_path: Path, staging: Path, wanted: list[MissingMod] | None
    ) -> list[FoundTp2]:
        """Extract the archive and find the wanted mods it holds, in wanted order.

        Without wanted mods, every mod of the archive is wanted, the shallowest first.

        Raises:
            ArchiveImportError: No mod found can be added or updated
        """
        limits = ExtractionLimits()
        self._check_extraction(extract_archive(archive_path, staging, limits))

        found_mods = self._find_mods(staging, wanted or self._archive_mods(staging))
        # A repository may hold nothing but the archive of its mod
        if not found_mods:
            self._check_extraction(extract_nested_archives(staging, limits))
            found_mods = self._find_mods(staging, wanted or self._archive_mods(staging))

        if wanted is not None and not found_mods:
            raise ArchiveImportError(
                ArchiveImportFailure.NO_MISSING_MOD,
                ", ".join(mod.tp2_name for mod in wanted),
            )
        if all(self._scanner.is_official(found) for found in found_mods):
            raise ArchiveImportError(
                ArchiveImportFailure.NO_NEW_MOD,
                ", ".join(found.tp2_name for found in found_mods),
            )
        return found_mods

    @staticmethod
    def _check_extraction(result: ExtractionResult) -> None:
        if not result:
            raise ArchiveImportError(
                ArchiveImportFailure.EXTRACTION_REFUSED, result.detail, result.failure
            )

    @staticmethod
    def _find_mods(staging: Path, wanted: list[MissingMod]) -> list[FoundTp2]:
        """Locate each wanted mod in the extraction, as the scanner finds it in a game folder.

        The folder holding the mod folder, or the TP2 when it lies outside of it,
        plays the game folder: the TP2 resolves its own paths from there.
        """
        found_mods = []
        for mod in wanted:
            tp2_path = StructureValidator.find_tp2(staging, mod.tp2_name)
            if tp2_path is None:
                continue

            mod_dir = tp2_path.parent
            if mod_dir != staging and mod_dir.name.lower() == mod.mod_key:
                found_mods.append(FoundTp2(mod_dir.name, mod_dir.parent, mod.games))
            else:
                found_mods.append(
                    FoundTp2(CustomArchiveImporter._mod_name(tp2_path), mod_dir, mod.games)
                )
        return found_mods

    @staticmethod
    def _archive_mods(staging: Path) -> list[MissingMod]:
        """Every mod whose TP2 the extraction holds, the shallowest first: the likely owner."""
        tp2_paths = sorted(
            staging.rglob(f"*{TP2_EXTENSION}", case_sensitive=False),
            key=lambda path: (len(path.parts), path),
        )
        tp2_names: dict[str, str] = {}
        for tp2_path in tp2_paths:
            tp2_name = CustomArchiveImporter._mod_name(tp2_path)
            tp2_names.setdefault(normalize_tp2_name(tp2_name), tp2_name)
        return [MissingMod(tp2_name, ()) for tp2_name in tp2_names.values()]

    @staticmethod
    def _mod_name(tp2_path: Path) -> str:
        """Name of the mod a TP2 installs, in its own case, without setup prefix."""
        tp2_name = tp2_path.stem
        if tp2_name.lower().startswith(WEIDU_SETUP_PREFIX):
            tp2_name = tp2_name[len(WEIDU_SETUP_PREFIX) :]
        return tp2_name

    # ========================================
    # Download folder
    # ========================================

    def _store_archive(self, archive_path: Path) -> ArchiveFile:
        """Copy the archive into the download folder, never over another file.

        An identical file already there is reused.

        Raises:
            ArchiveImportError: The copy failed
        """
        sha256 = sha256_file(archive_path)
        size = archive_path.stat().st_size

        target = self._download_dir / archive_path.name
        index = 1
        while target.exists() and not self._is_same_file(target, archive_path, size, sha256):
            index += 1
            stem, dot, extensions = archive_path.name.partition(".")
            target = self._download_dir / f"{stem}_{index}{dot}{extensions}"

        if not target.exists():
            self._copy(archive_path, target)
        return ArchiveFile(target.name, size, sha256)

    @staticmethod
    def _is_same_file(path: Path, source: Path, size: int, sha256: str) -> bool:
        if path.resolve() == source.resolve():
            return True
        return path.is_file() and path.stat().st_size == size and sha256_file(path) == sha256

    @staticmethod
    def _copy(source: Path, target: Path) -> None:
        """Copy through a partial file, so that no truncated archive bears the final name."""
        partial = target.with_name(target.name + PARTIAL_COPY_SUFFIX)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, partial)
            os.replace(partial, target)
        except OSError as error:
            partial.unlink(missing_ok=True)
            logger.error("Copy of %s into %s failed: %s", source, target, error)
            raise ArchiveImportError(ArchiveImportFailure.COPY_FAILED, str(error)) from error
        logger.info("Archive %s copied into %s", source, target)
