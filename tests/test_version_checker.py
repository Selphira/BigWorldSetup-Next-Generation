"""Application update detection: release ordering and unreadable versions."""

from pathlib import Path

import pytest
import requests

from core import VersionChecker as VersionChecker_module
from core.VersionChecker import compare_versions, find_newer_release


@pytest.mark.parametrize(
    ("older", "newer"),
    [
        ("1.0.0-beta", "1.0.0"),
        ("1.0.0", "1.0.1-alpha"),
        ("1.0.1-alpha", "1.0.1"),
        ("1.0-alpha", "1.0-beta"),
        ("1.0-beta", "1.0-rc1"),
        ("0.9.11-beta2", "0.9.11-BETA10"),
        ("1.0-dev", "1.0-alpha"),
        ("0.9.11", "0.10.0"),
    ],
)
def test_release_ordering(older: str, newer: str) -> None:
    assert compare_versions(newer, older) > 0
    assert compare_versions(older, newer) < 0


def test_trailing_zeros_are_the_same_release() -> None:
    assert compare_versions("1.0.0", "1") == 0
    assert compare_versions("1", "1.0.0") == 0


@pytest.mark.parametrize("unreadable", ["", "x.y", "1..0", None])
def test_unreadable_version_cannot_be_ordered(unreadable: str | None) -> None:
    assert compare_versions(unreadable, "1.0.0") is None
    assert compare_versions("1.0.0", unreadable) is None


# ============================================================================
# Last known release kept when GitHub cannot be reached
# ============================================================================


class FakeResponse:
    """GitHub answer with a status code and a JSON body (or an undecodable one)."""

    def __init__(self, payload: object = None, status: int = 200) -> None:
        self._payload = payload
        self._status = status

    def raise_for_status(self) -> None:
        if self._status >= 400:
            raise requests.HTTPError(f"{self._status} error")

    def json(self) -> object:
        if self._payload is None:
            raise requests.JSONDecodeError("Expecting value", "", 0)
        return self._payload


def release(tag: str) -> dict[str, str]:
    return {
        "tag_name": f"v{tag}",
        "html_url": f"https://example.invalid/releases/{tag}",
        "published_at": "2026-11-01T00:00:00Z",
    }


@pytest.fixture
def cache_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Cache of the last release, with an application older than every release used."""
    cache = tmp_path / "last_update_check.json"
    monkeypatch.setattr(VersionChecker_module, "APP_UPDATE_CHECK_FILE", cache)
    monkeypatch.setattr(VersionChecker_module, "APP_VERSION", "0.1.0")
    return cache


def answer_with(monkeypatch: pytest.MonkeyPatch, outcome: object) -> None:
    """Make every GitHub request return the response, or raise the exception, given."""

    def fake_get(*_args, **_kwargs) -> FakeResponse:
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(VersionChecker_module.requests, "get", fake_get)


@pytest.mark.parametrize(
    "failure",
    [
        requests.ConnectionError("offline"),
        requests.Timeout("too slow"),
        FakeResponse(status=403),
        FakeResponse(payload=None),
        FakeResponse(payload={"html_url": "x"}),
        FakeResponse(payload=["not", "an", "object"]),
        FakeResponse(payload={**release("1.0.0"), "tag_name": None}),
    ],
    ids=[
        "offline",
        "timeout",
        "rate-limited",
        "not-json",
        "no-tag",
        "not-an-object",
        "null-tag",
    ],
)
def test_failed_check_returns_and_keeps_the_last_known_release(
    monkeypatch: pytest.MonkeyPatch, cache_file: Path, failure: object
) -> None:
    answer_with(monkeypatch, FakeResponse(release("1.0.0")))
    assert find_newer_release().version == "1.0.0"
    cache_before = cache_file.read_bytes()

    answer_with(monkeypatch, failure)
    cached = find_newer_release()

    assert cached.version == "1.0.0"
    assert cached.release_url == release("1.0.0")["html_url"]
    assert cache_file.read_bytes() == cache_before


def test_failed_first_check_reports_nothing_and_writes_no_cache(
    monkeypatch: pytest.MonkeyPatch, cache_file: Path
) -> None:
    answer_with(monkeypatch, requests.ConnectionError("offline"))
    assert find_newer_release() is None
    assert not cache_file.exists()


def test_successful_check_replaces_the_cached_release(
    monkeypatch: pytest.MonkeyPatch, cache_file: Path
) -> None:
    answer_with(monkeypatch, FakeResponse(release("1.0.0")))
    find_newer_release()
    answer_with(monkeypatch, FakeResponse(release("1.1.0")))
    find_newer_release()

    answer_with(monkeypatch, requests.ConnectionError("offline"))
    assert find_newer_release().version == "1.1.0"


def test_release_not_newer_than_the_running_version_is_not_reported(
    monkeypatch: pytest.MonkeyPatch, cache_file: Path
) -> None:
    monkeypatch.setattr(VersionChecker_module, "APP_VERSION", "1.0.0")
    answer_with(monkeypatch, FakeResponse(release("1.0.0")))
    assert find_newer_release() is None
    assert cache_file.exists()


def test_cached_release_is_compared_to_the_running_version(
    monkeypatch: pytest.MonkeyPatch, cache_file: Path
) -> None:
    answer_with(monkeypatch, FakeResponse(release("1.0.0")))
    assert find_newer_release() is not None

    monkeypatch.setattr(VersionChecker_module, "APP_VERSION", "1.0.0")
    answer_with(monkeypatch, requests.ConnectionError("offline"))
    assert find_newer_release() is None


def test_cache_written_by_an_earlier_build_is_still_read(
    monkeypatch: pytest.MonkeyPatch, cache_file: Path
) -> None:
    cache_file.write_text(
        '{"last_check": 1.0, "version_info": {"version": "1.0.0", '
        '"release_url": "https://example.invalid/releases/1.0.0", '
        '"published_at": "2026-11-01T00:00:00Z", "is_newer": false}}',
        encoding="utf-8",
    )
    answer_with(monkeypatch, requests.ConnectionError("offline"))
    assert find_newer_release().version == "1.0.0"
