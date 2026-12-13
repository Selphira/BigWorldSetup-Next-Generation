"""Sorting of the uncategorized links LCC lists for a mod."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
from pathlib import PurePosixPath
import re
from typing import Any
from urllib.parse import unquote, urlparse

# A link whose path ends with one of these is an archive to download, not a page
ARCHIVE_EXTENSIONS = (".7z", ".rar", ".zip", ".exe", ".gz", ".tgz")

GITHUB_HOST = "github.com"
GITHUB_RAW_HOST = "raw.githubusercontent.com"

# Hosts preferred for the archive of a mod listed on several mirrors, best first;
# any other host comes after them
PREFERRED_ARCHIVE_HOSTS = (GITHUB_HOST, GITHUB_RAW_HOST, "iegmc.com", "mediafire.com")

# Pages presenting a mod, by group of preference for its homepage.
MOD_PAGE_PATTERNS: tuple[tuple[str, ...], ...] = (
    (r"gibberlings3\.net/files/file/",),
    (
        r"pocketplane\.net/[^/]+",
        r"downloads\.weaselmods\.net/download/[^/]+",
        r"[\w-]+\.github\.io/[^/]+",
        r"[\w-]+\.baldursgateworld\.fr/[^/]+",
        r"usoutpost31\.com/[^/]+",
        r"smolderingmodsbar\.com/[^/]+",
        r"skitias-stories\.com/mods-view\.php",
        r"arcanecoast\.ru/mod/",
        r"blackwyrmlair\.net/mods/",
    ),
    (r"nexusmods\.com/[^/]+/mods/\d+",),
    (
        r"moddb\.com/(mods|games/[^/]+/addons)/",
        r"[\w-]+\.itch\.io/[^/]+",
        r"sigil\.cz/download-modifikace/",
        r"mod\.3dmgame\.com/mod/\d+",
    ),
)
_MOD_PAGE_REGEXES = tuple(
    tuple(re.compile(pattern) for pattern in group) for group in MOD_PAGE_PATTERNS
)


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LccUrls:
    """Links of a mod sorted into its homepage, its forums and its archive.

    A GitHub repository is the homepage, and its publication provides the
    files. Without one, an archive link is downloaded as is: a single one is
    kept, the others being mirrors. Failing a repository, the homepage is the
    best page presenting the mod, by MOD_PAGE_PATTERNS.

    Attributes:
        homepage: Page of the GitHub repository of the mod, or else the page presenting it, if any
        forums: Every other page, without duplicates
        archive: Link of the archive to download as is, without repository
        ignored_archives: Archive links not kept
    """

    homepage: str | None = None
    forums: list[str] = field(default_factory=list)
    archive: str | None = None
    ignored_archives: list[str] = field(default_factory=list)

    @classmethod
    def sort(cls, urls: list[str]) -> LccUrls:
        """Sort the links of a mod, in the order LCC lists them."""
        archives = [url for url in urls if _is_archive(url)]
        pages = _unique_pages([url for url in urls if url not in archives])
        repository = next((url for url in pages if _host(url) == GITHUB_HOST), None)

        # A repository publishes its own files: the archive links are older mirrors
        if repository or not archives:
            archive = None
            ignored_archives = archives
        else:
            archive = min(archives, key=_host_rank)
            ignored_archives = [url for url in archives if url != archive]

        homepage = (
            repository or (archive and _repository_page(archive)) or _best_mod_page(pages)
        )
        return cls(
            homepage=homepage,
            forums=[url for url in pages if url != homepage],
            archive=archive,
            ignored_archives=ignored_archives,
        )

    def log_ignored_archives(self, tp2_name: str) -> None:
        """Report the archive links not kept for a mod."""
        if not self.ignored_archives:
            return
        if self.archive:
            logger.warning(
                f"LCC lists several archives for {tp2_name}: {self.archive} kept, "
                f"ignored {', '.join(self.ignored_archives)}"
            )
        else:
            logger.info(
                f"Archive links of {tp2_name} ignored for its repository {self.homepage}: "
                f"{', '.join(self.ignored_archives)}"
            )

    @property
    def archives(self) -> list[str]:
        """Every archive link of the mod, the one kept first."""
        return [*([self.archive] if self.archive else []), *self.ignored_archives]

    def file_entries(self) -> list[dict[str, Any]]:
        """Return the file entry of the archive downloaded as is, if any."""
        if self.archive is None:
            return []
        return [archive_file_entry(self.archive)]


def archive_file_entry(url: str) -> dict[str, Any]:
    """Return the file entry of an archive to download as is, named after its link.

    The download names it after the server's answer, when it gives a name.
    """
    filename = unquote(PurePosixPath(urlparse(url).path).name)
    return {"filename": filename, "download": url}


def _host(url: str) -> str:
    try:
        host = urlparse(url).netloc.lower()
    except ValueError:
        return ""
    return host.removeprefix("www.")


def _is_archive(url: str) -> bool:
    try:
        path = urlparse(url).path.lower()
    except ValueError:
        return False
    return path.endswith(ARCHIVE_EXTENSIONS)


def _unique_pages(pages: list[str]) -> list[str]:
    """Drop the pages already listed, give or take the scheme, "www." or a final slash."""
    unique: dict[str, str] = {}
    for url in pages:
        unique.setdefault(_page_key(url), url)
    return list(unique.values())


def _page_key(url: str) -> str:
    """Return the host and path of a page, in lower case, with its query."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return url
    key = f"{_host(url)}{parsed.path.rstrip('/')}".lower()
    return f"{key}?{parsed.query}" if parsed.query else key


def _best_mod_page(pages: list[str]) -> str | None:
    """Return the page presenting the mod from the best group, the first listed in it."""
    ranked = [(rank, url) for url in pages if (rank := _mod_page_rank(url)) is not None]
    return min(ranked, key=lambda ranked_page: ranked_page[0])[1] if ranked else None


def _mod_page_rank(url: str) -> int | None:
    """Return the group of MOD_PAGE_PATTERNS matching a page, if it presents a mod."""
    location = _page_key(url)
    return next(
        (
            rank
            for rank, regexes in enumerate(_MOD_PAGE_REGEXES)
            if any(regex.match(location) for regex in regexes)
        ),
        None,
    )


def _host_rank(url: str) -> int:
    """Rank of the host of an archive in the order of preference (lower is better)."""
    host = _host(url)
    return next(
        (
            rank
            for rank, preferred in enumerate(PREFERRED_ARCHIVE_HOSTS)
            if host == preferred or host.endswith(f".{preferred}")
        ),
        len(PREFERRED_ARCHIVE_HOSTS),
    )


def _repository_page(archive: str) -> str | None:
    """Return the page of the GitHub repository hosting an archive, if any."""
    if _host(archive) not in (GITHUB_HOST, GITHUB_RAW_HOST):
        return None
    segments = [segment for segment in urlparse(archive).path.split("/") if segment]
    if len(segments) < 2:
        return None
    owner, repo = segments[:2]
    return f"https://{GITHUB_HOST}/{owner}/{repo}"
