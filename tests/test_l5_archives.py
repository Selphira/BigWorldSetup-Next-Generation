"""L5: archive identity, manual associations and their proof on disk."""

from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import threading

from PySide6.QtCore import QByteArray, QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtNetwork import QNetworkReply, QNetworkRequest
import pytest
from pytestqt.qtbot import QtBot

from core import DownloadManager as download_module
from core.ArchiveRegistry import ArchiveRegistry, ArchiveSource
from core.ArchiveService import ArchiveService
from core.ArchiveStatus import ArchiveInfo, ArchiveStatus
from core.DownloadManager import DOWNLOAD_MAX_ATTEMPTS, DownloadManager, DownloadWorker
from core.Mod import Mod
from core.StateManager import StateManager
from core.TranslationManager import tr
from tests.conftest import CONTENT_V1, archive_mod, make_download_page, sha256
from ui.ItemRoles import ROLE_TRANSFER
from ui.pages.DownloadPage import (
    COL_MOD_NAME,
    COL_ORDER,
    COL_SIZE,
    COL_STATUS,
    COL_TRANSFER,
    DownloadPage,
)
from ui.widgets.ArchiveTransferDelegate import TransferDisplay, TransferState

PLATFORM = "windows"
CONTENT_V2 = b"archive version 2"


def write_archive(path: Path, content: bytes, mtime_ns: int | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if mtime_ns is not None:
        os.utime(path, ns=(mtime_ns, mtime_ns))
    return path


@pytest.fixture
def registry(tmp_path: Path) -> ArchiveRegistry:
    return ArchiveRegistry.load(tmp_path / "archives.json")


@pytest.fixture
def service(registry: ArchiveRegistry) -> ArchiveService:
    return ArchiveService(registry)


# ----------------------------------------------------------------------
# Proof follows the file on disk
# ----------------------------------------------------------------------


def test_verified_download_is_valid_without_rehash(
    service: ArchiveService, downloads: Path
) -> None:
    mod = archive_mod()
    path = write_archive(downloads / "demo.zip", CONTENT_V1)

    assert (
        service.verify(mod, path, ArchiveSource.DOWNLOAD, PLATFORM).status
        is ArchiveStatus.VALID
    )
    assert service.resolve(mod, downloads, PLATFORM).status is ArchiveStatus.VALID


@pytest.mark.parametrize("source", list(ArchiveSource))
def test_resolution_reads_the_archive_status_once(
    service: ArchiveService,
    downloads: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: ArchiveSource,
) -> None:
    mod = archive_mod()
    path = write_archive(downloads / "demo.zip", CONTENT_V1)
    service.verify(mod, path, source, PLATFORM)
    real_stat = os.stat
    reads: list[str] = []

    def counted_stat(target: str | os.PathLike[str], *args: object, **kwargs: object):
        if Path(target) == path:
            reads.append(str(target))
        return real_stat(target, *args, **kwargs)

    monkeypatch.setattr(os, "stat", counted_stat)
    assert service.resolve(mod, downloads, PLATFORM).status is ArchiveStatus.VALID
    assert len(reads) == 1


def test_replaced_file_with_same_name_loses_its_proof(
    service: ArchiveService, downloads: Path
) -> None:
    mod = archive_mod()
    path = write_archive(downloads / "demo.zip", CONTENT_V1, mtime_ns=1_000_000_000)
    service.verify(mod, path, ArchiveSource.DOWNLOAD, PLATFORM)

    write_archive(path, CONTENT_V2, mtime_ns=2_000_000_000)

    resolution = service.resolve(mod, downloads, PLATFORM)
    assert resolution.status is ArchiveStatus.UNKNOWN
    assert service.verify(mod, path, ArchiveSource.DOWNLOAD, PLATFORM).status is (
        ArchiveStatus.INVALID_HASH
    )


def test_deleted_download_needs_download_again(
    service: ArchiveService, downloads: Path
) -> None:
    mod = archive_mod()
    path = write_archive(downloads / "demo.zip", CONTENT_V1)
    service.verify(mod, path, ArchiveSource.DOWNLOAD, PLATFORM)

    path.unlink()

    assert service.resolve(mod, downloads, PLATFORM).status is ArchiveStatus.MISSING


def test_archive_without_url_is_expected_manually(
    service: ArchiveService, downloads: Path
) -> None:
    resolution = service.resolve(archive_mod(url=None), downloads, PLATFORM)

    assert resolution.status is ArchiveStatus.MANUAL_EXPECTED
    assert resolution.path is None


def test_archive_without_reference_hash_is_a_weaker_proof(
    service: ArchiveService, downloads: Path
) -> None:
    mod = archive_mod(sha=None)
    path = write_archive(downloads / "demo.zip", CONTENT_V2, mtime_ns=1_000_000_000)

    status = service.verify(mod, path, ArchiveSource.DOWNLOAD, PLATFORM).status

    assert status is ArchiveStatus.NO_REFERENCE
    assert status.is_usable


# ----------------------------------------------------------------------
# Manual associations
# ----------------------------------------------------------------------


def test_manual_archive_with_other_name_takes_precedence(
    service: ArchiveService, downloads: Path, tmp_path: Path
) -> None:
    mod = archive_mod(url=None)
    manual = write_archive(tmp_path / "elsewhere" / "Demo-v1 (final).zip", CONTENT_V1)

    associated = service.associate_manual(mod, manual, PLATFORM)
    resolved = service.resolve(mod, downloads, PLATFORM)

    assert associated.status is ArchiveStatus.VALID
    assert resolved.path == manual
    assert resolved.status is ArchiveStatus.VALID


def test_mismatching_manual_archive_requires_explicit_acceptance(
    service: ArchiveService, registry: ArchiveRegistry, tmp_path: Path
) -> None:
    mod = archive_mod(size=0)
    manual = write_archive(tmp_path / "demo-fr.zip", CONTENT_V2)

    reviewed = service.associate_manual(mod, manual, PLATFORM)
    assert reviewed.status is ArchiveStatus.INVALID_HASH
    assert registry.get("demo") is None

    accepted = service.accept_mismatch(mod, reviewed.record, PLATFORM)
    assert accepted.status is ArchiveStatus.MISMATCH_ACCEPTED
    assert registry.get("demo").accepted_mismatch


def test_acceptance_does_not_cover_a_later_content(
    service: ArchiveService, tmp_path: Path
) -> None:
    mod = archive_mod(size=0)
    manual = write_archive(tmp_path / "demo-fr.zip", CONTENT_V2, mtime_ns=1_000_000_000)
    reviewed = service.associate_manual(mod, manual, PLATFORM)
    service.accept_mismatch(mod, reviewed.record, PLATFORM)

    write_archive(manual, b"another unreviewed content", mtime_ns=2_000_000_000)

    status = service.verify(mod, manual, ArchiveSource.MANUAL, PLATFORM).status
    assert status is ArchiveStatus.INVALID_HASH


def test_moved_manual_archive_is_expected_again(
    service: ArchiveService, downloads: Path, tmp_path: Path
) -> None:
    mod = archive_mod(url=None)
    manual = write_archive(tmp_path / "manual.zip", CONTENT_V1)
    service.associate_manual(mod, manual, PLATFORM)

    manual.rename(tmp_path / "moved.zip")

    assert service.resolve(mod, downloads, PLATFORM).status is ArchiveStatus.MANUAL_EXPECTED


# ----------------------------------------------------------------------
# Persistence and migration
# ----------------------------------------------------------------------


def test_proof_survives_a_new_session(registry: ArchiveRegistry, downloads: Path) -> None:
    mod = archive_mod()
    path = write_archive(downloads / "demo.zip", CONTENT_V1)
    ArchiveService(registry).verify(mod, path, ArchiveSource.DOWNLOAD, PLATFORM)

    reloaded = ArchiveService(ArchiveRegistry.load(registry.path))

    assert reloaded.resolve(mod, downloads, PLATFORM).status is ArchiveStatus.VALID


def test_verification_batch_saves_proofs_once_and_user_choices_at_once(
    registry: ArchiveRegistry, downloads: Path
) -> None:
    mod = archive_mod()
    service = ArchiveService(registry)
    downloaded = write_archive(downloads / "demo.zip", CONTENT_V1)
    manual = write_archive(downloads / "demo-manual.zip", CONTENT_V1)

    with service.deferred_saves():
        service.verify(mod, downloaded, ArchiveSource.DOWNLOAD, PLATFORM)
        assert ArchiveRegistry.load(registry.path).get("demo") is None

        service.associate_manual(mod, manual, PLATFORM)
        assert ArchiveRegistry.load(registry.path).get("demo").path == str(manual)

        service.verify(mod, downloaded, ArchiveSource.DOWNLOAD, PLATFORM)

    assert ArchiveRegistry.load(registry.path).get("demo").path == str(downloaded)


@pytest.mark.parametrize("corruption", ['{"format": ', '{"format": 99, "archives": {}}'])
def test_unreadable_registry_is_set_aside_and_restarts_empty(
    tmp_path: Path, corruption: str
) -> None:
    path = tmp_path / "archives.json"
    path.write_text(corruption, encoding="utf-8")

    registry = ArchiveRegistry.load(path)

    assert registry.get("demo") is None
    assert not path.exists()
    [kept] = tmp_path.glob("archives.json.unreadable-*")
    assert kept.read_text(encoding="utf-8") == corruption


def test_registry_held_by_another_process_is_kept_and_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "archives.json"
    content = '{"format": 1, "archives": {}}'
    path.write_text(content, encoding="utf-8")
    monkeypatch.setattr("core.atomic_io.SHARING_RETRY_DELAY_SECONDS", 0)

    def locked(*_args: object, **_kwargs: object) -> str:
        raise PermissionError("held by an antivirus")

    monkeypatch.setattr(Path, "read_text", locked)

    with pytest.raises(PermissionError):
        ArchiveRegistry.load(path)

    monkeypatch.undo()
    assert path.read_text(encoding="utf-8") == content
    assert not list(tmp_path.glob("archives.json.unreadable-*"))


def test_file_briefly_held_by_another_process_is_read_once_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "archives.json"
    path.write_text('{"format": 1, "archives": {}}', encoding="utf-8")
    monkeypatch.setattr("core.atomic_io.SHARING_RETRY_DELAY_SECONDS", 0)
    real_read_text = Path.read_text
    refusals = [PermissionError("held")]

    def briefly_locked(self: Path, *args: object, **kwargs: object) -> str:
        if refusals:
            raise refusals.pop()
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", briefly_locked)

    assert ArchiveRegistry.load(path).get("demo") is None
    assert path.exists()


def test_removing_manual_archive_keeps_download_proofs(
    state_manager: StateManager, downloads: Path
) -> None:
    path = write_archive(downloads / "demo.zip", CONTENT_V1)
    service = state_manager.get_archive_service()
    service.verify(archive_mod(), path, ArchiveSource.DOWNLOAD, PLATFORM)

    service.remove_manual("demo")

    assert state_manager.get_archive_registry().get("demo") is not None


def test_acceptance_requires_the_reviewed_content(
    service: ArchiveService, tmp_path: Path
) -> None:
    mod = archive_mod(size=0)
    manual = write_archive(tmp_path / "demo-fr.zip", CONTENT_V2, mtime_ns=1_000_000_000)
    reviewed = service.associate_manual(mod, manual, PLATFORM)

    write_archive(manual, b"changed after review", mtime_ns=2_000_000_000)

    assert (
        service.accept_mismatch(mod, reviewed.record, PLATFORM).status is ArchiveStatus.UNKNOWN
    )


# ----------------------------------------------------------------------
# Download worker against a local reply
# ----------------------------------------------------------------------


class LocalReply(QObject):
    """Stand-in for QNetworkReply delivering a scripted response."""

    readyRead = Signal()
    downloadProgress = Signal(object, object)
    finished = Signal()

    def __init__(
        self,
        body: bytes = b"",
        status: int | None = 200,
        content_type: str = "application/zip",
        error: QNetworkReply.NetworkError = QNetworkReply.NetworkError.NoError,
        headers: dict[str, bytes] | None = None,
    ) -> None:
        super().__init__()
        self._body = body
        self._status = status
        self._content_type = content_type
        self._error = error
        self._headers = headers or {}
        self.aborted = False

    def deliver(self) -> None:
        if self._body and not self.aborted:
            self.readyRead.emit()
        self.finished.emit()

    def readAll(self) -> QByteArray:
        body, self._body = self._body, b""
        return QByteArray(body)

    def abort(self) -> None:
        self.aborted = True
        if self._error == QNetworkReply.NetworkError.NoError:
            self._error = QNetworkReply.NetworkError.OperationCanceledError

    def error(self) -> QNetworkReply.NetworkError:
        return self._error

    def errorString(self) -> str:
        return self._error.name

    def attribute(self, attribute: QNetworkRequest.Attribute) -> int | None:
        return self._status

    def header(self, header: QNetworkRequest.KnownHeaders) -> str:
        return self._content_type

    def rawHeader(self, name: str) -> QByteArray:
        return QByteArray(self._headers.get(name, b""))


def run_worker(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    downloads_dir: Path,
    replies: list[LocalReply],
    expected_hash: str = "",
    requests: list[QNetworkRequest] | None = None,
) -> tuple[list[str], list[str]]:
    monkeypatch.setattr(download_module, "DOWNLOAD_RETRY_BASE_DELAY_MS", 1)
    info = ArchiveInfo("demo", "demo.zip", "https://example.invalid/demo.zip", expected_hash)
    worker = DownloadWorker(info, downloads_dir)

    def send(request: QNetworkRequest) -> LocalReply:
        if requests is not None:
            requests.append(request)
        reply = replies.pop(0)
        QTimer.singleShot(0, reply.deliver)
        return reply

    monkeypatch.setattr(worker, "_send_request", send)
    finished, errors = [], []
    worker.finished.connect(finished.append)
    worker.error.connect(errors.append)
    worker.start_download()
    qtbot.waitUntil(lambda: bool(finished or errors))
    return finished, errors


def test_html_page_is_rejected_and_previous_archive_kept(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, downloads: Path
) -> None:
    existing = write_archive(downloads / "demo.zip", CONTENT_V1)
    reply = LocalReply(b"<html>login</html>", content_type="text/html; charset=utf-8")

    finished, errors = run_worker(qtbot, monkeypatch, downloads, [reply])

    assert not finished and errors == [tr("page.download.error.html")]
    assert existing.read_bytes() == CONTENT_V1
    assert not (downloads / "demo.zip.part").exists()


def test_not_found_is_an_explicit_error_without_retry(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, downloads: Path
) -> None:
    replies = [
        LocalReply(status=404, error=QNetworkReply.NetworkError.ContentNotFoundError),
        LocalReply(CONTENT_V1),
    ]

    _, errors = run_worker(qtbot, monkeypatch, downloads, replies)

    assert errors == [tr("page.download.error.http_status", status=404)]
    assert len(replies) == 1


def test_timeout_is_retried_then_succeeds(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, downloads: Path
) -> None:
    replies = [
        LocalReply(status=None, error=QNetworkReply.NetworkError.TimeoutError),
        LocalReply(CONTENT_V1),
    ]

    finished, errors = run_worker(qtbot, monkeypatch, downloads, replies)

    assert finished == [str(downloads / "demo.zip")] and not errors
    assert (downloads / "demo.zip").read_bytes() == CONTENT_V1


def test_retries_are_bounded(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, downloads: Path
) -> None:
    replies = [
        LocalReply(status=None, error=QNetworkReply.NetworkError.TimeoutError)
        for _ in range(DOWNLOAD_MAX_ATTEMPTS + 1)
    ]

    _, errors = run_worker(qtbot, monkeypatch, downloads, replies)

    assert errors == ["TimeoutError"]
    assert len(replies) == 1


def resumed(body: bytes, start: int, total: int) -> LocalReply:
    content_range = f"bytes {start}-{total - 1}/{total}".encode()
    return LocalReply(body, status=206, headers={"Content-Range": content_range})


def test_interrupted_download_resumes_where_it_stopped(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, downloads: Path
) -> None:
    cut = 5
    requests: list[QNetworkRequest] = []
    replies = [
        LocalReply(
            CONTENT_V1[:cut],
            error=QNetworkReply.NetworkError.RemoteHostClosedError,
            headers={"ETag": b'"v1"'},
        ),
        resumed(CONTENT_V1[cut:], cut, len(CONTENT_V1)),
    ]

    finished, errors = run_worker(qtbot, monkeypatch, downloads, replies, requests=requests)

    assert finished and not errors
    assert (downloads / "demo.zip").read_bytes() == CONTENT_V1
    first, second = requests
    assert not first.hasRawHeader("Range")
    assert second.rawHeader("Range").data() == f"bytes={cut}-".encode()
    assert second.rawHeader("If-Range").data() == b'"v1"'
    assert not list(downloads.glob("demo.zip.part*"))


def test_failed_download_keeps_its_partial_body_for_the_next_launch(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, downloads: Path
) -> None:
    replies = [LocalReply(CONTENT_V1[:5], error=QNetworkReply.NetworkError.ContentAccessDenied)]

    _, errors = run_worker(qtbot, monkeypatch, downloads, replies)

    assert errors
    assert (downloads / "demo.zip.part").read_bytes() == CONTENT_V1[:5]


def test_server_ignoring_the_range_sends_the_whole_archive_again(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, downloads: Path
) -> None:
    write_archive(downloads / "demo.zip.part", b"body of another version")

    finished, _ = run_worker(qtbot, monkeypatch, downloads, [LocalReply(CONTENT_V1)])

    assert finished and (downloads / "demo.zip").read_bytes() == CONTENT_V1


@pytest.mark.parametrize(
    "refusal",
    [
        LocalReply(status=416, error=QNetworkReply.NetworkError.UnknownContentError),
        LocalReply(b"elsewhere", status=206, headers={"Content-Range": b"bytes 0-8/9"}),
    ],
    ids=["unsatisfiable", "other_range"],
)
def test_refused_resume_downloads_the_archive_from_its_start(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, downloads: Path, refusal: LocalReply
) -> None:
    write_archive(downloads / "demo.zip.part", CONTENT_V1[:5])
    requests: list[QNetworkRequest] = []

    finished, _ = run_worker(
        qtbot, monkeypatch, downloads, [refusal, LocalReply(CONTENT_V1)], requests=requests
    )

    assert finished and (downloads / "demo.zip").read_bytes() == CONTENT_V1
    assert [request.hasRawHeader("Range") for request in requests] == [True, False]


class ResumableArchiveHandler(BaseHTTPRequestHandler):
    """Serves ARCHIVE_BODY, cutting the connection halfway through the first full response."""

    def do_GET(self) -> None:
        requested = self.headers.get("Range")
        self.server.requests.append((requested, self.headers.get("If-Range")))
        if requested is None:
            self.send_response(200)
            self.send_header("Content-Length", str(len(ARCHIVE_BODY)))
            self.send_header("ETag", '"v1"')
            self.end_headers()
            self.wfile.write(ARCHIVE_BODY[: len(ARCHIVE_BODY) // 2])
            self.close_connection = True
            return

        start = int(requested.removeprefix("bytes=").rstrip("-"))
        self.send_response(206)
        self.send_header("Content-Length", str(len(ARCHIVE_BODY) - start))
        self.send_header(
            "Content-Range", f"bytes {start}-{len(ARCHIVE_BODY) - 1}/{len(ARCHIVE_BODY)}"
        )
        self.end_headers()
        self.wfile.write(ARCHIVE_BODY[start:])

    def log_message(self, *args: object) -> None:
        pass


ARCHIVE_BODY = bytes(range(256)) * 1024


@pytest.fixture
def archive_server() -> Iterator[ThreadingHTTPServer]:
    """Loopback server: no request leaves the machine."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), ResumableArchiveHandler)
    server.requests = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


def test_real_network_stack_resumes_a_cut_download(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    downloads: Path,
    archive_server: ThreadingHTTPServer,
) -> None:
    monkeypatch.setattr(download_module, "DOWNLOAD_RETRY_BASE_DELAY_MS", 1)
    port = archive_server.server_address[1]
    info = ArchiveInfo("demo", "demo.zip", f"http://127.0.0.1:{port}/demo.zip", "")
    worker = DownloadWorker(info, downloads)
    finished, errors = [], []
    worker.finished.connect(finished.append)
    worker.error.connect(errors.append)

    worker.start_download()
    qtbot.waitUntil(lambda: bool(finished or errors), timeout=10_000)

    assert finished and not errors
    assert (downloads / "demo.zip").read_bytes() == ARCHIVE_BODY
    (first, _), (resume, validator) = archive_server.requests
    assert first is None
    assert resume == f"bytes={len(ARCHIVE_BODY) // 2}-" and validator == '"v1"'


def test_download_differing_from_catalogue_keeps_previous_archive(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, downloads: Path
) -> None:
    existing = write_archive(downloads / "demo.zip", CONTENT_V1)

    finished, errors = run_worker(
        qtbot,
        monkeypatch,
        downloads,
        [LocalReply(CONTENT_V2)],
        expected_hash=sha256(CONTENT_V1),
    )

    assert not finished and errors == [tr("page.download.error.kept_previous")]
    assert existing.read_bytes() == CONTENT_V1


def test_matching_download_replaces_previous_archive(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, downloads: Path
) -> None:
    write_archive(downloads / "demo.zip", b"corrupted")

    finished, _ = run_worker(
        qtbot,
        monkeypatch,
        downloads,
        [LocalReply(CONTENT_V1)],
        expected_hash=sha256(CONTENT_V1),
    )

    assert finished and (downloads / "demo.zip").read_bytes() == CONTENT_V1


def test_unwritable_destination_is_reported(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, errors = run_worker(qtbot, monkeypatch, tmp_path / "absent", [LocalReply(CONTENT_V1)])

    prefix = tr("page.download.error.disk", error="")
    assert len(errors) == 1 and errors[0].startswith(prefix)


def test_archive_without_url_or_name_fails_cleanly(tmp_path: Path) -> None:
    worker = DownloadWorker(ArchiveInfo("demo", None, None, ""), tmp_path)
    errors = []
    worker.error.connect(errors.append)

    worker.start_download()

    assert errors == [tr("page.download.error.no_url")]


def test_progress_above_two_gibibytes_crosses_threads(qtbot: QtBot, tmp_path: Path) -> None:
    worker = DownloadWorker(ArchiveInfo("demo", "demo.zip", "u", ""), tmp_path)
    received = []
    worker.progress.connect(
        lambda done, total, speed: received.append((done, total)),
        Qt.ConnectionType.QueuedConnection,
    )
    size = 5 * 2**30

    worker.progress.emit(size - 1, size, 1.0)

    qtbot.waitUntil(lambda: received == [(size - 1, size)])


def test_queued_download_is_cancelled_before_it_starts(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = DownloadManager()
    manager.set_download_path(tmp_path)
    monkeypatch.setattr(manager, "MAX_CONCURRENT_DOWNLOADS", 0)
    canceled: list[str] = []
    completed: list[bool] = []
    manager.download_canceled.connect(canceled.append)
    manager.all_completed.connect(lambda: completed.append(True))

    manager.add_to_queue(ArchiveInfo("demo", "demo.zip", "u", ""))
    assert manager.is_queued("demo")
    assert manager.get_progress("demo") is None

    manager.cancel_download("demo")

    assert canceled == ["demo"]
    assert not manager.is_pending("demo")
    assert completed == [True]


# ----------------------------------------------------------------------
# Download page
# ----------------------------------------------------------------------


@pytest.fixture
def download_page(
    qtbot: QtBot, state_manager: StateManager, downloads: Path, monkeypatch: pytest.MonkeyPatch
) -> DownloadPage:
    mods = [
        archive_mod(),
        Mod(
            {
                "id": "manual",
                "name": "Manual",
                "links": {"homepage": "https://example.invalid/manual"},
                "files": [{"filename": "manual.zip", "size": 0, "sha256": None}],
            }
        ),
    ]
    return make_download_page(
        qtbot, state_manager, downloads, monkeypatch, mods, ["demo:0", "manual:0"]
    )


def test_provided_mod_requires_its_unselected_provider_archive(
    qtbot: QtBot,
    state_manager: StateManager,
    downloads: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundled = Mod({"id": "bundled", "name": "Bundled", "links": {}, "provided_by": "Demo"})
    page = make_download_page(
        qtbot, state_manager, downloads, monkeypatch, [archive_mod(), bundled], ["bundled:0"]
    )

    page.on_page_shown()

    assert set(page._session.archives) == {"demo"}
    assert page._session.statuses["demo"] is ArchiveStatus.MISSING
    assert page._archive_table.row_of("bundled") is None
    assert page._archive_table.rowCount() == 1
    assert not page.can_go_to_next_page()

    write_archive(downloads / "demo.zip", CONTENT_V1)
    page._session.verify(["demo"])
    qtbot.waitUntil(lambda: not page._session.is_verifying)

    assert page.can_go_to_next_page()


def test_archives_are_listed_in_install_order_without_provided_mods(
    qtbot: QtBot,
    state_manager: StateManager,
    downloads: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = Mod({"id": "aaa", "name": "Zulu", "links": {}})
    bundled = Mod({"id": "bundled", "name": "Bundled", "links": {}, "provided_by": "Demo"})
    page = make_download_page(
        qtbot,
        state_manager,
        downloads,
        monkeypatch,
        [archive_mod(), other, bundled],
        ["aaa:0", "bundled:0", "demo:0"],
    )
    state_manager.set_install_order({0: ["demo:0", "bundled:0", "aaa:0"]})

    page.on_page_shown()

    table = page._archive_table
    rows = [
        (table.item(row, COL_ORDER).text(), table.item(row, COL_MOD_NAME).text())
        for row in range(table.rowCount())
    ]
    assert rows == [("1", "Demo"), ("2", "Zulu")]
    assert list(page._session.archives) == ["demo", "aaa"]


def test_install_order_sort_puts_weidu_first_and_unordered_mods_last(
    state_manager: StateManager,
) -> None:
    state_manager.set_install_order({1: ["late:0"], 0: ["Early:0", "late:1", "early:1"]})

    ordered = state_manager.sort_by_install_order({"zeta", "early", "late", "weidu64", "alpha"})

    assert ordered == ["weidu64", "early", "late", "alpha", "zeta"]


def test_mod_without_url_is_listed_and_blocks_navigation(download_page: DownloadPage) -> None:
    download_page.on_page_shown()

    assert download_page._session.statuses["manual"] is ArchiveStatus.MANUAL_EXPECTED
    assert download_page._archive_table.row_of("manual") is not None
    assert not download_page.can_go_to_next_page()


def test_page_hashes_in_a_worker_and_accepts_weaker_proofs(
    qtbot: QtBot, download_page: DownloadPage, downloads: Path, tmp_path: Path
) -> None:
    write_archive(downloads / "demo.zip", CONTENT_V1)
    manual = write_archive(tmp_path / "Manual v2.zip", CONTENT_V2)
    download_page.on_page_shown()
    assert download_page._session.statuses["demo"] is ArchiveStatus.UNKNOWN

    download_page._session.verify(["demo"])
    download_page._session.associate_manual("manual", manual)
    qtbot.waitUntil(lambda: not download_page._session.is_verifying)

    assert download_page._session.statuses["demo"] is ArchiveStatus.VALID
    assert download_page._session.statuses["manual"] is ArchiveStatus.NO_REFERENCE
    assert download_page._displayed_filename("manual") == "Manual v2.zip"
    assert download_page.can_go_to_next_page()


def test_replaced_archive_is_unknown_on_next_visit(
    qtbot: QtBot, download_page: DownloadPage, downloads: Path
) -> None:
    path = write_archive(downloads / "demo.zip", CONTENT_V1, mtime_ns=1_000_000_000)
    download_page.on_page_shown()
    download_page._session.verify(["demo"])
    qtbot.waitUntil(lambda: not download_page._session.is_verifying)
    assert download_page._session.statuses["demo"] is ArchiveStatus.VALID

    write_archive(path, CONTENT_V2, mtime_ns=2_000_000_000)
    download_page.on_page_shown()

    assert download_page._session.statuses["demo"] is ArchiveStatus.UNKNOWN


def transfer_state(page: DownloadPage, mod_id: str) -> TransferState:
    item = page._archive_table.item(page._archive_table.row_of(mod_id), COL_TRANSFER)
    return item.data(ROLE_TRANSFER).state


def menu_texts(page: DownloadPage, mod_id: str) -> list[str]:
    return [
        action.text()
        for action in page._build_context_menu(mod_id).actions()
        if not action.isSeparator()
    ]


def test_missing_archive_is_started_and_cancelled_from_its_row(
    qtbot: QtBot, download_page: DownloadPage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(download_page._session.downloads, "MAX_CONCURRENT_DOWNLOADS", 0)
    download_page.on_page_shown()
    assert transfer_state(download_page, "demo") is TransferState.STARTABLE
    assert transfer_state(download_page, "manual") is TransferState.IDLE

    download_page._transfer_delegate.start_requested.emit(
        download_page._archive_table.row_of("demo")
    )

    assert transfer_state(download_page, "demo") is TransferState.QUEUED
    assert download_page._btn_cancel_all.isEnabled()
    assert not download_page.can_go_to_next_page()
    assert download_page._summary_label.isHidden()
    assert not download_page._global_progress.isHidden()

    download_page._transfer_delegate.cancel_requested.emit(
        download_page._archive_table.row_of("demo")
    )

    assert not download_page._session.is_downloading
    assert not download_page._btn_cancel_all.isEnabled()
    assert download_page._session.statuses["demo"] is ArchiveStatus.MISSING
    assert transfer_state(download_page, "demo") is TransferState.STARTABLE
    assert not download_page._summary_label.isHidden()
    assert download_page._global_progress.isHidden()


def test_valid_download_offers_no_replacement_archive(
    qtbot: QtBot, download_page: DownloadPage, downloads: Path
) -> None:
    write_archive(downloads / "demo.zip", CONTENT_V1)
    download_page.on_page_shown()
    download_page._session.verify(["demo"])
    qtbot.waitUntil(lambda: not download_page._session.is_verifying)

    assert download_page._session.statuses["demo"] is ArchiveStatus.VALID
    assert tr("page.download.context.associate") not in menu_texts(download_page, "demo")
    assert transfer_state(download_page, "demo") is TransferState.IDLE


def test_valid_manual_archive_can_still_be_replaced(
    qtbot: QtBot, download_page: DownloadPage, tmp_path: Path
) -> None:
    custom = write_archive(tmp_path / "Demo custom.zip", CONTENT_V1)
    download_page.on_page_shown()

    download_page._session.associate_manual("demo", custom)
    qtbot.waitUntil(lambda: not download_page._session.is_verifying)

    assert download_page._session.statuses["demo"] is ArchiveStatus.VALID
    texts = menu_texts(download_page, "demo")
    assert tr("page.download.context.associate") in texts
    assert tr("page.download.context.remove_association") in texts
    assert transfer_state(download_page, "demo") is TransferState.IDLE


def test_invalid_filter_lists_size_mismatches(
    qtbot: QtBot, download_page: DownloadPage, downloads: Path
) -> None:
    write_archive(downloads / "demo.zip", CONTENT_V1 + b" truncated elsewhere")
    download_page.on_page_shown()
    download_page._session.verify(["demo"])
    qtbot.waitUntil(lambda: not download_page._session.is_verifying)
    assert download_page._session.statuses["demo"] is ArchiveStatus.INVALID_SIZE

    combo = download_page._filter_combo
    combo.setCurrentIndex(combo.findData("invalid"))

    assert download_page._archive_table.row_of("demo") is not None
    assert download_page._archive_table.row_of("manual") is None


def test_cancel_button_of_a_running_download_is_clickable(
    qtbot: QtBot, download_page: DownloadPage
) -> None:
    download_page.on_page_shown()
    download_page.resize(1200, 600)
    download_page.show()
    qtbot.waitExposed(download_page)
    table = download_page._archive_table
    row = download_page._archive_table.row_of("demo")
    table.item(row, COL_TRANSFER).setData(
        ROLE_TRANSFER, TransferDisplay(TransferState.DOWNLOADING, 40, "40 % · 1 MB/s · 5s")
    )
    cell = table.visualRect(table.model().index(row, COL_TRANSFER))
    cancel_button = QPoint(cell.right() - 12, cell.center().y())

    with qtbot.waitSignal(download_page._transfer_delegate.cancel_requested) as blocker:
        qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=cancel_button)

    assert blocker.args == [row]


def test_size_column_sorts_by_bytes_not_by_text(
    qtbot: QtBot,
    state_manager: StateManager,
    downloads: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def sized_mod(mod_id: str, size: int) -> Mod:
        return Mod(
            {
                "id": mod_id,
                "name": mod_id,
                "links": {},
                "files": [{"filename": f"{mod_id}.zip", "size": size, "sha256": None}],
            }
        )

    # As text, "900.0 B" < "9.8 KB" < "2.0 MB" would not follow the byte counts.
    mods = [sized_mod("big", 2 * 1024**2), sized_mod("small", 900), sized_mod("mid", 10_000)]
    page = make_download_page(
        qtbot, state_manager, downloads, monkeypatch, mods, ["big:0", "small:0", "mid:0"]
    )
    page.on_page_shown()

    page._archive_table.sortItems(COL_SIZE, Qt.SortOrder.AscendingOrder)

    table = page._archive_table
    names = [table.item(row, COL_MOD_NAME).text() for row in range(table.rowCount())]
    assert names == ["small", "mid", "big"]
    assert table.item(0, COL_SIZE).text() == "900.0 B"


def test_summary_counts_archives_and_opens_their_filter(
    qtbot: QtBot, download_page: DownloadPage, downloads: Path
) -> None:
    write_archive(downloads / "demo.zip", CONTENT_V1)
    download_page.on_page_shown()
    download_page._session.verify(["demo"])
    qtbot.waitUntil(lambda: not download_page._session.is_verifying)

    summary = download_page._summary_label.text()
    assert tr("page.download.summary.valid", count=1) in summary
    assert tr("page.download.summary.manual_expected", count=1) in summary
    assert "summary.missing" not in summary
    assert tr("page.download.summary.missing", count=0) not in summary

    download_page._summary_label.linkActivated.emit("manual_expected")

    assert download_page._filter_combo.currentData() == "manual_expected"
    assert download_page._archive_table.row_of("manual") is not None
    assert download_page._archive_table.row_of("demo") is None


def test_table_rebuild_shows_every_row_and_counts_the_summary_once(
    download_page: DownloadPage, monkeypatch: pytest.MonkeyPatch
) -> None:
    download_page.on_page_shown()
    summaries: list[bool] = []
    refresh_summary = download_page._refresh_summary
    monkeypatch.setattr(
        download_page,
        "_refresh_summary",
        lambda: (summaries.append(True), refresh_summary()),
    )

    download_page._refresh_archive_table()

    table = download_page._archive_table
    status_item = table.item_of("manual", COL_STATUS)
    assert status_item.text() == tr("page.download.status.manual_expected")
    assert status_item.toolTip() == tr("page.download.manual_expected_tooltip")
    assert table.item_of("demo", COL_TRANSFER).data(ROLE_TRANSFER).state is (
        TransferState.STARTABLE
    )
    assert summaries == [True]


def test_failed_download_verifies_the_archive_left_on_disk_after_one_resolution(
    qtbot: QtBot, download_page: DownloadPage, downloads: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_archive(downloads / "demo.zip", CONTENT_V1)
    download_page.on_page_shown()
    resolved: list[str] = []
    resolve = download_page._session.archive_service.resolve
    monkeypatch.setattr(
        download_page._session.archive_service,
        "resolve",
        lambda mod, *args: (resolved.append(mod.id), resolve(mod, *args))[1],
    )

    download_page._session.downloads.download_error.emit("demo", "connection lost")
    qtbot.waitUntil(lambda: not download_page._session.is_verifying)

    assert resolved == ["demo"]
    assert download_page._session.statuses["demo"] is ArchiveStatus.VALID


def test_failed_download_without_archive_on_disk_stays_in_error(
    download_page: DownloadPage,
) -> None:
    download_page.on_page_shown()

    download_page._session.downloads.download_error.emit("demo", "connection lost")

    assert not download_page._session.is_verifying
    assert download_page._session.statuses["demo"] is ArchiveStatus.ERROR
    status_item = download_page._archive_table.item_of("demo", COL_STATUS)
    assert status_item.toolTip() == tr(
        "page.download.error_download_failed", message="connection lost"
    )
