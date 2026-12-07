"""Status and expected file of a mod archive, and the hash that proves it."""

from dataclasses import dataclass
from enum import Enum
import hashlib
from pathlib import Path

from core.Mod import Mod


class ArchiveStatus(str, Enum):
    """Status of a mod archive.

    Attributes:
        VALID: Archive present and hash matches
        INVALID_HASH: Archive present but hash mismatch
        INVALID_SIZE: Archive present but size mismatch
        MISSING: Archive not present in download folder
        DOWNLOADING: Archive is currently being downloaded
        ERROR: Download or verification error
        MANUAL_EXPECTED: No automatic download; the user must associate an archive
        NO_REFERENCE: Archive present but the catalogue publishes no hash to prove it
        MISMATCH_ACCEPTED: Hash differs from the catalogue and the user accepted it
    """

    VALID = "valid"
    MANUAL_EXPECTED = "manual_expected"
    NO_REFERENCE = "no_reference"
    MISMATCH_ACCEPTED = "mismatch_accepted"
    INVALID_HASH = "invalid_hash"
    INVALID_SIZE = "invalid_size"
    MISSING = "missing"
    DOWNLOADING = "downloading"
    ERROR = "error"
    VERIFYING = "verifying"
    UNKNOWN = "unknown"

    @property
    def is_usable(self) -> bool:
        """Check if the archive may be extracted, with a proof of variable strength.

        Returns:
            True if the hash matches, cannot be compared, or was explicitly accepted
        """
        return self in (
            ArchiveStatus.VALID,
            ArchiveStatus.NO_REFERENCE,
            ArchiveStatus.MISMATCH_ACCEPTED,
        )

    def is_accepted(self, ignore_warnings: bool, ignore_errors: bool) -> bool:
        """Whether the archive lets the installation go on, given the problems ignored.

        Ignoring warnings accepts a hash or size mismatch and takes precedence over
        ignoring errors, which accepts any checked archive.
        """
        if self == ArchiveStatus.UNKNOWN:
            return False
        if ignore_warnings:
            return self.is_usable or self in (
                ArchiveStatus.INVALID_HASH,
                ArchiveStatus.INVALID_SIZE,
            )
        return ignore_errors or self.is_usable


@dataclass
class ArchiveInfo:
    """Information about a mod archive.

    Attributes:
        mod_id: Mod identifier
        filename: Archive filename
        url: Download URL (None for manual downloads)
        expected_hash: Expected SHA-256 of the archive, empty if unpublished
        file_size: Expected file size in bytes (0 if unknown)
    """

    mod_id: str
    filename: str | None
    url: str | None
    expected_hash: str
    file_size: int = 0

    @classmethod
    def from_mod(cls, mod: Mod, platform: str) -> "ArchiveInfo":
        """Archive expected for a mod; without automatic download, the user provides it."""
        mod_file = mod.get_file_for_platform(platform) if mod.has_file() else None
        if mod_file is None:
            return cls(mod_id=mod.id, filename=None, url=None, expected_hash="")

        return cls(
            mod_id=mod.id,
            filename=mod_file.filename,
            url=mod_file.download if mod_file.has_download_url() else None,
            expected_hash=mod_file.sha256 or "",
            file_size=mod_file.size,
        )

    def __str__(self) -> str:
        """String representation for logging."""
        return f"{self.mod_id}: {self.filename}"


def sha256_file(path: Path) -> str:
    """Hex SHA-256 of a file, the hash the catalogue publishes for archives."""
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()
