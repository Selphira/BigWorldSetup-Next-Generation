"""L8: the GitHub quota tells the requests left and a rejected token apart."""

from email.message import Message
import io
import json
import urllib.error
import urllib.request

import pytest

from util.mod_sync.processors.github_processor import (
    GitHubProcessor,
    GitHubQuota,
    GitHubUnavailableError,
)


def answer_with(monkeypatch: pytest.MonkeyPatch, body: dict | None, status: int = 200) -> None:
    """GitHub answers every request with this body, or with an HTTP error status."""

    def urlopen(request: urllib.request.Request, timeout: float) -> io.BytesIO:
        if status != 200:
            raise urllib.error.HTTPError(request.full_url, status, "error", Message(), None)
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


def test_quota_tells_the_requests_left_with_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    answer_with(monkeypatch, {"resources": {"core": {"remaining": 4812, "limit": 5000}}})

    assert GitHubProcessor("ghp_token").quota() == GitHubQuota(4812, 5000, authenticated=True)


def test_rejected_token_is_told_apart_from_an_unreachable_github(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer_with(monkeypatch, None, status=401)

    with pytest.raises(GitHubUnavailableError) as raised:
        GitHubProcessor("ghp_wrong").quota()

    assert raised.value.token_rejected
