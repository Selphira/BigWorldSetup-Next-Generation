"""L8: mod_sync detects Weasel Mods publications from the package page and renews their archive."""

from email.message import Message
import json
from pathlib import Path
from typing import Any
import urllib.error

import pytest

from core.mod_definition.DefinitionMerger import DefinitionMerger
from tests.conftest import OfflineLCCSource, read_json, sha256
from util.mod_sync.models.source_check import (
    ConsultationOutcome,
    EvidenceKind,
    SourceProvider,
    UpdateFinding,
)
from util.mod_sync.models.sync_result import (
    ReviewKind,
    SourceKind,
    SyncConfig,
    SyncReason,
    SyncStatus,
)
from util.mod_sync.orchestrator import ModSyncOrchestrator
from util.mod_sync.sources.archive_source import ArchiveSource
from util.mod_sync.sources.source_check_log import SourceCheckLog
from util.mod_sync.sources.weasel_source import (
    WeaselPublication,
    WeaselSource,
    WeaselUnavailableError,
)
from util.mod_sync.sources.wpdm_package_page import WpdmPackagePage

# Test archives are not real ones: they are never extracted
pytestmark = pytest.mark.usefixtures("skipped_extraction")

PLATFORM = "windows"
PAGE_URL = "https://downloads.weaselmods.net/download/varshoon/"
DOWNLOAD_URL = "https://downloads.weaselmods.net/download/varshoon/?wpdmdl=125"
IDENTITY = WeaselSource.identity(PAGE_URL)

OLD_ARCHIVE = b"varshoon 8.2 archive"
NEW_ARCHIVE = b"varshoon 8.4 archive, a little longer"


def field(label: str, value: str) -> str:
    """Return a package information field, as WPDM renders it."""
    return (
        "<div class='list-group-item'><div class='media'><div class='pull-left mr-3'>"
        "<i class='fa fa-layer-group'></i></div><div class='media-body'>"
        f"<strong>{label}</strong><br/>{value}</div></div></div>"
    )


def download_button(token: str = "6b09888ccbad61795786892") -> str:
    return (
        "<div class='list-group-item'><a class='wpdm-download-link download-on-click btn "
        "btn-primary btn-lg' rel='nofollow' href='#' "
        f'data-downloadurl="{DOWNLOAD_URL}&refresh={token}">Download</a></div>'
    )


def package_page(*items: str, article: str = "") -> str:
    """Return a package page whose widget holds the given fields and buttons.

    The structure is the one of the captured Weasel Mods pages (Innershade,
    Varshoon, Alabaster Sands).
    """
    return (
        "<html><body class='wpdmpro-template-default single postid-125'>"
        f"<article>{article}</article>"
        "<section id='packageinfo-2' class='widget widget_packageinfo'>"
        "<h3 class='widget-title'>Download</h3><div class='w3eden'>"
        f"<div class='list-group package-info-list'>{''.join(items)}</div></div>"
        "</section></body></html>"
    )


VARSHOON_8_4 = package_page(
    field("Total Downloads", "91464"),
    field("Last Updated", "August 31, 2026"),
    field("Version", "8.4"),
    field("Size", "6.28 MB"),
    download_button(),
)


class OfflineWeaselSource(WeaselSource):
    """Weasel Mods without network: a fixed page and the HEAD answer of its archive link."""

    def __init__(self, page: str, served_filename: str | None, served_size: int | None):
        self.page = page
        self.served = (served_filename, served_size)
        self.pages_read: list[str] = []

    def _read_page(self, page_url: str) -> str:
        self.pages_read.append(page_url)
        return self.page

    def _probe_archive(self, download_url: str) -> tuple[str | None, int | None]:
        return self.served


class OfflineArchiveSource(ArchiveSource):
    """Archive source downloading from an in-memory server.

    Each link serves (served name, content), or the error it answers with.
    """

    def __init__(self, archives_dir: Path, served: dict[str, tuple[str, bytes] | Exception]):
        super().__init__(archives_dir, PLATFORM)
        self.served = served
        self.downloads: list[str] = []

    def _fetch(self, url: str, target_path: Path, progress: Any) -> str | None:
        self.downloads.append(url)
        if url not in self.served:
            raise urllib.error.URLError("unreachable")
        if isinstance(self.served[url], Exception):
            raise self.served[url]
        filename, content = self.served[url]
        target_path.write_bytes(content)
        return filename


@pytest.fixture
def workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, offline_lcc: type[OfflineLCCSource]
) -> Path:
    monkeypatch.setattr(
        offline_lcc, "MODS", {"varshoon": {"tp2": "varshoon", "games": ["bg2ee"]}}
    )
    for name in ("mods", "archives", "extracted"):
        (tmp_path / name).mkdir()
    return tmp_path


def stored_definition(version: str = "8.2") -> dict[str, Any]:
    return {
        "tp2": "varshoon",
        "version": version,
        "games": ["bg2ee"],
        "categories": [],
        "authors": [],
        "languages": {},
        "components": {},
        "translations": {},
        "links": {"homepage": PAGE_URL},
        "files": [
            {
                "filename": "Varshoon v8.2.zip",
                "size": len(OLD_ARCHIVE),
                "sha256": sha256(OLD_ARCHIVE),
                "download": DOWNLOAD_URL,
            }
        ],
    }


def install_mod(workspace: Path, definition: dict[str, Any]) -> Path:
    """Write the definition and its valid local archive."""
    (workspace / "archives" / "Varshoon v8.2.zip").write_bytes(OLD_ARCHIVE)
    path = workspace / "mods" / "varshoon.json"
    path.write_text(json.dumps(definition), encoding="utf-8")
    return path


def synchronizer(
    workspace: Path,
    weasel: WeaselSource,
    served: dict[str, tuple[str, bytes]] | None = None,
    **options: Any,
) -> ModSyncOrchestrator:
    config = SyncConfig(
        definitions_dir=workspace / "mods",
        archives_dir=workspace / "archives",
        mods_dir=workspace / "extracted",
        source_checks_file=workspace / "source_checks.json",
        overrides_file=workspace / "overrides.json",
        **options,
    )
    orchestrator = ModSyncOrchestrator(config)
    orchestrator.archive_source = OfflineArchiveSource(workspace / "archives", served or {})
    orchestrator.weasel_source = weasel
    return orchestrator


def publication(**overrides: Any) -> WeaselPublication:
    values: dict[str, Any] = {
        "page_url": PAGE_URL,
        "version": "8.2",
        "download_url": DOWNLOAD_URL,
        "package_id": "125",
        "served_filename": "Varshoon v8.2.zip",
        "served_size": len(OLD_ARCHIVE),
    }
    return WeaselPublication(**(values | overrides))


# ----------------------------------------------------------------------
# Package page
# ----------------------------------------------------------------------


def test_version_is_read_from_its_labelled_field_whatever_its_position() -> None:
    version_first = package_page(field("Version", "11.16"), download_button())
    version_last = package_page(
        field("Publish Date", "May 28, 2019"),
        field("Size", "41.82 MB"),
        field("Version", "v2.0"),
        download_button(),
    )

    assert WpdmPackagePage.parse(version_first).version == "11.16"
    assert WpdmPackagePage.parse(version_last).version == "v2.0"


def test_version_numbers_outside_the_package_information_are_ignored() -> None:
    page = package_page(
        field("Size", "6.28 MB"),
        download_button(),
        article="<p>Version 9.9 is coming.</p><div class='media-body'><strong>Version</strong>9.9</div>",
    )

    package = WpdmPackagePage.parse(page)

    assert package.has_package_info
    assert package.version is None


def test_page_link_loses_its_refresh_token() -> None:
    weasel = OfflineWeaselSource(VARSHOON_8_4, "Varshoon-v8.4.zip", 7071789)

    published = weasel.fetch(PAGE_URL)

    assert published.version == "8.4"
    assert published.download_url == DOWNLOAD_URL
    assert published.package_id == "125"
    assert published.last_updated == "August 31, 2026"


@pytest.mark.parametrize(
    "page",
    [
        pytest.param("<html><body>Maintenance</body></html>", id="no package information"),
        pytest.param(
            package_page(field("Size", "6.28 MB"), download_button()), id="no version"
        ),
        pytest.param(package_page(field("Version", "8.4")), id="no download link"),
        pytest.param(
            package_page(
                field("Version", "8.4"),
                download_button(),
                download_button().replace("wpdmdl=125", "wpdmdl=126"),
            ),
            id="several files",
        ),
    ],
)
def test_unexpected_page_is_a_failed_check_never_an_unchanged_one(page: str) -> None:
    with pytest.raises(WeaselUnavailableError):
        OfflineWeaselSource(page, "Varshoon-v8.4.zip", 7071789).fetch(PAGE_URL)


def test_stored_weasel_link_designates_its_package_page() -> None:
    assert WeaselSource.find_page(stored_definition()) == PAGE_URL
    assert WeaselSource.find_page({"files": [{"download": "Manual"}]}) is None


def test_mod_without_files_is_downloaded_from_the_package_page_lcc_links() -> None:
    lcc_data = {"links": {"forums": ["https://weaselmods.net/forum", PAGE_URL.rstrip("/")]}}

    assert WeaselSource.find_page({"files": []}, lcc_data) == PAGE_URL
    assert WeaselSource.find_page(None, lcc_data) == PAGE_URL


def test_files_linked_elsewhere_are_never_replaced_by_a_mentioned_package_page() -> None:
    definition = {"files": [{"download": "https://example.org/varshoon.zip"}]}

    assert WeaselSource.find_page(definition, {"links": {"homepage": PAGE_URL}}) is None


# ----------------------------------------------------------------------
# Comparison with the applied publication
# ----------------------------------------------------------------------


def test_same_version_with_its_usual_prefix_is_unchanged() -> None:
    check = publication(version="v8.2").describe(IDENTITY, stored_definition(), "8.2")

    assert check.finding is UpdateFinding.UNCHANGED
    assert check.version.label == "v8.2"


def test_new_version_is_a_new_publication_even_under_the_same_link() -> None:
    check = publication(version="8.4").describe(IDENTITY, stored_definition(), "8.2")

    assert check.finding is UpdateFinding.NEW_PUBLICATION
    assert check.explanation == "new version 8.4 (applied: 8.2)"


def test_unorderable_version_is_different_and_to_confirm() -> None:
    check = publication(version="Beta").describe(IDENTITY, stored_definition(), "8.2")

    assert check.finding is UpdateFinding.NEW_PUBLICATION
    assert "to confirm" in check.explanation


def test_archive_served_with_another_size_is_only_a_reason_to_download_it() -> None:
    check = publication(served_size=len(OLD_ARCHIVE) + 1).describe(
        IDENTITY, stored_definition(), "8.2"
    )

    assert check.finding is UpdateFinding.UNDETERMINED
    assert check.outcome is ConsultationOutcome.SUCCEEDED
    assert {item.kind for item in check.evidence if item.shows_change} == {EvidenceKind.SIZE}


def test_encoded_stored_filename_matches_the_served_one() -> None:
    definition = stored_definition()
    definition["files"][0]["filename"] = "Weasels%21 v3.4.zip"

    check = publication(served_filename="Weasels! v3.4.zip").describe(
        IDENTITY, definition, "8.2"
    )

    assert check.finding is UpdateFinding.UNCHANGED


def test_weasel_version_is_not_replaced_by_a_stale_tp2() -> None:
    merger = DefinitionMerger("varshoon")
    merger.add_source("tp2", {"version": "8.2"})
    merger.add_source("weasel", {"version": "8.4"})

    assert merger.merge(stored_definition())["version"] == "8.4"


# ----------------------------------------------------------------------
# Synchronization
# ----------------------------------------------------------------------


def test_new_version_renews_the_archive_although_the_local_one_is_valid(
    workspace: Path,
) -> None:
    definition_path = install_mod(workspace, stored_definition())
    weasel = OfflineWeaselSource(VARSHOON_8_4, "Varshoon-v8.4.zip", len(NEW_ARCHIVE))
    orchestrator = synchronizer(
        workspace, weasel, {DOWNLOAD_URL: ("Varshoon-v8.4.zip", NEW_ARCHIVE)}
    )

    stats = orchestrator.run()

    assert [result.status for result in stats.results] == [SyncStatus.UPDATED]
    assert orchestrator.archive_source.downloads == [DOWNLOAD_URL]
    saved = read_json(definition_path)
    assert saved["version"] == "8.4"
    assert saved["files"] == [
        {
            "filename": "Varshoon-v8.4.zip",
            "size": len(NEW_ARCHIVE),
            "sha256": sha256(NEW_ARCHIVE),
            "download": DOWNLOAD_URL,
        }
    ]
    assert not (workspace / "archives" / "Varshoon v8.2.zip").exists()
    assert list((workspace / "archives" / "_old").iterdir())

    [(_, check)] = stats.source_checks
    assert (check.identity.provider, check.finding) == (
        SourceProvider.WEASEL,
        UpdateFinding.NEW_PUBLICATION,
    )
    log = SourceCheckLog(workspace / "source_checks.json", {})
    assert log.applied_publication("varshoon", IDENTITY) == "8.4"


def test_update_without_its_archive_leaves_the_definition_intact(workspace: Path) -> None:
    definition = stored_definition()
    definition_path = install_mod(workspace, definition)
    weasel = OfflineWeaselSource(VARSHOON_8_4, "Varshoon-v8.4.zip", len(NEW_ARCHIVE))
    orchestrator = synchronizer(workspace, weasel)

    stats = orchestrator.run()

    assert [result.status for result in stats.results] == [SyncStatus.ERROR]
    assert read_json(definition_path) == definition
    assert (workspace / "archives" / "Varshoon v8.2.zip").read_bytes() == OLD_ARCHIVE
    [(tp2, check, _)] = stats.pending_updates
    assert (tp2, check.finding) == ("varshoon", UpdateFinding.NEW_PUBLICATION)
    assert "Source Updates Not Applied" in stats.get_source_report()
    [result] = stats.results
    assert result.reason is SyncReason.WEASEL_ARCHIVE_NOT_DOWNLOADED
    assert (result.previous_version, result.version, result.source) == (
        "8.2",
        "8.4",
        SourceKind.WEASEL,
    )
    assert [finding.kind for finding in result.review_findings] == [
        ReviewKind.UPDATE_NOT_APPLIED
    ]

    log = SourceCheckLog(workspace / "source_checks.json", {})
    assert log.is_due("varshoon", IDENTITY)


def test_dead_link_of_an_update_is_reported_with_its_http_status(workspace: Path) -> None:
    definition = stored_definition()
    definition_path = install_mod(workspace, definition)
    weasel = OfflineWeaselSource(VARSHOON_8_4, "Varshoon-v8.4.zip", len(NEW_ARCHIVE))
    not_found = urllib.error.HTTPError(DOWNLOAD_URL, 404, "Not Found", Message(), None)
    orchestrator = synchronizer(workspace, weasel, {DOWNLOAD_URL: not_found})

    [result] = orchestrator.run().results

    assert result.status is SyncStatus.ERROR
    assert result.message.endswith(": HTTP 404 Not Found")
    assert orchestrator.archive_source.downloads == [DOWNLOAD_URL]
    assert read_json(definition_path) == definition


def test_unchanged_publication_downloads_nothing_and_is_recorded(workspace: Path) -> None:
    definition = stored_definition()
    definition_path = install_mod(workspace, definition)
    page = VARSHOON_8_4.replace(">8.4<", ">8.2<")
    weasel = OfflineWeaselSource(page, "Varshoon v8.2.zip", len(OLD_ARCHIVE))
    orchestrator = synchronizer(workspace, weasel)

    stats = orchestrator.run()

    assert [result.status for result in stats.results] == [SyncStatus.UNCHANGED]
    assert orchestrator.archive_source.downloads == []
    assert read_json(definition_path) == definition
    log = SourceCheckLog(workspace / "source_checks.json", {})
    assert log.applied_publication("varshoon", IDENTITY) == "8.2"


def test_silently_replaced_archive_is_downloaded_again(workspace: Path) -> None:
    definition_path = install_mod(workspace, stored_definition())
    page = VARSHOON_8_4.replace(">8.4<", ">8.2<")
    replaced = b"varshoon 8.2 archive, fixed in place"
    weasel = OfflineWeaselSource(page, "Varshoon v8.2.zip", len(replaced))
    orchestrator = synchronizer(
        workspace, weasel, {DOWNLOAD_URL: ("Varshoon v8.2.zip", replaced)}
    )

    stats = orchestrator.run()

    assert [result.status for result in stats.results] == [SyncStatus.UPDATED]
    saved = read_json(definition_path)
    assert (saved["version"], saved["files"][0]["sha256"]) == ("8.2", sha256(replaced))
    assert (workspace / "archives" / "Varshoon v8.2.zip").read_bytes() == replaced


def test_failed_page_leaves_the_mod_due_and_its_definition_intact(workspace: Path) -> None:
    definition = stored_definition()
    definition_path = install_mod(workspace, definition)
    weasel = OfflineWeaselSource("<html>Maintenance</html>", None, None)
    orchestrator = synchronizer(workspace, weasel)

    stats = orchestrator.run()

    [(_, check)] = stats.source_checks
    assert (check.outcome, check.finding) == (
        ConsultationOutcome.FAILED,
        UpdateFinding.UNDETERMINED,
    )
    assert read_json(definition_path) == definition
    assert SourceCheckLog(workspace / "source_checks.json", {}).is_due("varshoon", IDENTITY)


def test_deferred_check_keeps_the_applied_version(workspace: Path) -> None:
    definition_path = install_mod(workspace, stored_definition())
    served = {DOWNLOAD_URL: ("Varshoon-v8.4.zip", NEW_ARCHIVE)}
    weasel = OfflineWeaselSource(VARSHOON_8_4, "Varshoon-v8.4.zip", len(NEW_ARCHIVE))
    synchronizer(workspace, weasel, served).run()

    # An older version written back by hand, as a stale TP2 would
    stale = read_json(definition_path) | {"version": "8.2"}
    definition_path.write_text(json.dumps(stale), encoding="utf-8")
    second = synchronizer(workspace, weasel, served)
    stats = second.run()

    [(_, check)] = stats.source_checks
    assert check.outcome is ConsultationOutcome.DEFERRED
    assert weasel.pages_read == [PAGE_URL]
    assert read_json(definition_path)["version"] == "8.4"
    # The source of the definition is known although it was not consulted
    [result] = stats.results
    assert result.source is SourceKind.WEASEL


def test_new_mod_lcc_links_to_a_package_page_is_created_with_its_archive(
    workspace: Path, offline_lcc: type[OfflineLCCSource], monkeypatch: pytest.MonkeyPatch
) -> None:
    lcc_data = {"tp2": "varshoon", "games": ["bg2ee"], "links": {"forums": [PAGE_URL]}}
    monkeypatch.setattr(offline_lcc, "MODS", {"varshoon": lcc_data})
    weasel = OfflineWeaselSource(VARSHOON_8_4, "Varshoon-v8.4.zip", len(NEW_ARCHIVE))
    orchestrator = synchronizer(
        workspace, weasel, {DOWNLOAD_URL: ("Varshoon-v8.4.zip", NEW_ARCHIVE)}
    )

    stats = orchestrator.run()

    assert [result.status for result in stats.results] == [SyncStatus.CREATED]
    assert weasel.pages_read == [PAGE_URL]
    saved = read_json(workspace / "mods" / "varshoon.json")
    assert saved["version"] == "8.4"
    assert saved["files"] == [
        {
            "filename": "Varshoon-v8.4.zip",
            "size": len(NEW_ARCHIVE),
            "sha256": sha256(NEW_ARCHIVE),
            "download": DOWNLOAD_URL,
        }
    ]
