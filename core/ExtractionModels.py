"""Planned extraction of a mod archive and its status."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.Mod import Mod


class ExtractionStatus(Enum):
    """Status of archive extraction."""

    TO_EXTRACT = "to_extract"
    EXTRACTING = "extracting"
    EXTRACTED = "extracted"
    ERROR = "error"
    ARCHIVE_NOT_FOUND = "archive_not_found"

    @property
    def needs_extraction(self) -> bool:
        """Check if archive needs extraction."""
        return self in {ExtractionStatus.TO_EXTRACT, ExtractionStatus.ERROR}


@dataclass
class ExtractionInfo:
    """Archive to extract into a game folder.

    Attributes:
        extraction_id: Extraction identifier, one per archive and sequence
        mod_id: Mod owning the archive
        mod_name: Display name of the mod
        tp2_name: TP2 filename (without extension)
        archive_path: Archive to extract
        destination_path: Target extraction directory
        mod: Catalogue mod owning the archive, used to prove its identity
        manifest_path: Proof of preparation written after a full success
        planned_components: Planned component numbers per TP2, compared after an
            accepted mismatch
        error_message: Reason of the last failed preparation
    """

    extraction_id: str
    mod_id: str
    mod_name: str
    tp2_name: str
    archive_path: Path
    destination_path: Path
    mod: Mod
    manifest_path: Path
    planned_components: dict[str, set[str]] = field(default_factory=dict)
    error_message: str | None = None

    @property
    def staging_path(self) -> Path:
        """Directory receiving the raw archive content before the merge."""
        return self.destination_path / f"_temp_{self.tp2_name or self.mod_id}"
