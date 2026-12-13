from collections import Counter, deque
from collections.abc import Callable
from dataclasses import astuple, dataclass
import logging
import os
from pathlib import Path
import re
import time
from typing import ClassVar
from weakref import WeakSet

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from constants import DOWNLOAD_USER_AGENT
from core.ArchiveStatus import ArchiveInfo, sha256_file
from core.TranslationManager import tr

# Downloads: inactivity timeout and bounded retries with exponential delay
DOWNLOAD_TRANSFER_TIMEOUT_MS = 60_000
DOWNLOAD_MAX_ATTEMPTS = 3
DOWNLOAD_RETRY_BASE_DELAY_MS = 2_000

# Body received so far, and the remote version it belongs to (ETag or Last-Modified)
PARTIAL_SUFFIX = ".part"
VALIDATOR_SUFFIX = ".part.validator"

# HTTP statuses of a resumed download
HTTP_PARTIAL_CONTENT = 206
HTTP_RANGE_NOT_SATISFIABLE = 416
CONTENT_RANGE_START = re.compile(r"bytes\s+(\d+)-")


logger = logging.getLogger(__name__)


# ============================================================================
# Data Models
# ============================================================================


@dataclass
class DownloadProgress:
    """Progress information for an active download.

    Attributes:
        archive_info: Archive being downloaded
        bytes_received: Number of bytes downloaded
        bytes_total: Total bytes to download
        speed_bps: Current download speed in bytes per second
    """

    archive_info: ArchiveInfo
    bytes_received: int = 0
    bytes_total: int = 0
    speed_bps: float = 0.0

    @property
    def progress_percent(self) -> float:
        """Calculate download progress percentage.

        Returns:
            Progress as percentage (0-100)
        """
        if self.bytes_total <= 0:
            return 0.0
        return (self.bytes_received / self.bytes_total) * 100.0

    @property
    def time_remaining_seconds(self) -> float:
        """Estimate time remaining for download.

        Returns:
            Estimated seconds remaining (0 if unknown)
        """
        if self.speed_bps <= 0:
            return 0.0

        remaining_bytes = self.bytes_total - self.bytes_received
        return remaining_bytes / self.speed_bps


# ============================================================================
# Download Worker (runs in separate thread)
# ============================================================================


class DownloadWorker(QObject):
    """Worker for downloading a single archive in a separate thread.

    The body is written to a `.part` file. It replaces the final archive only
    when the hash matches the catalogue, or when there is no previous archive
    to preserve; the hash is computed here, never on the UI thread.

    The `.part` survives failed attempts, cancellations and restarts: the next
    attempt asks for the missing bytes only (`Range`), and `If-Range` makes the
    server send the whole file again when it changed meanwhile. It is deleted
    only when a complete body is refused by the hash check, or when the server
    cannot resume it.

    Signals:
        progress: Emitted on download progress (bytes_received, bytes_total, speed_bps);
            byte counts are Python ints so that archives above 2 GiB are reported
        finished: Emitted when download completes successfully (file_path)
        error: Emitted on download error (error_message)
    """

    # Signals
    cancel_requested = Signal()
    progress = Signal(object, object, float)
    finished = Signal(str)
    error = Signal(str)

    RETRYABLE_ERRORS = frozenset(
        {
            QNetworkReply.NetworkError.TimeoutError,
            QNetworkReply.NetworkError.OperationCanceledError,
            QNetworkReply.NetworkError.RemoteHostClosedError,
            QNetworkReply.NetworkError.TemporaryNetworkFailureError,
            QNetworkReply.NetworkError.NetworkSessionFailedError,
            QNetworkReply.NetworkError.ProxyTimeoutError,
            QNetworkReply.NetworkError.UnknownNetworkError,
        }
    )

    def __init__(self, archive_info: ArchiveInfo, download_path: Path):
        """Initialize download worker.

        Args:
            archive_info: Archive to download
            download_path: Directory to save the file
        """
        super().__init__()
        self.cancel_requested.connect(self.cancel, Qt.ConnectionType.QueuedConnection)
        self.archive_info = archive_info
        self.download_path = download_path
        self._network_manager: QNetworkAccessManager | None = None
        self._reply: QNetworkReply | None = None
        self._start_time = 0.0
        self._output_file = None
        self._temp_path: Path | None = None
        self._validator_path: Path | None = None
        # Bytes already received when the current attempt was sent
        self._offset = 0
        self._response_checked = False
        self._attempt = 0
        self._failure: str | None = None
        self._cancelled = False
        self._done = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @Slot()
    def start_download(self) -> None:
        """Start the first attempt."""
        if not self.archive_info.url or not self.archive_info.filename:
            self._conclude_error(tr("page.download.error.no_url"))
            return

        self._temp_path = self.download_path / (self.archive_info.filename + PARTIAL_SUFFIX)
        self._validator_path = self.download_path / (
            self.archive_info.filename + VALIDATOR_SUFFIX
        )
        self._start_attempt()

    @Slot()
    def cancel(self) -> None:
        """Cancel the download, keeping the partial file for a later resume."""
        logger.info(f"Cancelled download: {self.archive_info.filename}")
        self._cancelled = True
        if self._reply:
            # The reply then finishes and `_on_reply_finished` concludes.
            self._reply.abort()
            return
        # Waiting between two attempts: nothing else will conclude.
        self._conclude_error("cancelled")

    def _start_attempt(self) -> None:
        if self._cancelled or self._done:
            return

        self._attempt += 1
        self._failure = None
        self._response_checked = False
        try:
            self._offset = self._partial_size()
            # Kept open across network callbacks, closed when the attempt concludes.
            self._output_file = open(self._temp_path, "ab")  # noqa: SIM115
        except OSError as error:
            self._conclude_error(tr("page.download.error.disk", error=str(error)))
            return

        if self._network_manager is None:
            self._network_manager = QNetworkAccessManager(self)
        self._reply = self._send_request(self._build_request())
        self._reply.readyRead.connect(self._on_ready_read)
        self._reply.downloadProgress.connect(self._on_download_progress)
        self._reply.finished.connect(self._on_reply_finished)
        self._start_time = time.monotonic()

        logger.info(
            "Started download: %s (attempt %d/%d, from byte %d)",
            self.archive_info.filename,
            self._attempt,
            DOWNLOAD_MAX_ATTEMPTS,
            self._offset,
        )

    def _build_request(self) -> QNetworkRequest:
        request = QNetworkRequest(self.archive_info.url)
        request.setHeader(QNetworkRequest.KnownHeaders.UserAgentHeader, DOWNLOAD_USER_AGENT)
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy,
        )
        request.setTransferTimeout(DOWNLOAD_TRANSFER_TIMEOUT_MS)
        # Byte offsets count the stored body: no transparent decompression.
        request.setRawHeader(b"Accept-Encoding", b"identity")
        if self._offset > 0:
            request.setRawHeader(b"Range", f"bytes={self._offset}-".encode("ascii"))
            validator = self._read_validator()
            if validator:
                request.setRawHeader(b"If-Range", validator.encode("latin-1"))
        return request

    def _send_request(self, request: QNetworkRequest) -> QNetworkReply:
        """Issue the request; separated so tests can substitute a local reply."""
        return self._network_manager.get(request)

    # ------------------------------------------------------------------
    # Reply handling
    # ------------------------------------------------------------------

    def _on_ready_read(self) -> None:
        """Write the received data, refusing a body that cannot be the archive."""
        if not self._reply or not self._output_file or self._failure:
            return

        try:
            if not self._response_checked:
                self._response_checked = True
                if self._range_refused(self._reply):
                    self._reply.abort()
                    return
                self._failure = self._unexpected_response()
                if self._failure:
                    self._reply.abort()
                    return
                self._prepare_output()

            self._output_file.write(self._reply.readAll().data())
        except OSError as error:
            self._failure = tr("page.download.error.disk", error=str(error))
            self._reply.abort()

    def _prepare_output(self) -> None:
        """Keep the partial body when the server resumes it, else start it over."""
        if self._is_resumed(self._reply):
            logger.info("Resuming %s at byte %d", self.archive_info.filename, self._offset)
            return

        self._output_file.seek(0)
        self._output_file.truncate()
        self._offset = 0
        self._write_validator(self._reply)

    def _on_download_progress(self, bytes_received: int, bytes_total: int) -> None:
        elapsed = time.monotonic() - self._start_time
        speed_bps = bytes_received / elapsed if elapsed > 0 else 0.0

        # A resumed reply counts only the bytes it sends.
        if self._reply is not None and self._is_resumed(self._reply):
            bytes_received += self._offset
            if bytes_total >= 0:
                bytes_total += self._offset
        if bytes_total < 0:
            bytes_total = self.archive_info.file_size

        self.progress.emit(int(bytes_received), int(bytes_total), speed_bps)

    def _on_reply_finished(self) -> None:
        """Conclude the attempt exactly once, whatever ended it."""
        reply, self._reply = self._reply, None
        if reply is None:
            return
        self._close_output()

        network_error = reply.error()
        # A resumed request answered without any byte cannot be trusted either.
        range_refused = self._range_refused(reply) or (
            self._offset > 0
            and not self._response_checked
            and network_error == QNetworkReply.NetworkError.NoError
        )
        failure = self._failure or self._unexpected_response(reply)
        error_string = reply.errorString()
        reply.deleteLater()

        if self._cancelled:
            self._conclude_error("cancelled")
            return

        if range_refused:
            # Without a resume offset the next attempt cannot be refused again.
            logger.warning(
                "Server cannot resume %s at byte %d, downloading it again",
                self.archive_info.filename,
                self._offset,
            )
            self._discard_partial()
            self._start_attempt()
            return

        if failure is None and network_error == QNetworkReply.NetworkError.NoError:
            self._install_downloaded_file()
            return

        if failure is None and self._should_retry(network_error):
            delay = DOWNLOAD_RETRY_BASE_DELAY_MS * 2 ** (self._attempt - 1)
            logger.warning(
                "Download of %s failed (%s), retry in %d ms",
                self.archive_info.filename,
                error_string,
                delay,
            )
            QTimer.singleShot(delay, self._start_attempt)
            return

        self._conclude_error(failure or error_string)

    def _unexpected_response(self, reply: QNetworkReply | None = None) -> str | None:
        """Explain why the response cannot be the expected archive, if so."""
        reply = reply or self._reply
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        if status in (403, 404, 410):
            return tr("page.download.error.http_status", status=status)

        content_type = reply.header(QNetworkRequest.KnownHeaders.ContentTypeHeader) or ""
        if str(content_type).lower().startswith("text/html") and not self._expects_html():
            return tr("page.download.error.html")
        return None

    def _is_resumed(self, reply: QNetworkReply) -> bool:
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        return self._offset > 0 and status == HTTP_PARTIAL_CONTENT

    def _range_refused(self, reply: QNetworkReply) -> bool:
        """Tell whether the server refused the resume offset or answered another range."""
        if self._offset == 0:
            return False
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        if status == HTTP_RANGE_NOT_SATISFIABLE:
            return True
        if status != HTTP_PARTIAL_CONTENT:
            return False
        content_range = reply.rawHeader("Content-Range").data().decode("latin-1")
        match = CONTENT_RANGE_START.match(content_range.strip())
        return match is None or int(match.group(1)) != self._offset

    def _expects_html(self) -> bool:
        return self.archive_info.filename.lower().endswith((".htm", ".html"))

    def _should_retry(self, network_error: QNetworkReply.NetworkError) -> bool:
        if self._attempt >= DOWNLOAD_MAX_ATTEMPTS:
            return False
        if network_error in self.RETRYABLE_ERRORS:
            return True
        # Server-side 5xx errors are reported as InternalServerError & co.
        return network_error in (
            QNetworkReply.NetworkError.InternalServerError,
            QNetworkReply.NetworkError.ServiceUnavailableError,
        )

    # ------------------------------------------------------------------
    # Files
    # ------------------------------------------------------------------

    def _install_downloaded_file(self) -> None:
        """Replace the final archive unless that would destroy a better one.

        A previous archive is preserved when the new body does not match the
        catalogue hash: the catalogue may lag behind the mod, but the user then
        decides, and an archive they may have accepted is never lost. Without a
        reference hash nothing distinguishes them, and the requested download wins.
        """
        final_path = self.download_path / self.archive_info.filename
        try:
            if (
                final_path.exists()
                and self.archive_info.expected_hash
                and not self._matches_expected_hash(self._temp_path)
            ):
                self._discard_partial()
                self._conclude_error(tr("page.download.error.kept_previous"))
                return
            self._temp_path.replace(final_path)
        except OSError as error:
            logger.error(f"Failed to install downloaded file: {error}")
            self._conclude_error(tr("page.download.error.disk", error=str(error)))
            return

        self._delete_quietly(self._validator_path)
        logger.info(f"Download completed: {self.archive_info.filename}")
        self._done = True
        self._release_network()
        self.finished.emit(str(final_path))

    def _matches_expected_hash(self, path: Path) -> bool:
        return sha256_file(path) == self.archive_info.expected_hash.lower()

    def _partial_size(self) -> int:
        try:
            return self._temp_path.stat().st_size
        except FileNotFoundError:
            return 0

    def _close_output(self) -> None:
        """Close the partial body, flushed to disk before it may replace the archive."""
        if self._output_file:
            try:
                self._output_file.flush()
                os.fsync(self._output_file.fileno())
                self._output_file.close()
            except OSError as error:
                self._failure = self._failure or tr(
                    "page.download.error.disk", error=str(error)
                )
            self._output_file = None

    def _drop_empty_partial(self) -> None:
        """Delete a partial body holding nothing to resume."""
        try:
            empty = self._temp_path is not None and self._temp_path.stat().st_size == 0
        except OSError:
            return
        if empty:
            self._discard_partial()

    def _discard_partial(self) -> None:
        self._delete_quietly(self._temp_path)
        self._delete_quietly(self._validator_path)

    def _read_validator(self) -> str | None:
        try:
            return self._validator_path.read_text(encoding="latin-1").strip() or None
        except OSError:
            return None

    def _write_validator(self, reply: QNetworkReply) -> None:
        """Remember the version of a body sent from its start, for `If-Range`.

        A weak ETag cannot validate a byte range: Last-Modified is used instead.
        """
        etag = reply.rawHeader("ETag").data().decode("latin-1").strip()
        validator = etag if etag and not etag.startswith("W/") else ""
        validator = validator or reply.rawHeader("Last-Modified").data().decode("latin-1")
        try:
            if validator.strip():
                self._validator_path.write_text(validator.strip(), encoding="latin-1")
            else:
                self._validator_path.unlink(missing_ok=True)
        except OSError as error:
            logger.warning("Cannot record the version of %s: %s", self._temp_path, error)

    @staticmethod
    def _delete_quietly(path: Path | None) -> None:
        try:
            if path:
                path.unlink(missing_ok=True)
        except OSError as error:
            logger.warning("Failed to delete %s: %s", path, error)

    def _conclude_error(self, message: str) -> None:
        if self._done:
            return
        self._done = True
        self._close_output()
        self._drop_empty_partial()
        self._release_network()
        if message != "cancelled":
            logger.error(f"Download error for {self.archive_info.filename}: {message}")
        self.error.emit(message)

    def _release_network(self) -> None:
        if self._network_manager:
            self._network_manager.deleteLater()
            self._network_manager = None


# ============================================================================
# Download Manager
# ============================================================================


class DownloadManager(QObject):
    """Manages multiple concurrent downloads.

    Handles download queue, concurrent download limit, and progress tracking.

    Signals:
        download_started: Emitted when download starts (mod_id)
        download_progress: Emitted on progress (mod_id, DownloadProgress)
        download_finished: Emitted when download completes (mod_id)
        download_canceled: Emitted when download is canceled (mod_id)
        download_error: Emitted on error (mod_id, error_message)
    """

    # Signals
    download_started = Signal(str)
    download_progress = Signal(str, object)
    download_finished = Signal(str)
    download_canceled = Signal(str)
    download_error = Signal(str, str)
    all_completed = Signal()

    MAX_CONCURRENT_DOWNLOADS = 5

    # Archives written by the running downloads of every manager: two downloads
    # of one file, for two mods or by two managers, would mix their bodies.
    _paths_in_use: ClassVar[set[Path]] = set()
    _instances: ClassVar[WeakSet["DownloadManager"]] = WeakSet()

    def __init__(self, follow_thread: Callable[[QThread], None] | None = None):
        """
        Args:
            follow_thread: Registers each download thread the application waits for
        """
        super().__init__()
        self._follow_thread = follow_thread or (lambda _thread: None)
        DownloadManager._instances.add(self)
        self.download_path: Path | None = None

        self._cancelling: set[str] = set()
        self._active_downloads: dict[str, tuple[DownloadWorker, QThread, DownloadProgress]] = {}
        # Workers whose download ended, kept alive until their thread has exited:
        # dropping the last Python reference earlier deletes them from the UI
        # thread while their own thread still runs, which crashes the application.
        self._stopping_workers: dict[QThread, DownloadWorker] = {}
        self._download_queue: deque[ArchiveInfo] = deque()
        self._queued_keys: set[tuple] = set()
        self._queued_mods: Counter[str] = Counter()

    def set_download_path(self, download_path: Path):
        """Update download path."""
        self.download_path = download_path

    def add_to_queue(self, archive_info: ArchiveInfo) -> None:
        """Add archive to download queue.

        Args:
            archive_info: Archive to download
        """
        if (
            archive_info.mod_id in self._active_downloads
            or self._queue_key(archive_info) in self._queued_keys
        ):
            return

        self._download_queue.append(archive_info)
        self._queued_keys.add(self._queue_key(archive_info))
        self._queued_mods[archive_info.mod_id] += 1
        logger.info(f"Added to queue: {archive_info.filename}")
        self._process_queue()

    def cancel_all(self) -> None:
        """Drop queued downloads and cancel the active ones.

        Queued downloads are dropped silently; once none is active any more,
        the end of the downloads is reported as after the last one.
        """
        dropped = bool(self._download_queue)
        self._download_queue.clear()
        self._queued_keys.clear()
        self._queued_mods.clear()
        for mod_id in list(self._active_downloads):
            self.cancel_download(mod_id)

        if dropped:
            self._check_completion()

    def cancel_download(self, mod_id: str) -> None:
        """Cancel a queued download, or an active one inside its own thread.

        A queued download is dropped at once. An active worker reports the
        cancellation through its error signal. Both end with `download_canceled`.

        Args:
            mod_id: Mod identifier
        """
        if mod_id in self._active_downloads:
            self._cancelling.add(mod_id)
            worker, _, _ = self._active_downloads[mod_id]
            worker.cancel_requested.emit()
            return

        if not self.is_queued(mod_id):
            return
        for archive_info in [info for info in self._download_queue if info.mod_id == mod_id]:
            self._download_queue.remove(archive_info)
            self._queued_keys.discard(self._queue_key(archive_info))
        del self._queued_mods[mod_id]
        logger.info(f"Removed from queue: {mod_id}")
        self.download_canceled.emit(mod_id)
        self._check_completion()

    def get_active_downloads(self) -> list[DownloadProgress]:
        """Get list of active downloads.

        Returns:
            List of download progress objects
        """
        return [progress for _, _, progress in self._active_downloads.values()]

    def get_progress(self, mod_id: str) -> DownloadProgress | None:
        """Progress of the active download of a mod, None when it is not running.

        Args:
            mod_id: Mod identifier

        Returns:
            Progress of the running download, or None
        """
        active = self._active_downloads.get(mod_id)
        return active[2] if active else None

    def is_queued(self, mod_id: str) -> bool:
        """Whether the archive of a mod waits for a free download slot.

        Args:
            mod_id: Mod identifier

        Returns:
            True while the download is queued and not yet started
        """
        return self._queued_mods[mod_id] > 0

    def is_pending(self, mod_id: str) -> bool:
        """Whether the archive of a mod is queued or being downloaded.

        Args:
            mod_id: Mod identifier

        Returns:
            True from queuing until the download ends
        """
        return mod_id in self._active_downloads or self.is_queued(mod_id)

    def _start_download_worker(self, archive_info: ArchiveInfo) -> None:
        """Start a download worker in a separate thread.

        Args:
            archive_info: Archive to download
        """
        try:
            thread = QThread(self)
            worker = DownloadWorker(archive_info, self.download_path)
            progress = DownloadProgress(archive_info)

            worker.moveToThread(thread)

            mod_id = archive_info.mod_id

            worker.progress.connect(
                self._on_worker_progress, Qt.ConnectionType.QueuedConnection
            )
            worker.finished.connect(
                self._on_worker_finished, Qt.ConnectionType.QueuedConnection
            )
            worker.error.connect(self._on_worker_error, Qt.ConnectionType.QueuedConnection)

            thread.started.connect(worker.start_download)
            thread.finished.connect(
                self._on_thread_finished, Qt.ConnectionType.QueuedConnection
            )

            self._active_downloads[mod_id] = (worker, thread, progress)
            target = self._target_path(self.download_path, archive_info)
            if target is not None:
                self._paths_in_use.add(target)

            self._follow_thread(thread)
            thread.start()

            logger.info(f"Started download worker for {archive_info.filename}")
            self.download_started.emit(mod_id)

        except Exception as e:
            logger.error(f"Failed to start download worker: {e}", exc_info=True)
            self.download_error.emit(archive_info.mod_id, str(e))

    @Slot(object, object, float)
    def _on_worker_progress(
        self, bytes_received: int, bytes_total: int, speed_bps: float
    ) -> None:
        """Handle worker progress update.

        Args:
            bytes_received: Bytes downloaded
            bytes_total: Total bytes
            speed_bps: Download speed
        """
        mod_id = self.sender().archive_info.mod_id
        try:
            if mod_id in self._active_downloads:
                _, _, progress = self._active_downloads[mod_id]
                progress.bytes_received = bytes_received
                progress.bytes_total = bytes_total
                progress.speed_bps = speed_bps
                self.download_progress.emit(mod_id, progress)
        except Exception as e:
            logger.error(f"Error in progress handler: {e}", exc_info=True)

    @Slot(str)
    def _on_worker_finished(self, file_path: str) -> None:
        """Handle worker completion.

        Args:
            file_path: Path to downloaded file
        """
        mod_id = self.sender().archive_info.mod_id
        try:
            logger.debug(f"Worker finished for {mod_id}")

            if mod_id in self._active_downloads:
                self._stop_worker(mod_id)
                logger.info(f"Download completed: {mod_id}")

            self._cancelling.discard(mod_id)
            self.download_finished.emit(mod_id)
            self._process_queue()
            self._check_completion()

        except Exception as e:
            logger.error(f"Error in finished handler: {e}", exc_info=True)

    @Slot(str)
    def _on_worker_error(self, error_message: str) -> None:
        """Handle worker error.

        Args:
            error_message: Error description
        """
        mod_id = self.sender().archive_info.mod_id
        try:
            logger.debug(f"Worker error for {mod_id}: {error_message}")

            if mod_id in self._active_downloads:
                self._stop_worker(mod_id)
                logger.error(f"Download failed: {mod_id}")

            if mod_id in self._cancelling:
                self._cancelling.remove(mod_id)
                self.download_canceled.emit(mod_id)
            else:
                self.download_error.emit(mod_id, error_message)
            self._process_queue()
            self._check_completion()
        except Exception as e:
            logger.error(f"Error in error handler: {e}", exc_info=True)

    def _stop_worker(self, mod_id: str) -> None:
        """Stop the thread of an ended download, keeping its worker until it exits."""
        worker, thread, _ = self._active_downloads.pop(mod_id)
        self._stopping_workers[thread] = worker
        thread.quit()
        self._release_path(self._target_path(worker.download_path, worker.archive_info))

    def _release_path(self, target: Path | None) -> None:
        """Free an archive path and start the downloads of other managers waiting for it."""
        if target is None:
            return
        self._paths_in_use.discard(target)
        for manager in list(self._instances):
            if manager is not self:
                manager._process_queue()

    @Slot()
    def _on_thread_finished(self) -> None:
        """Delete a worker and its thread from the UI thread once the thread has exited."""
        thread = self.sender()
        thread.wait()
        self._stopping_workers.pop(thread, None)
        thread.deleteLater()

    def _check_completion(self) -> None:
        """Check if all downloads are complete and emit signal if so."""
        if not self._active_downloads and not self._download_queue:
            logger.info("All downloads completed")
            self.all_completed.emit()

    @staticmethod
    def _target_path(download_path: Path | None, archive_info: ArchiveInfo) -> Path | None:
        if download_path is None or not archive_info.filename:
            return None
        return download_path / archive_info.filename

    @staticmethod
    def _queue_key(archive_info: ArchiveInfo) -> tuple:
        """Return a hashable key equal for archives that compare equal.

        `ArchiveInfo` is a mutable dataclass, hence unhashable; its field
        tuple reproduces the dataclass equality used to reject duplicates.
        """
        return astuple(archive_info)

    def _process_queue(self) -> None:
        """Start queued downloads while slots are free.

        A download whose archive is already being written waits in the queue
        until that download ends.
        """
        try:
            logger.debug(
                f"Processing queue: {len(self._download_queue)} queued, "
                f"{len(self._active_downloads)} active"
            )

            for archive_info in list(self._download_queue):
                if len(self._active_downloads) >= self.MAX_CONCURRENT_DOWNLOADS:
                    break
                if self._target_path(self.download_path, archive_info) in self._paths_in_use:
                    continue

                self._download_queue.remove(archive_info)
                self._queued_keys.discard(self._queue_key(archive_info))
                self._queued_mods[archive_info.mod_id] -= 1
                self._start_download_worker(archive_info)
        except Exception as e:
            logger.error(f"Error processing queue: {e}", exc_info=True)
