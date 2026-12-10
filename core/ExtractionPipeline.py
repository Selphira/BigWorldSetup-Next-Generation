"""Prepare a mod in the game folder from its proven archive, or fail explicitly."""

from __future__ import annotations

import logging
from pathlib import Path
import shutil

from core.ArchiveExtractor import (
    ExtractionLimits,
    ExtractionResult,
    extract_archive,
    extract_nested_archives,
)
from core.ArchiveRegistry import ArchiveRecord
from core.ArchiveService import ArchiveService
from core.DirectoryMerger import merge_directories
from core.ExtractionManifest import ExtractionManifest
from core.ExtractionModels import ExtractionInfo, ExtractionStatus
from core.NonWeiDUPackager import NonWeiDUPackager, UnmatchedCopyRuleError
from core.PathCase import resolve_case
from core.tp2.Tp2Models import MucComponent, Tp2ParseError
from core.tp2.WeiDUTp2Parser import WeiDUTp2Parser
from core.TranslationManager import tr
from core.validators.StructureValidator import StructureValidator

logger = logging.getLogger(__name__)


class PreparationError(Exception):
    """A preparation step failed; the message is meant for the user."""


class ExtractionPipeline:
    """Prove, extract, normalize, check and merge one archive.

    The manifest of a mod is removed before anything else and written back
    only after every step succeeded, so a failure never looks like a success.
    A failed merge keeps the staging directory for diagnosis.
    """

    def __init__(self, archive_service: ArchiveService, platform: str) -> None:
        self._archive_service = archive_service
        self._platform = platform

    # ------------------------------------------------------------------
    # Proof of preparation
    # ------------------------------------------------------------------

    @staticmethod
    def is_prepared(info: ExtractionInfo, record: ArchiveRecord | None) -> bool:
        """Tell whether a mod was prepared from its current archive."""
        manifest = ExtractionManifest.load(info.manifest_path)
        if manifest is None or manifest.mod_id != info.mod_id:
            return False
        if not manifest.matches(info.archive_path, record):
            return False
        if not info.tp2_name:
            return info.destination_path.is_dir()
        # Mods provided by this archive are not looked for: their TP2 may only
        # appear when the provider is installed (checked before installation).
        return StructureValidator.locate_tp2(info.destination_path, info.tp2_name) is not None

    @classmethod
    def initial_status(
        cls, info: ExtractionInfo, record: ArchiveRecord | None
    ) -> ExtractionStatus:
        """Status of a planned extraction before any preparation is run."""
        if cls.is_prepared(info, record):
            return ExtractionStatus.EXTRACTED
        if not info.archive_path.exists():
            return ExtractionStatus.ARCHIVE_NOT_FOUND
        return ExtractionStatus.TO_EXTRACT

    @staticmethod
    def discard_preparation(info: ExtractionInfo) -> None:
        """Forget a preparation and remove what it merged, before preparing again.

        A mod with a TP2 only loses its own folder: the game folder holds the other mods.
        """
        ExtractionManifest.discard(info.manifest_path)

        prepared = (
            resolve_case(info.destination_path, info.tp2_name)
            if info.tp2_name
            else info.destination_path
        )
        if prepared is not None and prepared.exists():
            shutil.rmtree(prepared, ignore_errors=True)

    # ------------------------------------------------------------------
    # Preparation
    # ------------------------------------------------------------------

    def prepare(self, info: ExtractionInfo) -> None:
        """Run every step of the preparation.

        Raises:
            PreparationError: The first failing step, with a user-facing message
        """
        record = self._prove_archive(info)
        ExtractionManifest.discard(info.manifest_path)

        staging = info.staging_path
        self._reset_staging(staging)
        limits = ExtractionLimits()

        result = extract_archive(info.archive_path, staging, limits, info.mod.extract_recipe)
        if not result:
            raise self._extraction_refused(result)

        # A repository may hold nothing but the archive of its mod; a non-WeiDU
        # mod has no TP2 telling whether its content is all there
        non_weidu = not info.mod.weidu
        if (
            info.tp2_name
            and (non_weidu or StructureValidator.find_tp2(staging, info.tp2_name) is None)
            and not (result := extract_nested_archives(staging, limits))
        ):
            raise self._extraction_refused(result)

        # A non-WeiDU mod becomes a WeiDU one: its folder and generated TP2 are then checked as any
        if non_weidu:
            self._package(info, staging)
        if not StructureValidator.normalize_structure(staging, info.tp2_name):
            raise PreparationError(tr("page.extraction.error_structure_invalid"))
        if record.accepted_mismatch:
            self._check_planned_components(info, staging)

        self._merge(info, staging)

        ExtractionManifest.from_record(record).save(info.manifest_path)
        logger.info("Prepared %s from %s", info.mod_id, info.archive_path)

    def _prove_archive(self, info: ExtractionInfo) -> ArchiveRecord:
        """Hash an archive not proven since its last change and refuse an unusable one."""
        resolution = self._archive_service.ensure_verified(
            info.mod, info.archive_path, self._platform
        )
        if not resolution.status.is_usable:
            raise PreparationError(
                tr(
                    "page.extraction.error_archive_unproven",
                    status=tr(f"page.download.status.{resolution.status.value}"),
                )
            )
        return resolution.record

    @staticmethod
    def _extraction_refused(result: ExtractionResult) -> PreparationError:
        return PreparationError(
            tr(
                "page.extraction.error_extraction_refused",
                reason=tr(f"page.extraction.failure.{result.failure.value}"),
                detail=result.detail,
            )
        )

    @staticmethod
    def _reset_staging(staging: Path) -> None:
        """Start from an empty staging directory, dropping a previous failed attempt."""
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True)

    @staticmethod
    def _package(info: ExtractionInfo, staging: Path) -> None:
        """Write the TP2 installing a non-WeiDU mod, or refuse an archive it cannot place."""
        try:
            packaged = NonWeiDUPackager(info.mod).package(staging)
        except UnmatchedCopyRuleError as error:
            logger.error("Copy rule of %s matches no file: %s", info.mod_id, error)
            raise PreparationError(
                tr(
                    "page.extraction.error_copy_rule_unmatched",
                    component=error.component,
                    rule=error.rule.describe(),
                )
            ) from error
        if not packaged:
            raise PreparationError(tr("page.extraction.error_no_game_file"))

    @staticmethod
    def _check_planned_components(info: ExtractionInfo, staging: Path) -> None:
        """Compare the planned components with the TP2 of an archive accepted despite a mismatch."""
        absent: list[str] = []
        for tp2, planned in sorted(info.planned_components.items()):
            path = StructureValidator.locate_tp2(staging, tp2)
            if path is None:
                # A provided mod's TP2 may be created by the provider's installation
                continue
            try:
                definition = WeiDUTp2Parser(path.parent).parse_file(path)
            except Tp2ParseError as error:
                logger.error("Cannot compare components of %s: %s", path, error)
                raise PreparationError(
                    tr("page.extraction.error_tp2_unreadable", tp2=tp2)
                ) from error
            available = {
                item.designated
                for component in definition.components
                for item in (
                    component.components if isinstance(component, MucComponent) else [component]
                )
            }
            missing = sorted(planned - available, key=lambda number: int(number))
            if missing:
                absent.append(f"{tp2} ({', '.join(missing)})")
        if absent:
            raise PreparationError(
                tr("page.extraction.error_components_missing", components="; ".join(absent))
            )

    def _merge(self, info: ExtractionInfo, staging: Path) -> None:
        merge = merge_directories(staging, info.destination_path)
        for path in merge.overwritten_paths:
            logger.info("Extraction of %s overwrote %s", info.mod_id, path)
        if merge.success:
            return
        for path, message in merge.errors:
            logger.error("Merge of %s failed on %s: %s", info.mod_id, path, message)
        path, message = merge.errors[0]
        raise PreparationError(
            tr(
                "page.extraction.error_merge_failed",
                count=len(merge.errors),
                path=path,
                message=message,
                staging=staging,
            )
        )
