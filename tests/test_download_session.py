"""Archives of the selection verified and downloaded by the session, without any page."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from core.ArchiveStatus import ArchiveStatus
from core.DownloadSession import DownloadSession, ProgressPhase
from core.StateManager import StateManager
from tests.conftest import CONTENT_V1, ModCatalogue, archive_mod, services_for


@pytest.fixture
def session(state_manager: StateManager, downloads: Path) -> DownloadSession:
    """Session over the single archive demo.zip, not downloaded yet."""
    catalogue = ModCatalogue([archive_mod()])
    state_manager.set_selected_components(["demo:0"])
    session = services_for(state_manager, downloads.parent, mods=catalogue).downloads
    session.load(downloads)
    return session


def test_archives_on_disk_are_verified_before_any_download(
    qtbot: QtBot, session: DownloadSession, downloads: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (downloads / "demo.zip").write_bytes(CONTENT_V1)
    session.load(downloads)
    assert session.status("demo") is ArchiveStatus.UNKNOWN
    progress = []
    session.progress_started.connect(lambda total, phase: progress.append((total, phase)))
    queued = []
    monkeypatch.setattr(session.downloads, "add_to_queue", queued.append)

    session.download_all_missing()
    qtbot.waitUntil(lambda: not session.is_busy)

    assert session.status("demo") is ArchiveStatus.VALID
    assert progress == [(1, ProgressPhase.VERIFYING)]
    assert not queued
    assert session.is_accepted(ignore_warnings=False, ignore_errors=False)


def test_missing_archive_is_queued_for_download(
    session: DownloadSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session.downloads, "MAX_CONCURRENT_DOWNLOADS", 0)
    assert session.status("demo") is ArchiveStatus.MISSING
    progress = []
    session.progress_started.connect(lambda total, phase: progress.append((total, phase)))

    session.download_all_missing()

    assert session.is_downloading
    assert session.downloads.is_queued("demo")
    assert progress == [(1, ProgressPhase.DOWNLOADING)]
    assert not session.is_accepted(ignore_warnings=True, ignore_errors=True)

    session.cancel_download("demo")
    assert not session.is_downloading
    assert not session.downloads.is_queued("demo")


def test_failed_download_keeps_its_reason(session: DownloadSession) -> None:
    changed = []
    session.status_changed.connect(changed.append)

    session.downloads.download_error.emit("demo", "connection lost")

    assert session.status("demo") is ArchiveStatus.ERROR
    assert session.messages["demo"] == "connection lost"
    assert changed == ["demo"]
    assert not session.is_verifying
    assert session.can_start_download("demo")


def test_manual_archive_differing_from_the_catalogue_waits_for_a_review(
    qtbot: QtBot, session: DownloadSession, tmp_path: Path
) -> None:
    custom = tmp_path / "Demo custom.zip"
    custom.write_bytes(b"another archive")
    reviews = []
    session.manual_review_needed.connect(
        lambda mod, resolution: reviews.append((mod, resolution))
    )

    session.associate_manual("demo", custom)
    qtbot.waitUntil(lambda: not session.is_verifying)

    [(mod, resolution)] = reviews
    assert session.status("demo") is ArchiveStatus.VERIFYING

    session.accept_mismatch(mod, resolution.record)

    assert session.status("demo") is ArchiveStatus.MISMATCH_ACCEPTED
    assert session.manual_path("demo") == custom


def test_refused_manual_archive_leaves_the_previous_proof(
    qtbot: QtBot, session: DownloadSession, tmp_path: Path
) -> None:
    custom = tmp_path / "Demo custom.zip"
    custom.write_bytes(b"another archive")
    reviews = []
    session.manual_review_needed.connect(lambda mod, resolution: reviews.append(mod))

    session.associate_manual("demo", custom)
    qtbot.waitUntil(lambda: not session.is_verifying)
    session.resolve_again(reviews[0])

    assert session.status("demo") is ArchiveStatus.MISSING
    assert session.manual_path("demo") is None


def test_shutdown_starts_no_download_after_the_verification(
    qtbot: QtBot, session: DownloadSession, downloads: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (downloads / "demo.zip").write_bytes(b"corrupted")
    session.load(downloads)
    queued = []
    monkeypatch.setattr(session.downloads, "add_to_queue", queued.append)

    session.download_all_missing()
    session.shutdown()
    qtbot.waitUntil(lambda: not session.is_verifying)

    assert not queued
    assert not session.is_downloading


def test_cancelling_every_queued_download_ends_the_run(
    session: DownloadSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session.downloads, "MAX_CONCURRENT_DOWNLOADS", 0)
    session.download_all_missing()
    assert session.is_downloading

    session.cancel_all()

    assert not session.is_downloading
    assert not session.downloads.is_queued("demo")
    assert session.can_start_download("demo")


def test_archives_are_counted_by_what_the_user_has_to_do(session: DownloadSession) -> None:
    session.statuses["demo"] = ArchiveStatus.INVALID_HASH

    assert session.category("demo") == "invalid"
    assert session.category_counts() == {"invalid": 1}

    session.statuses["demo"] = ArchiveStatus.MISMATCH_ACCEPTED
    assert session.category("demo") == "valid"
