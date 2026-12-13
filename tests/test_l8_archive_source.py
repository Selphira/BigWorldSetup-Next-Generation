"""L8: mod_sync hashes the machine archives and keeps those of other platforms."""

from email.message import Message
import json
from pathlib import Path
from typing import Any
import urllib.error

import pytest

from tests.conftest import OfflineLCCSource, RecordingSyncObserver, sha256
from util.mod_sync.models.sync_progress import ModProgress, SyncStep
from util.mod_sync.models.sync_result import (
    ModFilter,
    ModSyncResult,
    SyncConfig,
    SyncReason,
    SyncStatus,
)
from util.mod_sync.orchestrator import ModSyncOrchestrator
from util.mod_sync.sources.archive_source import ArchiveDownloadError, ArchiveSource

# Test archives are not real ones: they are never extracted
pytestmark = pytest.mark.usefixtures("skipped_extraction")

PLATFORM = "windows"
OLD_CONTENT = b"old archive"
# Of another size: a local archive of the stored size is taken as valid
NEW_CONTENT = b"new archive, rebuilt"
DOWNLOAD_URL = "https://example.org/demo.zip"


@pytest.fixture
def archives_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "archives"
    directory.mkdir()
    return directory


@pytest.fixture
def server_dir(tmp_path: Path) -> Path:
    """Directory served through file:// URLs, standing for the mod host."""
    directory = tmp_path / "server"
    directory.mkdir()
    return directory


def published(server_dir: Path, filename: str, content: bytes) -> str:
    path = server_dir / filename
    path.write_bytes(content)
    return path.as_uri()


def entry(
    filename: str, download: str, content: bytes, platforms: list[str] | None = None
) -> dict:
    file_entry = {
        "filename": filename,
        "size": len(content),
        "sha256": sha256(content),
        "download": download,
    }
    if platforms:
        file_entry["platforms"] = platforms
    return file_entry


# ----------------------------------------------------------------------
# ArchiveSource
# ----------------------------------------------------------------------


def test_matching_local_archive_is_used_without_download(archives_dir: Path) -> None:
    (archives_dir / "demo.zip").write_bytes(OLD_CONTENT)
    file_entry = entry("demo.zip", "file:///unreachable/demo.zip", OLD_CONTENT)

    archive = ArchiveSource(archives_dir, PLATFORM).process(file_entry)

    assert archive.apply_to(file_entry) == file_entry


def test_missing_archive_is_downloaded_and_hashed(archives_dir: Path, server_dir: Path) -> None:
    url = published(server_dir, "demo.zip", NEW_CONTENT)

    archive = ArchiveSource(archives_dir, PLATFORM).process(
        {"filename": "demo.zip", "download": url}
    )

    assert (archive.filename, archive.size, archive.sha256) == (
        "demo.zip",
        len(NEW_CONTENT),
        sha256(NEW_CONTENT),
    )
    assert (archives_dir / "demo.zip").read_bytes() == NEW_CONTENT


def test_divergent_archive_is_downloaded_again_and_previous_one_retired(
    archives_dir: Path, server_dir: Path
) -> None:
    (archives_dir / "demo.zip").write_bytes(OLD_CONTENT)
    url = published(server_dir, "demo.zip", NEW_CONTENT)
    file_entry = entry("demo.zip", url, NEW_CONTENT)

    archive = ArchiveSource(archives_dir, PLATFORM).process(file_entry)

    assert archive.sha256 == sha256(NEW_CONTENT)
    assert (archives_dir / "demo.zip").read_bytes() == NEW_CONTENT
    retired = archives_dir / "_old" / f"demo.{sha256(OLD_CONTENT)[:8]}.zip"
    assert retired.read_bytes() == OLD_CONTENT


def test_failed_download_leaves_divergent_archive_in_place(
    archives_dir: Path, server_dir: Path
) -> None:
    (archives_dir / "demo.zip").write_bytes(OLD_CONTENT)
    file_entry = entry("demo.zip", (server_dir / "missing.zip").as_uri(), NEW_CONTENT)

    with pytest.raises(ArchiveDownloadError):
        ArchiveSource(archives_dir, PLATFORM).process(file_entry)

    assert (archives_dir / "demo.zip").read_bytes() == OLD_CONTENT
    assert sorted(path.name for path in archives_dir.iterdir()) == ["demo.zip"]


def test_download_reports_its_bytes_before_the_archive_is_hashed(
    archives_dir: Path, server_dir: Path
) -> None:
    observer = RecordingSyncObserver()
    file_entry = {
        "filename": "demo.zip",
        "download": published(server_dir, "demo.zip", NEW_CONTENT),
    }

    ArchiveSource(archives_dir, PLATFORM).process(
        file_entry, progress=ModProgress(observer, "demo")
    )

    assert observer.events == [
        ("step", "demo", SyncStep.DOWNLOAD),
        ("progress", "demo", len(NEW_CONTENT), len(NEW_CONTENT)),
        ("step", "demo", SyncStep.HASH),
    ]


def test_local_archive_of_the_stored_size_reports_no_step(archives_dir: Path) -> None:
    (archives_dir / "demo.zip").write_bytes(OLD_CONTENT)
    observer = RecordingSyncObserver()

    ArchiveSource(archives_dir, PLATFORM).process(
        entry("demo.zip", DOWNLOAD_URL, OLD_CONTENT), progress=ModProgress(observer, "demo")
    )

    assert observer.events == []


def http_error(status: int, reason: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(DOWNLOAD_URL, status, reason, Message(), None)


class FlakyArchiveSource(ArchiveSource):
    """Archive source whose successive download attempts fail as scripted, then succeed."""

    def __init__(self, archives_dir: Path, failures: list[Exception]):
        super().__init__(archives_dir, PLATFORM)
        self.failures = failures
        self.attempts = 0

    def _fetch(self, url: str, target_path: Path, progress: Any) -> str | None:
        self.attempts += 1
        # Every attempt starts writing before failing, as a cut transfer does
        target_path.write_bytes(NEW_CONTENT[:3])
        if self.failures:
            raise self.failures.pop(0)
        target_path.write_bytes(NEW_CONTENT)
        return "demo.zip"


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(http_error(503, "Service Unavailable"), id="server overloaded"),
        pytest.param(http_error(429, "Too Many Requests"), id="rate limited"),
        pytest.param(urllib.error.URLError("timed out"), id="network"),
        pytest.param(ConnectionResetError("reset by peer"), id="connection cut"),
    ],
)
def test_transient_failure_is_retried_twice_before_succeeding(
    archives_dir: Path, failure: Exception
) -> None:
    source = FlakyArchiveSource(archives_dir, [failure, failure])

    archive = source.process({"filename": "demo.zip", "download": DOWNLOAD_URL})

    assert source.attempts == 3
    assert archive.sha256 == sha256(NEW_CONTENT)
    assert sorted(path.name for path in archives_dir.iterdir()) == ["demo.zip"]


def test_download_failing_after_its_retries_reports_the_last_answer(archives_dir: Path) -> None:
    source = FlakyArchiveSource(archives_dir, [http_error(503, "Service Unavailable")] * 3)

    with pytest.raises(ArchiveDownloadError) as failure:
        source.process({"filename": "demo.zip", "download": DOWNLOAD_URL})

    assert source.attempts == 3
    assert (failure.value.status, str(failure.value)) == (503, "HTTP 503 Service Unavailable")
    assert list(archives_dir.iterdir()) == []


@pytest.mark.parametrize(
    ("status", "reason"), [(404, "Not Found"), (410, "Gone"), (403, "Forbidden")]
)
def test_refused_download_is_final_and_leaves_no_partial_file(
    archives_dir: Path, status: int, reason: str
) -> None:
    (archives_dir / "demo.zip").write_bytes(OLD_CONTENT)
    source = FlakyArchiveSource(archives_dir, [http_error(status, reason)])
    file_entry = entry("demo.zip", DOWNLOAD_URL, NEW_CONTENT)

    with pytest.raises(ArchiveDownloadError) as failure:
        source.process(file_entry)

    assert source.attempts == 1
    assert (failure.value.status, str(failure.value)) == (status, f"HTTP {status} {reason}")
    assert sorted(path.name for path in archives_dir.iterdir()) == ["demo.zip"]
    assert (archives_dir / "demo.zip").read_bytes() == OLD_CONTENT


def test_local_archive_of_the_stored_size_is_trusted_without_hashing(
    archives_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (archives_dir / "demo.zip").write_bytes(OLD_CONTENT)
    file_entry = entry("demo.zip", DOWNLOAD_URL, OLD_CONTENT)
    source = FlakyArchiveSource(archives_dir, [])
    monkeypatch.setattr(
        source, "calculate_sha256", lambda path: pytest.fail(f"{path.name} hashed again")
    )

    archive = source.process(file_entry)

    assert archive.apply_to(file_entry) == file_entry
    assert source.attempts == 0


def test_missing_archive_already_described_is_not_downloaded(archives_dir: Path) -> None:
    source = FlakyArchiveSource(archives_dir, [])

    archive = source.process(entry("demo.zip", DOWNLOAD_URL, NEW_CONTENT))

    assert archive is None
    assert source.attempts == 0
    assert list(archives_dir.iterdir()) == []


def test_refresh_downloads_a_local_archive_of_the_stored_size(archives_dir: Path) -> None:
    (archives_dir / "demo.zip").write_bytes(NEW_CONTENT)
    source = FlakyArchiveSource(archives_dir, [])

    archive = source.process(entry("demo.zip", DOWNLOAD_URL, NEW_CONTENT), refresh=True)

    assert source.attempts == 1
    assert archive.sha256 == sha256(NEW_CONTENT)


@pytest.mark.parametrize(
    ("platforms", "applies"),
    [
        (None, True),
        ([], True),
        (["windows"], True),
        (["linux", "windows"], True),
        (["macos"], False),
    ],
)
def test_only_entries_of_the_machine_platform_are_processed(
    archives_dir: Path, platforms: list[str] | None, applies: bool
) -> None:
    file_entry = {"filename": "demo.zip", "platforms": platforms}

    assert ArchiveSource(archives_dir, PLATFORM).applies_to_platform(file_entry) is applies


# ----------------------------------------------------------------------
# Orchestrator
# ----------------------------------------------------------------------


@pytest.fixture
def definitions_dir(tmp_path: Path, offline_lcc: type[OfflineLCCSource]) -> Path:
    directory = tmp_path / "mods"
    directory.mkdir()
    return directory


def test_sync_updates_machine_archive_and_keeps_other_platforms(
    definitions_dir: Path, archives_dir: Path, server_dir: Path
) -> None:
    (archives_dir / "win-demo.zip").write_bytes(OLD_CONTENT)
    linux = entry("lin-demo.zip", "https://example.org/lin-demo.zip", b"linux", ["linux"])
    windows = entry(
        "win-demo.zip",
        published(server_dir, "win-demo.zip", NEW_CONTENT),
        NEW_CONTENT,
        ["windows"],
    )
    windows["sha256"] = "stale-hash"
    definition_path = definitions_dir / "demo.json"
    definition_path.write_text(
        json.dumps({"tp2": "demo", "games": ["bg2ee"], "files": [linux, windows]}),
        encoding="utf-8",
    )
    config = SyncConfig(
        definitions_dir=definitions_dir,
        archives_dir=archives_dir,
        mod_filter=ModFilter(),
    )

    orchestrator = ModSyncOrchestrator(config)
    orchestrator.archive_source = ArchiveSource(archives_dir, PLATFORM)

    stats = orchestrator.run()

    assert [result.status for result in stats.results] == [SyncStatus.UPDATED]
    files = json.loads(definition_path.read_text(encoding="utf-8"))["files"]
    assert files == [
        linux,
        {**windows, "size": len(NEW_CONTENT), "sha256": sha256(NEW_CONTENT)},
    ]
    assert (archives_dir / "_old" / f"win-demo.{sha256(OLD_CONTENT)[:8]}.zip").exists()


def synchronize_files(
    definitions_dir: Path, archive_source: ArchiveSource, files: list[dict]
) -> tuple[ModSyncResult, dict]:
    """Synchronize the demo mod stored with `files`; return its result and its definition."""
    definition_path = definitions_dir / "demo.json"
    definition = {"tp2": "demo", "games": ["bg2ee"], "files": files}
    definition_path.write_text(json.dumps(definition), encoding="utf-8")
    config = SyncConfig(
        definitions_dir=definitions_dir,
        archives_dir=archive_source.archives_dir,
    )
    orchestrator = ModSyncOrchestrator(config)
    orchestrator.archive_source = archive_source

    [result] = orchestrator.run().results
    return result, json.loads(definition_path.read_text(encoding="utf-8"))


def test_dead_link_of_an_undescribed_archive_leaves_the_definition_unchanged(
    definitions_dir: Path, archives_dir: Path
) -> None:
    files = [{"filename": "demo.zip", "download": DOWNLOAD_URL}]
    source = FlakyArchiveSource(archives_dir, [http_error(404, "Not Found")])

    result, definition = synchronize_files(definitions_dir, source, files)

    assert result.status is SyncStatus.ERROR
    assert result.message == "Archive demo.zip not obtained: HTTP 404 Not Found"
    assert (result.reason, result.reason_arguments, result.detail) == (
        SyncReason.ARCHIVE_NOT_OBTAINED,
        {"archive": "demo.zip"},
        "HTTP 404 Not Found",
    )
    assert definition["files"] == files


def test_undescribed_archive_is_described_from_its_local_copy(
    definitions_dir: Path, archives_dir: Path
) -> None:
    (archives_dir / "demo.zip").write_bytes(OLD_CONTENT)
    source = FlakyArchiveSource(archives_dir, [])

    result, definition = synchronize_files(
        definitions_dir, source, [{"filename": "demo.zip", "download": DOWNLOAD_URL}]
    )

    assert result.status is SyncStatus.UPDATED
    assert source.attempts == 0
    assert definition["files"] == [entry("demo.zip", DOWNLOAD_URL, OLD_CONTENT)]


def test_described_archive_missing_locally_is_not_downloaded(
    definitions_dir: Path, archives_dir: Path
) -> None:
    files = [entry("demo.zip", DOWNLOAD_URL, NEW_CONTENT)]
    source = FlakyArchiveSource(archives_dir, [])

    result, definition = synchronize_files(definitions_dir, source, files)

    assert result.status is not SyncStatus.ERROR
    assert source.attempts == 0
    assert definition["files"] == files


class _ServedHeaders:
    def __init__(self, content_disposition: str) -> None:
        self.headers = {"Content-Disposition": content_disposition}
        self.url = "https://downloads.weaselmods.net/download/isnf/?wpdmdl=77"


@pytest.mark.parametrize(
    ("content_disposition", "filename"),
    [
        (
            'attachment;filename="I Shall Never Forget v6.5.3.zip"',
            "I Shall Never Forget v6.5.3.zip",
        ),
        ('attachment;filename="Varshoon-v8.4.zip"', "Varshoon-v8.4.zip"),
        ("attachment; filename=demo.zip", "demo.zip"),
        ("attachment; filename*=UTF-8''Weasels%21%20v3.4.zip", "Weasels! v3.4.zip"),
    ],
)
def test_served_filename_is_read_whole(content_disposition: str, filename: str) -> None:
    served = _ServedHeaders(content_disposition)

    assert ArchiveSource.extract_filename_from_headers(served) == filename
