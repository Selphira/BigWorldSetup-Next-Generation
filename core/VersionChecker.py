"""
Detect a newer release of the application on GitHub, and order versions.

The last release fetched is cached, to answer when GitHub cannot.
"""

from dataclasses import dataclass
import logging
import re

import requests

from constants import APP_UPDATE_CHECK_FILE, APP_VERSION, DOWNLOAD_TIMEOUT_SECONDS
from core.atomic_io import read_json, write_json_atomic

# Pre-release suffix ranks in version comparison; unknown suffixes rank 0
VERSION_SUFFIX_PRIORITY = {"alpha": 1, "beta": 2, "rc": 3}
VERSION_RELEASE_PRIORITY = 4

# Repository whose releases announce a new version of the application
GITHUB_REPO_OWNER = "selphira"
GITHUB_REPO_NAME = "BigWorldSetup-Next-Generation"
GITHUB_API_BASE = "https://api.github.com"


logger = logging.getLogger(__name__)

_SUFFIX_PATTERN = re.compile(r"([a-z]+)(\d+)?")


def _version_key(version: str) -> tuple[tuple[int, ...], int, int]:
    """
    Build a sort key (numbers, suffix priority, suffix number) for "X.Y.Z[-suffixN]".

    Trailing zeros are dropped so that 1.0 and 1.0.0 compare equal.
    A suffix without a letter prefix ranks as a release, like the original parser.
    """
    numbers_part, _, suffix = version.partition("-")
    numbers = [int(part) for part in numbers_part.split(".")]
    while numbers and numbers[-1] == 0:
        numbers.pop()

    match = _SUFFIX_PATTERN.match(suffix.lower())
    if not match:
        return tuple(numbers), VERSION_RELEASE_PRIORITY, 0

    priority = VERSION_SUFFIX_PRIORITY.get(match.group(1), 0)
    return tuple(numbers), priority, int(match.group(2) or 0)


def compare_versions(first: str, second: str) -> int | None:
    """Order two "X.Y.Z[-suffixN]" versions.

    Returns:
        A negative number if first is older, zero if equal, a positive one if
        newer; None when either cannot be ordered
    """
    try:
        first_key, second_key = _version_key(first), _version_key(second)
    except (ValueError, AttributeError):
        return None
    return (first_key > second_key) - (first_key < second_key)


@dataclass(frozen=True)
class AppRelease:
    """Release of the application published on GitHub."""

    version: str
    release_url: str


class _ReleaseCheckFailed(Exception):
    """GitHub could not tell which release is the latest one."""


def find_newer_release() -> AppRelease | None:
    """
    Find a release on GitHub newer than the running application.

    A failed check falls back to the last known release without
    overwriting it, so that an outage does not erase what was learnt. The
    cached release is compared again to the running version: the cache may
    have been written by an older build of the application.

    Returns:
        The latest release if newer, None otherwise or if none was ever fetched
    """
    try:
        latest = _fetch_latest_release()
    except _ReleaseCheckFailed as e:
        logger.warning(f"Failed to check for updates: {e}")
        latest = _read_cached_release()
    else:
        _cache_release(latest)

    if latest is None:
        return None

    order = compare_versions(latest.version, APP_VERSION)
    if order is None:
        logger.warning(f"Failed to compare versions: {latest.version} vs {APP_VERSION}")
    return latest if order is not None and order > 0 else None


def _fetch_latest_release() -> AppRelease:
    """
    Fetch latest release info from GitHub API.

    Raises:
        _ReleaseCheckFailed: If GitHub cannot be reached or its answer is unusable
    """
    url = f"{GITHUB_API_BASE}/repos/{GITHUB_REPO_OWNER}/{GITHUB_REPO_NAME}/releases/latest"

    try:
        response = requests.get(
            url,
            timeout=DOWNLOAD_TIMEOUT_SECONDS,
            headers={"Accept": "application/vnd.github.v3+json"},
        )
        response.raise_for_status()
        data = response.json()
    except (requests.RequestException, ValueError) as e:
        raise _ReleaseCheckFailed(f"GitHub API request failed: {e}") from e

    try:
        latest = AppRelease(version=data["tag_name"].lstrip("v"), release_url=data["html_url"])
    except (KeyError, TypeError, AttributeError) as e:
        raise _ReleaseCheckFailed(f"Unexpected GitHub response: {e!r}") from e

    logger.info(f"Latest version: {latest.version}, Current: {APP_VERSION}")
    return latest


def _cache_release(release: AppRelease) -> None:
    """Remember the latest release, for the checks GitHub cannot answer."""
    try:
        write_json_atomic(
            APP_UPDATE_CHECK_FILE,
            {"version_info": {"version": release.version, "release_url": release.release_url}},
        )
    except Exception as e:
        logger.warning(f"Failed to update version cache: {e}")


def _read_cached_release() -> AppRelease | None:
    """Return the last release fetched, None if there is none or it is unreadable."""
    try:
        info = read_json(APP_UPDATE_CHECK_FILE).get("version_info")
        if info:
            return AppRelease(version=info["version"], release_url=info["release_url"])
    except FileNotFoundError:
        return None
    except Exception as e:
        logger.warning(f"Failed to read cached version info: {e}")

    return None
