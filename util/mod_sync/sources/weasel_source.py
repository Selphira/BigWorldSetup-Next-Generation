"""Publication of a Weasel Mods package, as source check and definition file entry.

The package page announces the version; its archive is always served from the
same link (``…/download/<slug>/?wpdmdl=N``), whose ``wpdmdl`` identifies the
package, not a revision. A new version therefore comes with an unchanged
link: the archive has to be downloaded again even if the local one still
matches the stored hash. The archive has no HTTP validator, so a HEAD request
only gives two hints (served name and size) of a silent replacement.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import re
from typing import Any
import urllib.error
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit
import urllib.request

from core.VersionChecker import compare_versions
from util.mod_sync.models.source_check import (
    Acquisition,
    AnnouncedVersion,
    CandidateFile,
    Certainty,
    ChangeEvidence,
    ConsultationOutcome,
    EvidenceKind,
    SourceCheck,
    SourceIdentity,
    SourceProvider,
    UpdateFinding,
)
from util.mod_sync.sources.archive_source import ArchiveSource
from util.mod_sync.sources.wpdm_package_page import WpdmPackagePage

# Delay allowed for a package page and for the HEAD request on its archive
MOD_SYNC_WEASEL_TIMEOUT_SECONDS = 30


logger = logging.getLogger(__name__)

# Stored archive link of a package, and the page it is published on
DOWNLOAD_LINK_PATTERN = re.compile(
    r"https://downloads\.weaselmods\.net/download/(?P<slug>[^/?#]+)/\?wpdmdl=(?P<package>\d+)"
)
PAGE_LINK_PATTERN = re.compile(
    r"https://downloads\.weaselmods\.net/download/(?P<slug>[^/?#]+)/?"
)
PAGE_URL_FORMAT = "https://downloads.weaselmods.net/download/{slug}/"
PACKAGE_PARAMETER = "wpdmdl"
VERSION_ORIGIN = "weasel:packageinfo"
VERSION_PREFIX_PATTERN = re.compile(r"^[vV]\s*")
HTML_CONTENT_TYPE = "text/html"


class WeaselUnavailableError(Exception):
    """The package page could not be read, or announces no usable publication."""


def normalized_version(label: str) -> str:
    """Return a version stripped of its usual "v" prefix, for comparison only."""
    return VERSION_PREFIX_PATTERN.sub("", label.strip())


@dataclass(frozen=True, slots=True)
class WeaselPublication:
    """Publication a package page announces, with what its archive link serves.

    Attributes:
        page_url: Canonical package page
        version: Version as displayed by the page
        download_url: Stable archive link, without the per-page ``refresh`` token
        package_id: ``wpdmdl`` package identity
        served_filename: Archive name announced by the server (Content-Disposition)
        served_size: Archive size announced by the server (Content-Length)
        last_updated: Update date displayed by the page, a hint only
    """

    page_url: str
    version: str
    download_url: str
    package_id: str
    served_filename: str | None = None
    served_size: int | None = None
    last_updated: str | None = None

    def describe(
        self,
        identity: SourceIdentity,
        stored_definition: dict[str, Any] | None,
        applied_version: str | None,
    ) -> SourceCheck:
        """Return the check this publication establishes against the applied one.

        Only the version proves a new publication. A served archive whose
        name, size or link differs from the stored one leaves the finding
        undetermined: the archive is downloaded again so that its hash decides.

        Args:
            identity: Identity of the package page
            stored_definition: Stored definition, describing the applied archive
            applied_version: Version last applied from this page, else the stored one
        """
        stored_entry = self._stored_entry(stored_definition)
        version_evidence = ChangeEvidence(
            EvidenceKind.VERSION,
            Certainty.CONCLUSIVE,
            normalized_version(self.version),
            normalized_version(applied_version) if applied_version else None,
        )
        hints = self._archive_hints(stored_entry)
        candidate = CandidateFile(
            filename=self.served_filename,
            download_url=self.download_url,
            file_id=self.package_id,
            size=self.served_size,
        )

        if version_evidence.shows_change:
            finding = UpdateFinding.NEW_PUBLICATION
            explanation = self._version_change(applied_version)
        elif self._archive_differs(stored_entry, hints):
            finding = UpdateFinding.UNDETERMINED
            explanation = (
                f"version {self.version} unchanged, but the served archive differs "
                "from the stored one: downloaded again to compare its content"
            )
        else:
            finding = UpdateFinding.UNCHANGED
            explanation = f"version {self.version} unchanged"

        return SourceCheck(
            identity=identity,
            outcome=ConsultationOutcome.SUCCEEDED,
            finding=finding,
            acquisition=Acquisition.AUTOMATIC,
            explanation=explanation,
            version=AnnouncedVersion(self.version, VERSION_ORIGIN),
            publication_id=self.package_id,
            candidates=(candidate,),
            selected=candidate,
            evidence=(version_evidence, *hints),
        )

    def file_entries(self, stored_definition: dict[str, Any] | None) -> list[dict[str, Any]]:
        """Return the entry of the archive to download, without size or hash.

        The served name is preferred: the naming of the archives changes from
        one publication to the next, so it is never rebuilt from the version.
        Without size, the entry is only kept once its archive is downloaded.
        """
        stored_entry = self._stored_entry(stored_definition) or {}
        entry: dict[str, Any] = {
            "filename": self.served_filename or stored_entry.get("filename"),
            "download": self.download_url,
        }
        if platforms := stored_entry.get("platforms"):
            entry["platforms"] = platforms
        return [entry]

    def _stored_entry(self, stored_definition: dict[str, Any] | None) -> dict[str, Any] | None:
        """Return the stored file entry of this package, if any."""
        files = (stored_definition or {}).get("files")
        if not isinstance(files, list):
            return None
        return next(
            (
                entry
                for entry in files
                if isinstance(entry, dict)
                and WeaselSource.page_of_link(entry.get("download")) == self.page_url
            ),
            None,
        )

    def _archive_differs(
        self, stored_entry: dict[str, Any] | None, hints: tuple[ChangeEvidence, ...]
    ) -> bool:
        """Tell whether the stored archive cannot be trusted to be the one now served."""
        if stored_entry is None or stored_entry.get("download") != self.download_url:
            return True
        return any(hint.applied is not None and hint.shows_change for hint in hints)

    def _archive_hints(self, stored_entry: dict[str, Any] | None) -> tuple[ChangeEvidence, ...]:
        stored = stored_entry or {}
        hints = []
        if self.served_filename:
            stored_filename = stored.get("filename")
            hints.append(
                ChangeEvidence(
                    EvidenceKind.FILENAME,
                    Certainty.HINT,
                    unquote(self.served_filename),
                    unquote(stored_filename) if stored_filename else None,
                )
            )
        if self.served_size is not None:
            stored_size = stored.get("size")
            hints.append(
                ChangeEvidence(
                    EvidenceKind.SIZE,
                    Certainty.HINT,
                    str(self.served_size),
                    str(stored_size) if stored_size is not None else None,
                )
            )
        return tuple(hints)

    def _version_change(self, applied_version: str | None) -> str:
        if not applied_version:
            return f"version {self.version} published, none applied yet"

        order = compare_versions(
            normalized_version(self.version), normalized_version(applied_version)
        )
        if order is not None and order > 0:
            return f"new version {self.version} (applied: {applied_version})"
        if order is not None and order < 0:
            return f"version {self.version} older than applied {applied_version}: to confirm"
        return f"version {self.version} differs from applied {applied_version}: to confirm"


class WeaselSource:
    """Read the publication of a Weasel Mods package from its page."""

    # ------------------------------------------------------------------
    # Source lookup
    # ------------------------------------------------------------------

    @staticmethod
    def page_of_link(download_url: Any) -> str | None:
        """Return the package page of a stored archive link, if it is one."""
        if not isinstance(download_url, str):
            return None
        match = DOWNLOAD_LINK_PATTERN.fullmatch(download_url)
        return PAGE_URL_FORMAT.format(slug=match["slug"]) if match else None

    @staticmethod
    def page_of_page_link(link: Any) -> str | None:
        """Return the canonical package page a link names, if it is one."""
        if not isinstance(link, str):
            return None
        match = PAGE_LINK_PATTERN.fullmatch(link)
        return PAGE_URL_FORMAT.format(slug=match["slug"]) if match else None

    @classmethod
    def find_page(
        cls, definition: dict[str, Any] | None, lcc_data: dict[str, Any] | None = None
    ) -> str | None:
        """Return the package page the archives of a definition come from.

        A definition without any archive (a new mod) is downloaded from the
        package page its links or the LCC ones name: LCC lists that page among
        the forums, its link not being an archive. Files linked elsewhere are
        never replaced by a page merely mentioned. Archives or pages from
        several packages are not checked: there is no telling which one
        publishes the mod.
        """
        files = (definition or {}).get("files")
        if isinstance(files, list) and files:
            pages = {
                page
                for entry in files
                if isinstance(entry, dict) and (page := cls.page_of_link(entry.get("download")))
            }
        else:
            pages = {
                page
                for link in (*cls._links(definition), *cls._links(lcc_data))
                if (page := cls.page_of_page_link(link))
            }
        return pages.pop() if len(pages) == 1 else None

    @staticmethod
    def _links(source: dict[str, Any] | None) -> list[Any]:
        """Return the homepage and forum links of a definition or of LCC data."""
        links = (source or {}).get("links")
        if not isinstance(links, dict):
            return []
        forums = links.get("forums")
        return [links.get("homepage"), *(forums if isinstance(forums, list) else [])]

    @staticmethod
    def identity(page_url: str) -> SourceIdentity:
        return SourceIdentity(SourceProvider.WEASEL, page_url)

    @staticmethod
    def unanswered(
        identity: SourceIdentity, outcome: ConsultationOutcome, explanation: str
    ) -> SourceCheck:
        """Return a check that establishes nothing: deferred or failed."""
        return SourceCheck(
            identity=identity,
            outcome=outcome,
            finding=UpdateFinding.UNDETERMINED,
            acquisition=Acquisition.AUTOMATIC,
            explanation=explanation,
        )

    # ------------------------------------------------------------------
    # Consultation
    # ------------------------------------------------------------------

    def fetch(self, page_url: str) -> WeaselPublication:
        """Return the publication a package page announces.

        Raises:
            WeaselUnavailableError: The page or its archive link did not answer,
                or the page announces no single versioned archive
        """
        package_page = WpdmPackagePage.parse(self._read_page(page_url))
        if not package_page.has_package_info:
            raise WeaselUnavailableError(f"No package information on {page_url}")
        if not package_page.version:
            raise WeaselUnavailableError(f"No Version field on {page_url}")

        download_urls = set(map(self._stable_link, package_page.download_urls))
        if len(download_urls) != 1:
            raise WeaselUnavailableError(
                f"{len(download_urls)} download links on {page_url}, expected one"
            )
        download_url = download_urls.pop()
        link = DOWNLOAD_LINK_PATTERN.fullmatch(download_url)
        if link is None or PAGE_URL_FORMAT.format(slug=link["slug"]) != page_url:
            raise WeaselUnavailableError(
                f"Unexpected download link {download_url} on {page_url}"
            )

        served_filename, served_size = self._probe_archive(download_url)
        return WeaselPublication(
            page_url=page_url,
            version=package_page.version,
            download_url=download_url,
            package_id=link["package"],
            served_filename=served_filename,
            served_size=served_size,
            last_updated=package_page.last_updated,
        )

    @staticmethod
    def _stable_link(download_url: str) -> str:
        """Drop the ``refresh`` token the page generates anew at each display."""
        parts = urlsplit(download_url)
        query = [
            (key, value) for key, value in parse_qsl(parts.query) if key == PACKAGE_PARAMETER
        ]
        return urlunsplit(parts._replace(query=urlencode(query)))

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------

    def _read_page(self, page_url: str) -> str:
        try:
            with urllib.request.urlopen(
                page_url, timeout=MOD_SYNC_WEASEL_TIMEOUT_SECONDS
            ) as response:
                charset = response.headers.get_content_charset() or "utf-8"
                return response.read().decode(charset, errors="replace")
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise WeaselUnavailableError(f"Could not read {page_url}: {e}") from e

    def _probe_archive(self, download_url: str) -> tuple[str | None, int | None]:
        """Return the name and size the archive link announces, without downloading it.

        Raises:
            WeaselUnavailableError: The link does not answer, or serves a page
                (a login or error page) instead of an archive
        """
        request = urllib.request.Request(download_url, method="HEAD")
        try:
            with urllib.request.urlopen(
                request, timeout=MOD_SYNC_WEASEL_TIMEOUT_SECONDS
            ) as response:
                if response.headers.get_content_type() == HTML_CONTENT_TYPE:
                    raise WeaselUnavailableError(
                        f"{download_url} serves a page instead of an archive"
                    )
                filename = (
                    ArchiveSource.extract_filename_from_headers(response)
                    if response.headers.get("Content-Disposition")
                    else None
                )
                length = response.headers.get("Content-Length")
                return filename, int(length) if length and length.isdigit() else None
        except (urllib.error.URLError, OSError) as e:
            raise WeaselUnavailableError(f"Could not reach {download_url}: {e}") from e
