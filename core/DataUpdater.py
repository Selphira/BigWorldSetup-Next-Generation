import logging
from pathlib import Path
import shutil
import tempfile
import threading

from PySide6.QtCore import QObject, Signal
import requests

from constants import (
    BASE_CATALOGUE_DIR,
    CATALOGUE_VERSION_FILE_NAME,
    DATA_SCHEMA_VERSION,
    DOWNLOAD_TIMEOUT_SECONDS,
    DOWNLOADED_CATALOGUE_DIR,
    SCHEMAS_DIR,
)
from core.ArchiveExtractor import ExtractionLimits, extract_archive
from core.ArchiveStatus import sha256_file
from core.atomic_io import write_json_atomic
from core.CatalogueLocation import CatalogueLocation, is_schema_compatible
from core.ProgressEmitter import ProgressEmitter
from core.TranslationManager import tr
from validation.catalogue import validate_catalogue

# Catalogue published on the GitHub pages of the project, and its download
GITHUB_PAGES_BASE = "https://selphira.github.io/BigWorldSetup-Next-Generation"
DATA_VERSION_URL = f"{GITHUB_PAGES_BASE}/data_version.json"
DATA_ZIP_URL = f"{GITHUB_PAGES_BASE}/data.zip"
DATA_DOWNLOAD_MAX_ATTEMPTS = 3
DOWNLOAD_CHUNK_BYTES = 8192
# Progress reached once the catalogue is downloaded, then once it is extracted
DOWNLOAD_PROGRESS_SHARE = 50
EXTRACTED_PROGRESS = 90


logger = logging.getLogger(__name__)


class UpdateCancelledError(Exception):
    """The update was cancelled before the catalogue was touched."""


class DataUpdater(QObject):
    """
    Download the published catalogue into DOWNLOADED_CATALOGUE_DIR.

    The shipped catalogue is never written. Transaction directories are
    created next to the downloaded catalogue, on the same volume.

    May run in a worker thread. A cancellation is accepted until the activation
    of the downloaded catalogue starts; past that point the update always ends
    with the new catalogue or the restored one.

    Signals:
        progress: Progress percentage
        status_changed: Status message
        update_error: Error message
    """

    progress = Signal(int)
    status_changed = Signal(str)
    update_error = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._cancel_lock = threading.Lock()
        self._cancelled = False
        self._activation_started = False
        self._progress = ProgressEmitter(self.progress.emit)

    def request_cancel(self) -> bool:
        """
        Ask the update to stop without touching the catalogue.

        Returns:
            True if the catalogue is guaranteed to stay unchanged, False if its
            activation has already started and must be awaited
        """
        with self._cancel_lock:
            if self._activation_started:
                return False

            self._cancelled = True
            return True

    def check_for_updates(self) -> bool:
        """Check if data updates are available and compatible."""
        try:
            remote_version = self._fetch_remote_version()
            if self._cancelled:
                logger.info("Data update check cancelled")
                return False

            if not remote_version:
                logger.info("No remote version info available")
                return False

            if not is_schema_compatible(remote_version):
                logger.warning(
                    "Remote data schema %s is incompatible with this app version (%s)",
                    remote_version.get("data_schema_version", "unknown"),
                    DATA_SCHEMA_VERSION,
                )
                return False

            local_version = CatalogueLocation.active(
                DOWNLOADED_CATALOGUE_DIR, BASE_CATALOGUE_DIR, downloaded_enabled=True
            ).read_version()
            needs_update = self._is_update_needed(local_version, remote_version)

            logger.info(
                f"Update {'available' if needs_update else 'not needed'}: "
                f"{remote_version.get('commit_hash', 'unknown')} "
                f"(schema: {remote_version.get('data_schema_version', 'unknown')})"
            )
            return needs_update

        except Exception as e:
            logger.warning(f"Failed to check for data updates: {e}")
            return False

    def update_data(self) -> bool:
        """Download, validate and activate the published catalogue."""
        backup_dir: Path | None = None
        temp_dir: Path | None = None
        committed = False

        try:
            if not self.recover_pending_update():
                raise OSError("Catalogue recovery failed; backup retained")
            remote_version = self._fetch_remote_version()
            self._raise_if_cancelled()
            if not remote_version or not remote_version.get("sha256"):
                raise ValueError("Missing published SHA-256")
            if not is_schema_compatible(remote_version):
                logger.error("Cannot update: incompatible data schema")
                self.update_error.emit(tr("app.incompatible_data_schema"))
                return False

            DOWNLOADED_CATALOGUE_DIR.parent.mkdir(parents=True, exist_ok=True)
            temp_dir = Path(
                tempfile.mkdtemp(prefix="bws_data_", dir=DOWNLOADED_CATALOGUE_DIR.parent)
            )
            zip_path = temp_dir / "data.zip"

            if not self._download_file(DATA_ZIP_URL, zip_path):
                return False

            if sha256_file(zip_path) != remote_version["sha256"].lower():
                raise ValueError("Catalogue SHA-256 mismatch")

            self._raise_if_cancelled()
            self.status_changed.emit(tr("app.extracting_data"))
            extract_dir = temp_dir / "extracted"
            extraction = extract_archive(zip_path, extract_dir, ExtractionLimits())
            if not extraction:
                error = f"{extraction.failure.value} {extraction.detail}".strip()
                self.update_error.emit(tr("app.extraction_failed", error=error))
                return False
            self._progress.force(EXTRACTED_PROGRESS)

            self._raise_if_cancelled()
            report = validate_catalogue(extract_dir, SCHEMAS_DIR)
            if not report.valid:
                raise ValueError(f"Invalid catalogue: {report.diagnostics}")
            write_json_atomic(extract_dir / CATALOGUE_VERSION_FILE_NAME, remote_version)

            self._start_activation()
            self.status_changed.emit(tr("app.backing_up_existing_data"))
            backup_dir = self._create_backup()

            self.status_changed.emit(tr("app.installing_update"))
            extract_dir.rename(DOWNLOADED_CATALOGUE_DIR)
            self._progress.force(100)

            if backup_dir:
                backup_dir.rename(temp_dir / "previous")
            committed = True

            self.status_changed.emit(tr("app.update_complete"))
            logger.info("Data update completed successfully")
            return True

        except UpdateCancelledError:
            logger.info("Data update cancelled before activation")
            return False

        except Exception as e:
            logger.error("Data update failed", exc_info=True)
            self.update_error.emit(tr("app.update_failed", error=str(e)))
            return False

        finally:
            if backup_dir and not committed:
                self._restore_backup(backup_dir)
            if temp_dir and temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)

    def _raise_if_cancelled(self) -> None:
        if self._cancelled:
            raise UpdateCancelledError

    def _start_activation(self) -> None:
        """Enter the activation, from which a cancellation is refused."""
        with self._cancel_lock:
            self._raise_if_cancelled()
            self._activation_started = True

    @staticmethod
    def _fetch_remote_version() -> dict | None:
        """Fetch remote version information."""
        try:
            with requests.get(DATA_VERSION_URL, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
                response.raise_for_status()
                return response.json()
        except Exception as e:
            logger.warning(f"Failed to fetch remote version: {e}")
            return None

    @staticmethod
    def _is_update_needed(local: dict | None, remote: dict) -> bool:
        """Tell whether the published version is newer than the local one.

        Commit hashes only tell two versions apart; their publication
        timestamps order them, so that an application shipped with a newer
        catalogue does not download an older one.
        """
        if not local:
            return True

        local_hash = local.get("commit_hash", "")
        if local_hash and local_hash == remote.get("commit_hash", ""):
            return False

        return remote.get("timestamp", 0) > local.get("timestamp", 0)

    def _download_file(self, url: str, dest: Path) -> bool:
        """Download file with progress reporting and retry logic."""
        for attempt in range(1, DATA_DOWNLOAD_MAX_ATTEMPTS + 1):
            try:
                self._raise_if_cancelled()
                self.status_changed.emit(
                    tr(
                        "app.downloading_data",
                        attempt=attempt,
                        max_retries=DATA_DOWNLOAD_MAX_ATTEMPTS,
                    )
                )

                with requests.get(
                    url, stream=True, timeout=DOWNLOAD_TIMEOUT_SECONDS
                ) as response:
                    response.raise_for_status()
                    downloaded = self._write_response(response, dest)

                logger.info(f"Downloaded {downloaded} bytes")
                return True

            except UpdateCancelledError:
                raise

            except Exception as e:
                logger.warning(f"Download attempt {attempt} failed: {e}")
                if attempt == DATA_DOWNLOAD_MAX_ATTEMPTS:
                    self.update_error.emit(tr("app.download_failed", error=str(e)))

        return False

    def _write_response(self, response: requests.Response, dest: Path) -> int:
        """Stream the response body to `dest`, checking for cancellation between chunks."""
        total_size = int(response.headers.get("content-length", 0))
        downloaded = 0
        self._progress.restart()

        with open(dest, "wb") as f:
            for chunk in response.iter_content(chunk_size=DOWNLOAD_CHUNK_BYTES):
                self._raise_if_cancelled()
                if chunk:
                    f.write(chunk)
                    downloaded += len(chunk)
                    if total_size > 0:
                        self._progress.report(
                            downloaded * DOWNLOAD_PROGRESS_SHARE // total_size
                        )

        return downloaded

    @staticmethod
    def _create_backup() -> Path | None:
        """Move the current catalogue to a recoverable sibling before activation."""
        if not DOWNLOADED_CATALOGUE_DIR.exists():
            return None
        backup = DOWNLOADED_CATALOGUE_DIR.with_name(f"{DOWNLOADED_CATALOGUE_DIR.name}_backup")
        if backup.exists():
            raise FileExistsError(f"Pending catalogue recovery: {backup}")
        DOWNLOADED_CATALOGUE_DIR.rename(backup)
        return backup

    def recover_pending_update(self) -> bool:
        """Roll back an interrupted activation before any catalogue is loaded."""
        backup = DOWNLOADED_CATALOGUE_DIR.with_name(f"{DOWNLOADED_CATALOGUE_DIR.name}_backup")
        return not backup.exists() or self._restore_backup(backup)

    def _restore_backup(self, backup_dir: Path) -> bool:
        """Restore by rename; retain the backup if any recovery step fails."""
        discarded: Path | None = None
        try:
            self.status_changed.emit(tr("app.restoring_backup"))
            if DOWNLOADED_CATALOGUE_DIR.exists():
                discarded = Path(
                    tempfile.mkdtemp(
                        prefix="bws_discarded_", dir=DOWNLOADED_CATALOGUE_DIR.parent
                    )
                )
                DOWNLOADED_CATALOGUE_DIR.rename(discarded / DOWNLOADED_CATALOGUE_DIR.name)
            backup_dir.rename(DOWNLOADED_CATALOGUE_DIR)
            logger.info("Backup restored successfully")
            return True
        except OSError as error:
            logger.exception("Failed to restore backup at %s", backup_dir)
            self.update_error.emit(tr("app.update_failed", error=str(error)))
            return False
        finally:
            if discarded and DOWNLOADED_CATALOGUE_DIR.exists():
                shutil.rmtree(discarded, ignore_errors=True)
