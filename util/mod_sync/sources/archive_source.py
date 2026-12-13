"""Archive download and hash calculation source."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import http.client
import logging
from pathlib import Path
import re
import shutil
from typing import Any
import urllib.error
from urllib.parse import unquote
import urllib.request

from constants import DOWNLOAD_USER_AGENT
from core.Platform import current_platform
from util.mod_sync.models.sync_progress import (
    SILENT_PROGRESS,
    ModProgress,
    SyncCancelled,
    SyncStep,
)

# Archive downloads: delay before each retry after a transient failure
# (network, timeout, HTTP 5xx or 429); a refused request is never retried
MOD_SYNC_DOWNLOAD_RETRY_DELAYS_SECONDS: tuple[float, ...] = (2.0, 5.0)


logger = logging.getLogger(__name__)

# Every platform a file entry without "platforms" applies to.
ALL_PLATFORMS = ("windows", "linux", "macos")

# Retired archives go to <archives_dir>/_old/<stem>.<sha8><ext>.
RETIRED_ARCHIVES_DIR = "_old"
RETIRED_HASH_LENGTH = 8

# Suffix of an archive being downloaded, before it replaces the one in place.
PARTIAL_DOWNLOAD_SUFFIX = ".part"

DOWNLOAD_TIMEOUT_SECONDS = 30

# Server answers worth retrying: overload and rate limiting; any other
# refusal (404, 410, 403...) is final
TRANSIENT_HTTP_STATUSES = frozenset({429})
TRANSIENT_HTTP_STATUS_FLOOR = 500

# Failures without a final answer from the server, besides URLError:
# timeout, cut or incomplete connection
TRANSIENT_NETWORK_ERRORS = (
    http.client.HTTPException,
    ConnectionError,
    TimeoutError,
)


class ArchiveDownloadError(Exception):
    """An archive that could not be downloaded, with the HTTP answer if there was one."""

    def __init__(self, url: str, status: int | None, reason: str, transient: bool):
        self.url = url
        self.status = status
        self.reason = reason
        self.transient = transient
        super().__init__(str(self))

    def __str__(self) -> str:
        if self.status is None:
            return self.reason
        return f"HTTP {self.status} {self.reason}".rstrip()

    @classmethod
    def from_exception(cls, url: str, error: Exception) -> ArchiveDownloadError:
        """Describe the failure of a download attempt, telling whether it may be retried."""
        if isinstance(error, urllib.error.HTTPError):
            transient = (
                error.code in TRANSIENT_HTTP_STATUSES
                or error.code >= TRANSIENT_HTTP_STATUS_FLOOR
            )
            return cls(url, error.code, str(error.reason or ""), transient)
        if isinstance(error, urllib.error.URLError):
            return cls(url, None, str(error.reason), transient=True)
        transient = isinstance(error, TRANSIENT_NETWORK_ERRORS)
        return cls(url, None, str(error) or type(error).__name__, transient)


@dataclass(frozen=True, slots=True)
class ArchiveFile:
    """Identity of an archive on disk, as stored in a definition file entry."""

    filename: str
    size: int
    sha256: str

    def apply_to(self, file_entry: dict[str, Any]) -> dict[str, Any]:
        """Return a copy of a file entry describing this archive."""
        return {
            **file_entry,
            "filename": self.filename,
            "size": self.size,
            "sha256": self.sha256,
        }

    @classmethod
    def trusted_from(cls, file_entry: dict[str, Any], local_size: int) -> ArchiveFile | None:
        """Return the archive a file entry describes, if a local one of its size can stand for it.

        A local archive of the stored size is taken for the hashed one without
        hashing it again; without stored hash, nothing can be trusted.
        """
        filename = file_entry.get("filename")
        stored_sha256 = file_entry.get("sha256")
        if not filename or not stored_sha256 or file_entry.get("size") != local_size:
            return None
        return cls(filename, local_size, stored_sha256)

    @staticmethod
    def is_described(file_entry: dict[str, Any]) -> bool:
        """Tell whether a file entry already holds the size and hash of its archive."""
        return file_entry.get("size") is not None and bool(file_entry.get("sha256"))

    def matches(self, file_entry: dict[str, Any]) -> bool:
        """Tell whether this archive is the one a file entry describes.

        The stored hash decides; without one, a stored size can still reveal
        a different archive, but never prove it is the same.
        """
        if stored_sha256 := file_entry.get("sha256"):
            return self.sha256 == stored_sha256

        stored_size = file_entry.get("size")
        return stored_size is None or self.size == stored_size


class ArchiveSource:
    """Hash the archives of one platform, downloading them when needed.

    Only entries applying to that platform (the machine one by default) are
    processed: the archive of another platform cannot be checked here, so
    its entry is left intact.
    """

    CHUNK_SIZE = 8192  # 8KB chunks for reading files

    def __init__(self, archives_dir: Path, platform: str | None = None):
        """Initialize archive source.

        Args:
            archives_dir: Directory where archives are stored
            platform: Platform whose archives are processed (machine one by default)
        """
        self.archives_dir = Path(archives_dir)
        self.platform = platform or current_platform()
        self.archives_dir.mkdir(exist_ok=True, parents=True)

    # ------------------------------------------------------------------
    # Public operations
    # ------------------------------------------------------------------

    def applies_to_platform(self, file_entry: dict[str, Any]) -> bool:
        """Tell whether a file entry is the archive of the processed platform."""
        platforms = file_entry.get("platforms") or ALL_PLATFORMS
        return self.platform in platforms

    def process(
        self,
        file_entry: dict[str, Any],
        refresh: bool = False,
        progress: ModProgress = SILENT_PROGRESS,
    ) -> ArchiveFile | None:
        """Return the archive matching a file entry, downloading it when needed.

        A local archive of the stored size is taken for the stored hash without
        hashing it; without stored hash, a local archive is hashed and used
        when its size does not contradict the stored one. A divergent one is
        downloaded again and the previous archive is retired to ``_old``. An
        archive whose entry is already described (size and hash) is not
        downloaded when missing: only a refresh downloads it.

        Args:
            file_entry: Stored entry {"filename", "size", "sha256", "download"}
            refresh: Download even a matching local archive, whose identity
                cannot be trusted (its download link changed, or its source
                published again under the same link)
            progress: Receives the download and hash steps, and the bytes
                downloaded; tells when the run is asked to stop

        Returns:
            The archive now in the archives directory, or None when a described
            archive is missing, without download link or when the downloaded
            archive cannot be read

        Raises:
            ArchiveDownloadError: The archive could not be downloaded
            SyncCancelled: The run was asked to stop; an archive being
                downloaded leaves nothing behind, one already downloaded is kept
        """
        filename = file_entry.get("filename")
        download_url = file_entry.get("download")

        local_path = self.find_archive(filename) if filename else None
        if local_path and not refresh:
            trusted = ArchiveFile.trusted_from(file_entry, local_path.stat().st_size)
            if trusted:
                logger.debug(f"Archive of the stored size, taken as valid: {filename}")
                return trusted

        local_archive = None
        if local_path:
            progress.step_started(SyncStep.HASH)
            local_archive = self._describe(local_path)
        if local_archive and not refresh and local_archive.matches(file_entry):
            logger.debug(f"Archive valid: {filename}")
            return local_archive

        if not local_path and not refresh and ArchiveFile.is_described(file_entry):
            logger.debug(f"Archive {filename} missing, its entry is already described")
            return None

        if refresh:
            logger.info(f"Archive {filename} may have been replaced, downloading it again")
        elif local_archive:
            logger.warning(f"Archive hash mismatch for {filename}, downloading it again")

        if not download_url:
            logger.warning(f"No download URL for {filename}")
            return None

        downloaded = self._download(download_url, filename, progress)
        if downloaded is None:
            return None

        # The divergent archive was replaced in place unless the server renamed it
        if local_archive and local_path.exists() and local_path.name != downloaded.filename:
            self._retire(local_path, local_archive.sha256)

        return downloaded

    def retire_unlisted(self, previous_files: list, current_files: list) -> list[Path]:
        """Retire the local archives of the processed platform that are no longer listed.

        A new release usually comes under a new name, so the archive it
        replaces is not overwritten in place and has to be retired here.

        Args:
            previous_files: File entries before the update
            current_files: File entries after the update

        Returns:
            Paths the retired archives were moved to
        """
        current_filenames = {
            entry.get("filename") for entry in current_files if isinstance(entry, dict)
        }
        retired_paths = []
        for previous_entry in previous_files:
            if not isinstance(previous_entry, dict) or not self.applies_to_platform(
                previous_entry
            ):
                continue

            filename = previous_entry.get("filename")
            if not filename or filename in current_filenames:
                continue

            local_archive = self.local_archive(previous_entry)
            if local_archive:
                retired_paths.append(
                    self._retire(self.archive_path(local_archive), local_archive.sha256)
                )
        return retired_paths

    def local_archive(self, file_entry: dict[str, Any]) -> ArchiveFile | None:
        """Return the archive of a file entry present on disk, without downloading it."""
        filename = file_entry.get("filename")
        local_path = self.find_archive(filename) if filename else None
        return self._describe(local_path) if local_path else None

    def archive_path(self, archive: ArchiveFile) -> Path:
        """Return where an archive of the archives directory is stored."""
        return self.archives_dir / archive.filename

    def find_archive(self, filename: str) -> Path | None:
        """Find archive file in archives directory.

        Args:
            filename: Archive filename to look for

        Returns:
            Path to archive or None if not found
        """
        archive_path = self.archives_dir / filename
        if archive_path.is_file():
            logger.debug(f"Found archive: {archive_path}")
            return archive_path

        logger.debug(f"Archive not found: {filename}")
        return None

    def calculate_sha256(self, file_path: Path) -> str:
        """Calculate SHA256 hash of a file.

        Args:
            file_path: Path to file

        Returns:
            SHA256 hex digest or empty string if error
        """
        sha256_hash = hashlib.sha256()

        try:
            with open(file_path, "rb") as f:
                for chunk in iter(lambda: f.read(self.CHUNK_SIZE), b""):
                    sha256_hash.update(chunk)

            result = sha256_hash.hexdigest()
            logger.debug(f"Calculated SHA256 for {file_path.name}: {result[:16]}...")
            return result

        except FileNotFoundError:
            logger.error(f"File not found: {file_path}")
            return ""
        except Exception as e:
            logger.error(f"Error calculating SHA256 for {file_path}: {e}")
            return ""

    @staticmethod
    def extract_filename_from_headers(response) -> str | None:
        """Extract filename from HTTP response headers.

        Tries multiple methods:
        1. Content-Disposition header
        2. URL path (fallback)

        Args:
            response: urllib.request response object

        Returns:
            Extracted filename or None
        """
        content_disposition = response.headers.get("Content-Disposition")
        if content_disposition:
            # RFC 5987 format: filename*=UTF-8''file.zip
            match = re.search(r"filename\*=(?:UTF-8'')?([^;\s]+)", content_disposition)
            if match:
                filename = unquote(match.group(1))
                logger.debug(
                    f"Extracted filename from Content-Disposition (RFC 5987): {filename}"
                )
                return filename.strip('"')

            # Standard format: filename="file name.zip" (may hold spaces) or filename=file.zip
            match = re.search(r'filename="([^"]+)"', content_disposition) or re.search(
                r"filename=([^;\s]+)", content_disposition
            )
            if match:
                filename = match.group(1)
                logger.debug(f"Extracted filename from Content-Disposition: {filename}")
                return filename.strip('"')

        # Fallback: extract from URL
        url = response.url
        filename = url.split("/")[-1].split("?")[0]  # Remove query params
        if filename and not filename.startswith("download"):
            logger.debug(f"Extracted filename from URL: {filename}")
            return filename

        return None

    # ------------------------------------------------------------------
    # Download and replacement
    # ------------------------------------------------------------------

    def _download(
        self,
        url: str,
        expected_filename: str | None,
        progress: ModProgress,
    ) -> ArchiveFile | None:
        """Download an archive and put it in place under its served name.

        The download goes to a partial file first, so a failure never touches
        the archive in place; a different archive already holding the final
        name is retired before being replaced.

        Raises:
            ArchiveDownloadError: Every attempt failed, or the server refused the request
            SyncCancelled: The run was asked to stop before the archive was put in place
        """
        partial_path = (
            self.archives_dir / f"{expected_filename or 'download'}{PARTIAL_DOWNLOAD_SUFFIX}"
        )
        progress.step_started(SyncStep.DOWNLOAD)
        try:
            served_filename = self._fetch_with_retries(url, partial_path, progress)
            progress.step_started(SyncStep.HASH)
        except BaseException:
            # Whatever stops the download, a stop included, its partial file never stays behind
            partial_path.unlink(missing_ok=True)
            raise

        return self._install_download(partial_path, served_filename or expected_filename)

    def _fetch_with_retries(
        self,
        url: str,
        target_path: Path,
        progress: ModProgress,
    ) -> str | None:
        """Fetch a URL, retrying after each transient failure.

        Returns:
            The filename announced by the server, if any

        Raises:
            ArchiveDownloadError: The last attempt failed, or the server refused the request
            SyncCancelled: The run was asked to stop, during an attempt or before a retry
        """
        retry_delays = iter(MOD_SYNC_DOWNLOAD_RETRY_DELAYS_SECONDS)
        while True:
            try:
                return self._fetch(url, target_path, progress)
            except SyncCancelled:
                raise
            except Exception as e:
                error = ArchiveDownloadError.from_exception(url, e)

            retry_delay = next(retry_delays, None) if error.transient else None
            if retry_delay is None:
                logger.error(f"Error downloading {url}: {error}")
                raise error

            logger.warning(f"Error downloading {url}: {error}, retrying in {retry_delay:g} s")
            progress.wait(retry_delay)

    def _install_download(self, partial_path: Path, filename: str | None) -> ArchiveFile | None:
        """Give a downloaded archive its final name, retiring a different one in place."""
        downloaded_sha256 = self.calculate_sha256(partial_path)
        if not filename or not downloaded_sha256:
            logger.error(f"Could not identify the downloaded archive {partial_path.name}")
            partial_path.unlink(missing_ok=True)
            return None

        target_path = self.archives_dir / filename
        if target_path.is_file():
            target_sha256 = self.calculate_sha256(target_path)
            if target_sha256 == downloaded_sha256:
                logger.info(f"Downloaded file is identical to existing {filename}")
                partial_path.unlink()
                return ArchiveFile(filename, target_path.stat().st_size, target_sha256)
            self._retire(target_path, target_sha256)

        partial_path.replace(target_path)
        size = target_path.stat().st_size
        logger.info(f"Downloaded {filename} ({size} bytes)")
        return ArchiveFile(filename, size, downloaded_sha256)

    def _fetch(
        self,
        url: str,
        target_path: Path,
        progress: ModProgress,
    ) -> str | None:
        """Write the content served at a URL to a file, block by block until a stop.

        Returns:
            The filename announced by the server, if any

        Raises:
            SyncCancelled: The run was asked to stop
        """
        request = urllib.request.Request(url, headers={"User-Agent": DOWNLOAD_USER_AGENT})
        with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
            served_filename = self.extract_filename_from_headers(response)
            total_size = int(response.headers.get("Content-Length", 0))
            downloaded = 0

            logger.info(f"Downloading {url}")
            with open(target_path, "wb") as f:
                while chunk := response.read(self.CHUNK_SIZE):
                    progress.checkpoint()
                    f.write(chunk)
                    downloaded += len(chunk)
                    if total_size > 0:
                        progress.step_progress(downloaded, total_size)

        return served_filename

    def _retire(self, archive_path: Path, sha256: str) -> Path:
        """Move a replaced archive to ``_old/<stem>.<sha8><ext>``."""
        retired_dir = archive_path.parent / RETIRED_ARCHIVES_DIR
        retired_dir.mkdir(exist_ok=True)

        retired_name = (
            f"{archive_path.stem}.{sha256[:RETIRED_HASH_LENGTH]}{archive_path.suffix}"
        )
        retired_path = retired_dir / retired_name
        shutil.move(archive_path, retired_path)

        logger.info(f"Retired previous archive {archive_path.name} → {retired_path}")
        return retired_path

    def _describe(self, archive_path: Path) -> ArchiveFile | None:
        """Return the identity of an archive on disk, or None if it cannot be read."""
        sha256 = self.calculate_sha256(archive_path)
        if not sha256:
            return None
        return ArchiveFile(archive_path.name, archive_path.stat().st_size, sha256)
