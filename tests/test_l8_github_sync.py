"""L8: mod_sync applies the latest GitHub release within the processing of each mod."""

import io
import json
from pathlib import Path
from typing import Any
import zipfile

import pytest

from tests.conftest import OfflineLCCSource, SkippedExtraction, sha256
from util.mod_sync.extractors.selective_extractor import SelectiveExtractor
from util.mod_sync.models.source_check import (
    ConsultationOutcome,
    SourceProvider,
    UpdateFinding,
)
from util.mod_sync.models.sync_result import (
    ReviewFinding,
    ReviewKind,
    SourceKind,
    SyncConfig,
    SyncReason,
    SyncStatus,
)
from util.mod_sync.orchestrator import ModSyncOrchestrator
from util.mod_sync.processors.github_processor import (
    GitHubAsset,
    GitHubComparison,
    GitHubProcessor,
    GitHubRelease,
    GitHubUnavailableError,
)
from util.mod_sync.sources.archive_source import ArchiveSource
from util.mod_sync.sources.github_source import GitHubSource

PLATFORM = "windows"
REPOSITORY = "https://github.com/author/demo"


def mod_archive(tp2_text: str, tra_files: dict[str, str] | None = None) -> bytes:
    """Return a zip archive holding a demo mod folder."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("demo/demo.tp2", tp2_text)
        for name, text in (tra_files or {}).items():
            archive.writestr(f"demo/tra/{name}", text)
    return buffer.getvalue()


class FixedReleaseProcessor(GitHubProcessor):
    """GitHub client serving a fixed latest release, and its default branch, without network."""

    def __init__(
        self,
        release: GitHubRelease | None,
        rate_limited: bool = False,
        comparison: GitHubComparison | None = None,
    ) -> None:
        super().__init__()
        self.release = release
        self.rate_limited = rate_limited
        self.comparison = comparison
        self.requests: list[tuple[str, str]] = []

    def get_latest_release(
        self, owner: str, repo: str, include_prerelease: bool = False
    ) -> GitHubRelease | None:
        self.requests.append((owner, repo))
        if self.rate_limited:
            raise GitHubUnavailableError("rate limit", rate_limited=True)
        return self.release

    def get_default_branch(self, owner: str, repo: str) -> str | None:
        return None

    def compare_with_default_branch(
        self, owner: str, repo: str, base: str
    ) -> GitHubComparison | None:
        return self.comparison


def asset(
    name: str, size: int = 10, digest: str | None = None, url: str | None = None
) -> GitHubAsset:
    return GitHubAsset(
        name=name,
        url=url or f"{REPOSITORY}/releases/download/v2/{name}",
        size=size,
        sha256=digest,
    )


def release_files(
    assets: list[GitHubAsset], stored_files: list[dict] | None = None
) -> list[dict]:
    source = GitHubSource(FixedReleaseProcessor(GitHubRelease("v2", assets, "", False)))
    definition = {"links": {"homepage": REPOSITORY}, "files": stored_files or []}
    return source.fetch(source.find_repository(definition), definition).files


# ----------------------------------------------------------------------
# Release entries
# ----------------------------------------------------------------------


def test_release_gives_one_entry_per_platform_with_api_digests() -> None:
    files = release_files(
        [asset("win-demo.zip", digest="w"), asset("lin-demo.zip", digest="l")]
    )

    assert files == [
        {
            "filename": "lin-demo.zip",
            "size": 10,
            "sha256": "l",
            "download": f"{REPOSITORY}/releases/download/v2/lin-demo.zip",
            "platforms": ["linux"],
        },
        {
            "filename": "win-demo.zip",
            "size": 10,
            "sha256": "w",
            "download": f"{REPOSITORY}/releases/download/v2/win-demo.zip",
            "platforms": ["windows"],
        },
    ]


def test_generic_asset_covers_platforms_without_their_own() -> None:
    files = release_files([asset("win-demo.zip"), asset("demo.zip")])

    assert {entry["filename"]: entry.get("platforms") for entry in files} == {
        "demo.zip": ["linux", "macos"],
        "win-demo.zip": ["windows"],
    }


def test_generic_only_release_gives_a_single_entry_for_every_platform() -> None:
    files = release_files([asset("demo-v2.tar.gz"), asset("demo-v2.zip")])

    assert [(entry["filename"], entry.get("platforms")) for entry in files] == [
        ("demo-v2.zip", None)
    ]


def test_archive_is_preferred_over_executable_of_the_same_platform() -> None:
    files = release_files([asset("setup-demo-win.exe"), asset("win-demo.zip")])

    assert [entry["filename"] for entry in files] == ["win-demo.zip"]


@pytest.mark.parametrize(
    ("assets", "chosen"),
    [
        (["win-32bit-demo-v2.zip", "win-64bit-demo-v2.zip"], "win-64bit-demo-v2.zip"),
        (["win-32bit-demo-v2.zip", "win-demo-v2.zip"], "win-demo-v2.zip"),
        (["demo-win32.zip", "setup-demo-win64.exe"], "setup-demo-win64.exe"),
        (["demo-windows-x86.zip", "demo-windows-x86_64.zip"], "demo-windows-x86_64.zip"),
    ],
)
def test_64_bit_asset_is_chosen_for_windows(assets: list[str], chosen: str) -> None:
    files = release_files([asset(name) for name in assets])

    assert [(entry["filename"], entry.get("platforms")) for entry in files] == [
        (chosen, ["windows"])
    ]


def test_hash_without_digest_is_kept_only_for_the_very_same_asset() -> None:
    unchanged = asset("lin-demo.zip", size=10)
    replaced = asset("win-demo.zip", size=10)
    stored_files = [
        {"filename": "lin-demo.zip", "size": 10, "sha256": "kept", "download": unchanged.url},
        {
            "filename": "win-demo.zip",
            "size": 10,
            "sha256": "stale",
            "download": f"{REPOSITORY}/releases/download/v1/win-demo.zip",
        },
    ]

    files = release_files([unchanged, replaced], stored_files)

    assert {entry["filename"]: entry.get("sha256") for entry in files} == {
        "lin-demo.zip": "kept",
        "win-demo.zip": None,
    }


def test_release_without_asset_falls_back_to_the_source_archive_of_its_tag() -> None:
    assert release_files([]) == [
        {"filename": "demo-2.zip", "download": f"{REPOSITORY}/archive/refs/tags/v2.zip"}
    ]


def test_source_archive_of_a_tag_keeps_the_hash_stored_for_the_same_link() -> None:
    stored_files = [
        {
            "filename": "demo-2.zip",
            "size": 42,
            "sha256": "kept",
            "download": f"{REPOSITORY}/archive/refs/tags/v2.zip",
        }
    ]

    assert release_files([], stored_files) == stored_files


@pytest.mark.parametrize(
    ("tag", "filename", "url_tag"),
    [
        ("1.14_EE", "demo-1.14_EE.zip", "1.14_EE"),
        ("V2_EE", "demo-2_EE.zip", "V2_EE"),
        ("release/1.0", "demo-release-1.0.zip", "release/1.0"),
        ("1.0 beta", "demo-1.0 beta.zip", "1.0%20beta"),
    ],
)
def test_source_archive_of_a_tag_is_named_as_github_serves_it(
    tag: str, filename: str, url_tag: str
) -> None:
    assert GitHubProcessor.tag_archive("author", "demo", tag) == (
        filename,
        f"{REPOSITORY}/archive/refs/tags/{url_tag}.zip",
    )


def test_local_archive_of_another_size_is_downloaded_again(tmp_path: Path) -> None:
    archives_dir = tmp_path / "archives"
    archives_dir.mkdir()
    (archives_dir / "demo.zip").write_bytes(b"old release")
    served = tmp_path / "demo.zip"
    served.write_bytes(b"release of the same name")

    archive = ArchiveSource(archives_dir, PLATFORM).process(
        {"filename": "demo.zip", "size": served.stat().st_size, "download": served.as_uri()}
    )

    assert archive.sha256 == sha256(b"release of the same name")


# ----------------------------------------------------------------------
# Synchronization of a GitHub mod
# ----------------------------------------------------------------------


@pytest.fixture
def workspace(tmp_path: Path, offline_lcc: type[OfflineLCCSource]) -> Path:
    for name in ("mods", "archives", "extracted", "server"):
        (tmp_path / name).mkdir()
    return tmp_path


def publish(
    workspace: Path, filename: str, content: bytes, digest: str | None = None
) -> GitHubAsset:
    path = workspace / "server" / filename
    path.write_bytes(content)
    return GitHubAsset(name=filename, url=path.as_uri(), size=len(content), sha256=digest)


def write_definition(workspace: Path, definition: dict, tp2_name: str = "demo") -> Path:
    path = workspace / "mods" / f"{tp2_name}.json"
    path.write_text(json.dumps(definition), encoding="utf-8")
    return path


def synchronizer(
    workspace: Path,
    release: GitHubRelease | None,
    rate_limited: bool = False,
    always_check: bool = False,
    extract: bool = False,
    comparison: GitHubComparison | None = None,
    **options: Any,
) -> ModSyncOrchestrator:
    """Orchestrator of the workspace; test archives are only extracted when asked."""
    config = SyncConfig(
        definitions_dir=workspace / "mods",
        archives_dir=workspace / "archives",
        mods_dir=workspace / "extracted",
        source_checks_file=workspace / "source_checks.json",
        overrides_file=workspace / "overrides.json",
        **options,
    )
    orchestrator = ModSyncOrchestrator(config)
    if not extract:
        orchestrator.selective_extractor = SkippedExtraction()
    if always_check:
        # No delay between two checks of a source
        orchestrator.source_checks.intervals.clear()
    orchestrator.archive_source = ArchiveSource(workspace / "archives", PLATFORM)
    orchestrator.github_processor = FixedReleaseProcessor(release, rate_limited, comparison)
    orchestrator.github_source = GitHubSource(orchestrator.github_processor)
    return orchestrator


V1_FILES = [
    {
        "filename": "win-demo-v1.zip",
        "size": 1,
        "sha256": "v1",
        "download": "https://example.org/v1",
        "platforms": ["windows"],
    }
]


def test_github_update_is_applied_and_counted_as_updated(workspace: Path) -> None:
    windows_content = mod_archive("BACKUP ~weidu_external/backup/demo~\nVERSION ~v2~\n")
    windows = publish(
        workspace,
        "win-demo-v2.zip",
        windows_content,
        digest="api-digest-not-trusted-for-machine",
    )
    linux = GitHubAsset(
        "lin-demo-v2.zip",
        f"{REPOSITORY}/releases/download/v2/lin-demo-v2.zip",
        7,
        "linux-digest",
    )
    definition_path = write_definition(
        workspace,
        {
            "tp2": "demo",
            "version": "1",
            "games": ["bg2ee"],
            "links": {"homepage": REPOSITORY},
            "files": V1_FILES,
        },
    )

    orchestrator = synchronizer(workspace, GitHubRelease("v2", [windows, linux], "", False))
    stats = orchestrator.run()

    assert [result.status for result in stats.results] == [SyncStatus.UPDATED]
    assert (stats.updated, stats.unchanged) == (1, 0)
    assert stats.github_outdated == [("demo", "1", "v2")]
    assert orchestrator.github_processor.requests == [("author", "demo")]
    [result] = stats.results
    assert (result.previous_version, result.version, result.source) == (
        "1",
        "2",
        SourceKind.RELEASE,
    )
    assert result.review_findings == [
        ReviewFinding(ReviewKind.OUTDATED, {"current": "1", "latest": "v2"})
    ]

    definition = json.loads(definition_path.read_text(encoding="utf-8"))
    assert definition["version"] == "2"
    assert {entry["filename"]: entry["sha256"] for entry in definition["files"]} == {
        "lin-demo-v2.zip": "linux-digest",
        "win-demo-v2.zip": sha256(windows_content),
    }


def test_second_synchronization_of_the_same_release_is_unchanged(workspace: Path) -> None:
    content = mod_archive("BACKUP ~weidu_external/backup/demo~\n")
    release = GitHubRelease(
        "v2",
        [publish(workspace, "win-demo-v2.zip", content, digest=sha256(content))],
        "",
        False,
    )
    write_definition(
        workspace,
        {
            "tp2": "demo",
            "version": "1",
            "games": ["bg2ee"],
            "links": {"homepage": REPOSITORY},
            "files": V1_FILES,
        },
    )
    synchronizer(workspace, release, always_check=True).run()

    stats = synchronizer(workspace, release, always_check=True).run()

    assert [result.status for result in stats.results] == [SyncStatus.UNCHANGED]
    assert stats.github_outdated == []


def synchronize_release_against_branch(workspace: Path, comparison: GitHubComparison):
    """Synchronize twice a mod already on its latest release, its default branch compared."""
    content = mod_archive("BACKUP ~weidu_external/backup/demo~\n")
    release = GitHubRelease(
        "v2",
        [publish(workspace, "win-demo-v2.zip", content, digest=sha256(content))],
        "",
        False,
    )
    write_definition(
        workspace,
        {
            "tp2": "demo",
            "version": "1",
            "games": ["bg2ee"],
            "links": {"homepage": REPOSITORY},
            "files": V1_FILES,
        },
    )
    synchronizer(workspace, release, always_check=True).run()
    return synchronizer(workspace, release, always_check=True, comparison=comparison).run()


@pytest.mark.parametrize(
    "changed_file",
    [
        "demo/demo.tp2",
        "demo/lib/fixes.tpa",
        "demo/tra/french/setup.tra",
        "demo/dlg/x.d",
        "demo/itm/sw1h01.itm",
    ],
)
def test_default_branch_changing_installed_files_is_reviewed_without_changing_the_status(
    workspace: Path, changed_file: str
) -> None:
    comparison = GitHubComparison(
        ahead_by=3, files=("README.md", changed_file), truncated=False
    )

    stats = synchronize_release_against_branch(workspace, comparison)

    [result] = stats.results
    assert result.status is SyncStatus.UNCHANGED
    assert result.needs_review
    assert stats.github_branches_ahead_of_release == [
        ("demo", "v2", "3", "https://github.com/author/demo/compare/v2...HEAD")
    ]
    assert "=== Default Branch Ahead Of The Latest Release ===" in stats.get_source_report()


@pytest.mark.parametrize(
    "comparison",
    [
        GitHubComparison(ahead_by=0, files=(), truncated=False),
        GitHubComparison(
            ahead_by=4,
            files=("README.md", ".github/workflows/build.yml", "docs/readme-french.html"),
            truncated=False,
        ),
    ],
    ids=["same commit", "repository files only"],
)
def test_default_branch_without_installed_changes_is_not_reviewed(
    workspace: Path, comparison: GitHubComparison
) -> None:
    stats = synchronize_release_against_branch(workspace, comparison)

    assert not stats.results[0].needs_review
    assert stats.github_branches_ahead_of_release == []


def test_truncated_comparison_is_presumed_to_change_installed_files(workspace: Path) -> None:
    comparison = GitHubComparison(ahead_by=400, files=("README.md",), truncated=True)

    stats = synchronize_release_against_branch(workspace, comparison)

    assert [entry[2] for entry in stats.github_branches_ahead_of_release] == ["400"]


class UncomparableProcessor(FixedReleaseProcessor):
    """GitHub answering for the release, failing on the comparison."""

    def __init__(self, release: GitHubRelease | None, rate_limited: bool) -> None:
        super().__init__(release)
        self.comparison_rate_limited = rate_limited

    def compare_with_default_branch(
        self, owner: str, repo: str, base: str
    ) -> GitHubComparison | None:
        raise GitHubUnavailableError(
            "compare failed", rate_limited=self.comparison_rate_limited
        )


def fetch_with_failing_comparison(rate_limited: bool):
    release = GitHubRelease("v2", [asset("demo-v2.zip")], "", False)
    source = GitHubSource(UncomparableProcessor(release, rate_limited))
    return source.fetch(("author", "demo"), None)


def test_failed_comparison_keeps_the_release_unreviewed() -> None:
    update = fetch_with_failing_comparison(rate_limited=False)

    assert update is not None
    assert update.tag_name == "v2"
    assert update.branch_ahead is None


def test_rate_limited_comparison_stops_the_checks() -> None:
    with pytest.raises(GitHubUnavailableError):
        fetch_with_failing_comparison(rate_limited=True)


def test_archive_of_the_previous_release_is_retired(workspace: Path) -> None:
    previous_content = b"manually downloaded v1"
    (workspace / "archives" / "win-demo-v1.zip").write_bytes(previous_content)
    previous_files = [
        {**V1_FILES[0], "size": len(previous_content), "sha256": sha256(previous_content)}
    ]
    write_definition(
        workspace,
        {
            "tp2": "demo",
            "games": ["bg2ee"],
            "links": {"homepage": REPOSITORY},
            "files": previous_files,
        },
    )
    windows = publish(workspace, "win-demo-v2.zip", b"v2")

    synchronizer(workspace, GitHubRelease("v2", [windows], "", False)).run()

    assert sorted(path.name for path in (workspace / "archives").iterdir()) == [
        "_old",
        "win-demo-v2.zip",
    ]
    retired = (
        workspace / "archives" / "_old" / f"win-demo-v1.{sha256(previous_content)[:8]}.zip"
    )
    assert retired.read_bytes() == previous_content


def test_archive_served_from_a_new_link_is_downloaded_and_hashed_again(workspace: Path) -> None:
    local_content = b"same name, same size"
    served_content = b"other content, size"
    (workspace / "archives" / "demo-v1.6.zip").write_bytes(local_content)
    forum_entry = {
        "filename": "demo-v1.6.zip",
        "size": len(local_content),
        "sha256": sha256(local_content),
        "download": "https://forum.example.org/download/913",
    }
    definition_path = write_definition(
        workspace,
        {
            "tp2": "demo",
            "games": ["bg2ee"],
            "links": {"homepage": REPOSITORY},
            "files": [forum_entry],
        },
    )
    release = GitHubRelease(
        "v1.6", [publish(workspace, "demo-v1.6.zip", served_content)], "", False
    )

    synchronizer(workspace, release).run()

    [entry] = json.loads(definition_path.read_text(encoding="utf-8"))["files"]
    assert entry["sha256"] == sha256(served_content)
    assert (workspace / "archives" / "demo-v1.6.zip").read_bytes() == served_content
    assert (
        workspace / "archives" / "_old" / f"demo-v1.6.{sha256(local_content)[:8]}.zip"
    ).exists()


def test_identical_archive_served_from_a_new_link_keeps_its_hash(workspace: Path) -> None:
    content = b"archive moved to GitHub"
    (workspace / "archives" / "demo-v1.6.zip").write_bytes(content)
    forum_entry = {
        "filename": "demo-v1.6.zip",
        "size": len(content),
        "sha256": sha256(content),
        "download": "https://forum.example.org/913",
    }
    definition_path = write_definition(
        workspace,
        {
            "tp2": "demo",
            "games": ["bg2ee"],
            "links": {"homepage": REPOSITORY},
            "files": [forum_entry],
        },
    )
    release = GitHubRelease("v1.6", [publish(workspace, "demo-v1.6.zip", content)], "", False)

    synchronizer(workspace, release).run()

    [entry] = json.loads(definition_path.read_text(encoding="utf-8"))["files"]
    assert entry["sha256"] == sha256(content)
    assert sorted(path.name for path in (workspace / "archives").iterdir()) == ["demo-v1.6.zip"]


def test_previous_archive_is_kept_when_the_new_one_cannot_be_downloaded(
    workspace: Path,
) -> None:
    (workspace / "archives" / "win-demo-v1.zip").write_bytes(b"v1")
    write_definition(
        workspace,
        {
            "tp2": "demo",
            "games": ["bg2ee"],
            "links": {"homepage": REPOSITORY},
            "files": V1_FILES,
        },
    )
    missing = GitHubAsset(
        "win-demo-v2.zip", (workspace / "server" / "missing.zip").as_uri(), 2, None
    )

    synchronizer(workspace, GitHubRelease("v2", [missing], "", False)).run()

    assert (workspace / "archives" / "win-demo-v1.zip").read_bytes() == b"v1"


@pytest.fixture
def new_github_mod(
    monkeypatch: pytest.MonkeyPatch, offline_lcc: type[OfflineLCCSource]
) -> None:
    """LCC lists the demo mod, without definition yet, with its GitHub homepage."""
    monkeypatch.setattr(
        offline_lcc,
        "MODS",
        {"demo": {"tp2": "demo", "games": ["bg2ee"], "links": {"homepage": REPOSITORY}}},
    )


@pytest.mark.usefixtures("new_github_mod")
def test_new_mod_whose_archive_cannot_be_downloaded_is_not_created(workspace: Path) -> None:
    missing = GitHubAsset(
        "win-demo-v1.zip", (workspace / "server" / "missing.zip").as_uri(), 2, "digest"
    )
    release = GitHubRelease("v1", [missing], "", False)

    [result] = synchronizer(workspace, release).run().results

    assert result.status is SyncStatus.ERROR
    assert not (workspace / "mods" / "demo.json").exists()


@pytest.mark.usefixtures("new_github_mod")
def test_archive_of_a_new_mod_is_downloaded_even_if_present_locally(workspace: Path) -> None:
    (workspace / "archives" / "win-demo-v1.zip").write_bytes(b"stale")
    release = GitHubRelease("v1", [publish(workspace, "win-demo-v1.zip", b"fresh")], "", False)

    [result] = synchronizer(workspace, release).run().results

    assert result.status is SyncStatus.CREATED
    [created] = json.loads((workspace / "mods" / "demo.json").read_text(encoding="utf-8"))[
        "files"
    ]
    assert (created["size"], created["sha256"]) == (5, sha256(b"fresh"))


def test_recently_checked_mod_is_not_checked_again(workspace: Path) -> None:
    write_definition(
        workspace, {"tp2": "demo", "games": ["bg2ee"], "links": {"homepage": REPOSITORY}}
    )
    synchronizer(workspace, None).run()

    deferred = synchronizer(workspace, None)
    stats = deferred.run()

    assert deferred.github_processor.requests == []
    assert stats.count_checks(SourceProvider.GITHUB, ConsultationOutcome.DEFERRED) == 1


class UnreachableProcessor(FixedReleaseProcessor):
    """GitHub client whose requests fail without reaching the rate limit."""

    def get_latest_release(
        self, owner: str, repo: str, include_prerelease: bool = False
    ) -> GitHubRelease | None:
        self.requests.append((owner, repo))
        raise GitHubUnavailableError("connection reset")


def test_failed_check_is_reported_apart_from_unchanged_mods(workspace: Path) -> None:
    write_definition(
        workspace, {"tp2": "demo", "games": ["bg2ee"], "links": {"homepage": REPOSITORY}}
    )
    failing = synchronizer(workspace, None)
    failing.github_processor = UnreachableProcessor(None)
    failing.github_source = GitHubSource(failing.github_processor)

    stats = failing.run()
    retried = synchronizer(workspace, None)
    retried.run()

    [(_, check)] = stats.source_checks
    assert check.outcome is ConsultationOutcome.FAILED
    assert check.finding is UpdateFinding.UNDETERMINED
    assert "demo (github): connection reset" in stats.get_source_report()
    assert retried.github_processor.requests == [("author", "demo")]


def test_release_check_tells_a_new_release_from_an_applied_one(workspace: Path) -> None:
    content = mod_archive("BACKUP ~weidu_external/backup/demo~\nVERSION ~v2~\n")
    release = GitHubRelease("v2", [publish(workspace, "demo-v2.zip", content)], "", False)
    write_definition(
        workspace,
        {
            "tp2": "demo",
            "version": "1",
            "games": ["bg2ee"],
            "links": {"homepage": REPOSITORY},
            "files": V1_FILES,
        },
    )

    first = synchronizer(workspace, release).run()
    second = synchronizer(workspace, release, always_check=True).run()

    [(_, new_release)] = first.source_checks
    [(_, applied_release)] = second.source_checks
    assert new_release.finding is UpdateFinding.NEW_PUBLICATION
    assert new_release.version.label == "v2"
    assert applied_release.finding is UpdateFinding.UNCHANGED


def test_provided_mod_never_takes_the_release_of_a_repository(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The LCC entry of the mod points to a fork of its provider
    monkeypatch.setattr(
        OfflineLCCSource,
        "MODS",
        {"demo": {"tp2": "demo", "games": ["bg2ee"], "links": {"homepage": REPOSITORY}}},
    )
    content = mod_archive("BACKUP ~weidu_external/backup/demo~\nVERSION ~fork~\n")
    release = GitHubRelease("fork", [publish(workspace, "demo-fork.zip", content)], "", False)
    definition_path = write_definition(
        workspace,
        {"tp2": "demo", "version": "1", "games": ["bg2ee"], "provided_by": "main"},
    )

    orchestrator = synchronizer(workspace, release)
    orchestrator.run()

    assert orchestrator.github_processor.requests == []
    assert json.loads(definition_path.read_text(encoding="utf-8"))["version"] == "1"
    assert not (workspace / "archives" / "demo-fork.zip").exists()


def test_rate_limit_stops_checks_and_leaves_mods_due(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        OfflineLCCSource,
        "MODS",
        {name: {"tp2": name, "games": ["bg2ee"]} for name in ("demo", "other")},
    )
    for name in ("demo", "other"):
        write_definition(
            workspace,
            {"tp2": name, "games": ["bg2ee"], "links": {"homepage": REPOSITORY}},
            name,
        )

    limited = synchronizer(workspace, None, rate_limited=True)
    stats = limited.run()
    retried = synchronizer(workspace, None)
    retried.run()

    assert limited.github_processor.requests == [("author", "demo")]
    assert stats.github_rate_limited
    assert stats.count_checks(SourceProvider.GITHUB, ConsultationOutcome.DEFERRED) == 2
    assert "rate limit" in stats.get_source_report()
    assert len(retried.github_processor.requests) == 2


def test_changed_archive_is_extracted_again_before_parsing(workspace: Path) -> None:
    extracted_dir = workspace / "extracted"
    old_content = mod_archive("VERSION ~v1~\n", {"old.tra": "@1 = ~Old~"})
    (workspace / "archives" / "win-demo.zip").write_bytes(old_content)
    SelectiveExtractor().extract_for_parsing(
        workspace / "archives" / "win-demo.zip", extracted_dir, "demo", sha256(old_content)
    )

    new_content = mod_archive("VERSION ~v2~\n", {"new.tra": "@1 = ~New~"})
    windows = publish(workspace, "win-demo.zip", new_content, digest=sha256(new_content))
    write_definition(
        workspace,
        {
            "tp2": "demo",
            "games": ["bg2ee"],
            "links": {"homepage": REPOSITORY},
            "files": V1_FILES,
        },
    )

    synchronizer(
        workspace,
        GitHubRelease("v2", [windows], "", False),
        extract=True,
    ).run()

    assert (extracted_dir / "demo" / "tra" / "new.tra").is_file()
    assert not (extracted_dir / "demo" / "tra" / "old.tra").exists()
    assert "v2" in (extracted_dir / "demo" / "demo.tp2").read_text(encoding="utf-8")


def test_up_to_date_extraction_is_kept(workspace: Path) -> None:
    content = mod_archive("VERSION ~v1~\n")
    archive_path = workspace / "archives" / "win-demo.zip"
    archive_path.write_bytes(content)
    extractor = SelectiveExtractor()
    extractor.extract_for_parsing(
        archive_path, workspace / "extracted", "demo", sha256(content)
    )
    tp2_path = workspace / "extracted" / "demo" / "demo.tp2"
    tp2_path.write_text("edited after extraction", encoding="utf-8")

    assert extractor.extract_for_parsing(
        archive_path, workspace / "extracted", "demo", sha256(content)
    )
    assert tp2_path.read_text(encoding="utf-8") == "edited after extraction"


def archive_with_code(workspace: Path) -> tuple[Path, str]:
    """Write a demo mod archive holding included WeiDU files and game resources."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("demo/demo.tp2", "VERSION ~v1~\n")
        for name in ("lib/always.tph", "lib/main.tpa", "lib/patch.TPP", "copy/sword.itm"):
            archive.writestr(f"demo/{name}", "content")
    content = buffer.getvalue()
    archive_path = workspace / "archives" / "win-demo.zip"
    archive_path.write_bytes(content)
    return archive_path, sha256(content)


def test_included_weidu_files_are_extracted_but_not_game_resources(workspace: Path) -> None:
    archive_path, digest = archive_with_code(workspace)
    mod_dir = workspace / "extracted" / "demo"

    assert SelectiveExtractor().extract_for_parsing(
        archive_path, workspace / "extracted", "demo", digest
    )

    assert (mod_dir / "lib" / "always.tph").is_file()
    assert (mod_dir / "lib" / "main.tpa").is_file()
    assert (mod_dir / "lib" / "patch.TPP").is_file()
    assert not (mod_dir / "copy").exists()


class RecordingTP2Source:
    def __init__(self) -> None:
        self.parsed: list[str] = []

    def extract(
        self,
        tp2_name: str,
        supported_games: set[str] | None = None,
        labels_language: str = "en_US",
    ) -> None:
        self.parsed.append(tp2_name)


def test_extraction_without_current_archive_is_not_read(workspace: Path) -> None:
    content = mod_archive("VERSION ~v1~\n")
    archive_path = workspace / "archives" / "win-demo.zip"
    archive_path.write_bytes(content)
    SelectiveExtractor().extract_for_parsing(
        archive_path, workspace / "extracted", "demo", sha256(content)
    )
    archive_path.unlink()
    unreachable = [
        {
            **V1_FILES[0],
            "filename": "win-demo.zip",
            "download": (workspace / "server" / "missing.zip").as_uri(),
        }
    ]
    write_definition(workspace, {"tp2": "demo", "games": ["bg2ee"], "files": unreachable})

    orchestrator = synchronizer(workspace, None, extract=True)
    orchestrator.tp2_source = RecordingTP2Source()
    orchestrator.run()

    assert orchestrator.tp2_source.parsed == []


@pytest.mark.parametrize(
    ("changes", "lost_file", "parsed"),
    [
        ({}, None, ["demo"]),
        ({}, "demo/tra/text.tra", []),
        ({"platforms": ["linux"]}, None, []),
    ],
    ids=["same archive", "incomplete extraction", "archive of another platform"],
)
def test_extraction_of_the_stored_archive_is_read_without_it(
    workspace: Path, changes: dict, lost_file: str | None, parsed: list[str]
) -> None:
    """The archive may have left the machine: the stored hash identifies its extraction."""
    content = mod_archive("VERSION ~v1~\n", {"text.tra": "@1 = ~Text~"})
    archive_path = workspace / "archives" / "win-demo.zip"
    archive_path.write_bytes(content)
    SelectiveExtractor().extract_for_parsing(
        archive_path, workspace / "extracted", "demo", sha256(content)
    )
    archive_path.unlink()
    if lost_file:
        (workspace / "extracted" / lost_file).unlink()
    described = {
        **V1_FILES[0],
        "filename": "win-demo.zip",
        "size": len(content),
        "sha256": sha256(content),
        "download": (workspace / "server" / "missing.zip").as_uri(),
        **changes,
    }
    write_definition(workspace, {"tp2": "demo", "games": ["bg2ee"], "files": [described]})

    orchestrator = synchronizer(workspace, None, extract=True)
    orchestrator.tp2_source = RecordingTP2Source()
    orchestrator.run()

    assert orchestrator.tp2_source.parsed == parsed


# ----------------------------------------------------------------------
# New mods without files
# ----------------------------------------------------------------------


@pytest.mark.usefixtures("new_github_mod")
def test_new_mod_whose_repository_publishes_nothing_is_skipped_and_checked_again(
    workspace: Path,
) -> None:
    stats = synchronizer(workspace, None).run()
    retried = synchronizer(workspace, None)
    retried.run()

    [result] = stats.results
    assert result.status is SyncStatus.SKIPPED
    assert stats.new_mods_not_created == [("demo", "No source provides files")]
    assert not (workspace / "mods" / "demo.json").exists()
    assert retried.github_processor.requests == [("author", "demo")]


@pytest.mark.usefixtures("new_github_mod")
def test_new_mod_whose_check_is_deferred_is_not_created(workspace: Path) -> None:
    stats = synchronizer(workspace, None, rate_limited=True).run()

    [result] = stats.results
    assert result.status is SyncStatus.DEFERRED
    assert stats.deferred == 1
    assert "Deferred: 1" in stats.get_summary()
    assert "demo: Source check deferred: rate limit" in stats.get_source_report()
    assert not (workspace / "mods" / "demo.json").exists()


@pytest.mark.usefixtures("new_github_mod")
def test_new_mod_whose_check_fails_is_an_error_and_not_created(workspace: Path) -> None:
    failing = synchronizer(workspace, None)
    failing.github_processor = UnreachableProcessor(None)
    failing.github_source = GitHubSource(failing.github_processor)

    stats = failing.run()

    [result] = stats.results
    assert (result.status, result.message) == (
        SyncStatus.ERROR,
        "Source check failed: connection reset",
    )
    assert stats.new_mods_not_created == []
    assert not (workspace / "mods" / "demo.json").exists()


@pytest.mark.usefixtures("new_github_mod")
def test_new_mod_without_files_is_created_when_kept(workspace: Path) -> None:
    [result] = synchronizer(workspace, None, skip_new_without_files=False).run().results

    assert result.status is SyncStatus.CREATED
    assert (workspace / "mods" / "demo.json").exists()


# ----------------------------------------------------------------------
# Archive linked directly by LCC
# ----------------------------------------------------------------------

# Latest release of a repository hosting several mods: none of its assets is the demo mod
SHARED_RELEASE = GitHubRelease(
    "large", [asset("S9Soundsets.7z", digest="soundsets")], "", False
)


def direct_lcc_mod(workspace: Path, monkeypatch: pytest.MonkeyPatch, content: bytes) -> str:
    """LCC lists the demo mod with an archive hosted by a shared repository; return its link."""
    path = workspace / "server" / "demo.zip"
    path.write_bytes(content)
    link = path.as_uri()
    monkeypatch.setattr(
        OfflineLCCSource,
        "MODS",
        {
            "demo": {
                "tp2": "demo",
                "games": ["bg2ee"],
                "links": {"homepage": REPOSITORY},
                "files": [{"filename": "demo.zip", "download": link}],
            }
        },
    )
    return link


def test_archive_linked_directly_is_downloaded_without_checking_the_repository(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = direct_lcc_mod(workspace, monkeypatch, b"direct")

    orchestrator = synchronizer(workspace, SHARED_RELEASE, always_check=True)
    [result] = orchestrator.run().results

    assert (result.status, result.source) == (SyncStatus.CREATED, SourceKind.DIRECT)
    assert orchestrator.github_processor.requests == []
    definition = json.loads((workspace / "mods" / "demo.json").read_text(encoding="utf-8"))
    assert definition["files"] == [
        {"filename": "demo.zip", "size": 6, "sha256": sha256(b"direct"), "download": link}
    ]


def test_archive_linked_directly_replaces_the_files_of_another_mod(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = direct_lcc_mod(workspace, monkeypatch, b"direct")
    definition_path = write_definition(
        workspace,
        {
            "tp2": "demo",
            "version": "large",
            "games": ["bg2ee"],
            "links": {"homepage": REPOSITORY},
            "files": release_files(SHARED_RELEASE.assets),
        },
    )

    synchronizer(workspace, SHARED_RELEASE, always_check=True).run()

    files = json.loads(definition_path.read_text(encoding="utf-8"))["files"]
    assert [entry["download"] for entry in files] == [link]


def test_archive_linked_directly_takes_the_version_of_its_tp2(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    direct_lcc_mod(
        workspace,
        monkeypatch,
        mod_archive("BACKUP ~weidu_external/backup/demo~\nVERSION ~v3~\n"),
    )

    [result] = synchronizer(workspace, SHARED_RELEASE, extract=True).run().results

    definition = json.loads((workspace / "mods" / "demo.json").read_text(encoding="utf-8"))
    assert definition["version"] == result.version
    assert "3" in definition["version"]


def test_archive_that_cannot_be_extracted_creates_no_definition(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Downloaded, but refused by the extraction: a member would leave its destination
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("demo/demo.tp2", "VERSION ~v1~\n")
        archive.writestr("../evil.txt", "payload")
    direct_lcc_mod(workspace, monkeypatch, buffer.getvalue())

    [result] = synchronizer(workspace, SHARED_RELEASE, extract=True).run().results

    assert (result.status, result.reason) == (
        SyncStatus.ERROR,
        SyncReason.ARCHIVE_NOT_EXTRACTED,
    )
    assert result.reason_arguments == {"archive": "demo.zip"}
    assert not (workspace / "mods" / "demo.json").exists()


NON_WEIDU_ID = "bws-nwd-1"


def non_weidu_lcc_mod(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> bytes:
    """LCC lists a non-WeiDU mod whose archive holds game files only; return the archive."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("Gear script/scripts/keepgear.bs", "script")
    content = buffer.getvalue()
    path = workspace / "server" / "gear.7z.zip"
    path.write_bytes(content)
    monkeypatch.setattr(
        OfflineLCCSource,
        "MODS",
        {
            NON_WEIDU_ID: {
                "name": "Gear script",
                "tp2": "",
                "weidu": False,
                "games": ["bg2ee"],
                "files": [{"filename": "gear.7z.zip", "download": path.as_uri()}],
            }
        },
    )
    return content


def test_non_weidu_archive_is_described_without_being_extracted(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = non_weidu_lcc_mod(workspace, monkeypatch)

    [result] = synchronizer(workspace, SHARED_RELEASE, extract=True).run().results

    assert result.status is SyncStatus.CREATED
    definition = json.loads(
        (workspace / "mods" / f"{NON_WEIDU_ID}.json").read_text(encoding="utf-8")
    )
    [archive] = definition["files"]
    assert (archive["filename"], archive["size"], archive["sha256"]) == (
        "gear.7z.zip",
        len(content),
        sha256(content),
    )
    assert not any((workspace / "extracted").iterdir())


def test_non_weidu_copy_rule_naming_no_file_is_reported_and_the_definition_written(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    non_weidu_lcc_mod(workspace, monkeypatch)
    rules = [{"from": "scripts", "to": "scripts"}, {"from": "Portraits HD", "to": "portraits"}]
    write_definition(
        workspace,
        {
            "name": "Gear script",
            "tp2": "",
            "weidu": False,
            "games": ["bg2ee"],
            "components": {"0": {"type": "std", "copy": rules}},
        },
        NON_WEIDU_ID,
    )

    [result] = synchronizer(workspace, SHARED_RELEASE, extract=True).run().results

    assert result.status is SyncStatus.UPDATED
    assert result.findings_of(ReviewKind.COPY_RULE_UNMATCHED) == [
        ReviewFinding(
            ReviewKind.COPY_RULE_UNMATCHED,
            {"component": "0", "rule": "Portraits HD -> portraits"},
        )
    ]
    definition = json.loads(
        (workspace / "mods" / f"{NON_WEIDU_ID}.json").read_text(encoding="utf-8")
    )
    assert definition["components"]["0"]["copy"] == rules
    assert definition["files"][0]["filename"] == "gear.7z.zip"


def test_archive_linked_directly_is_unchanged_on_the_next_synchronization(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    direct_lcc_mod(workspace, monkeypatch, b"direct")
    synchronizer(workspace, SHARED_RELEASE, always_check=True).run()

    [result] = synchronizer(workspace, SHARED_RELEASE, always_check=True).run().results

    assert (result.status, result.source) == (SyncStatus.UNCHANGED, SourceKind.DIRECT)


# ----------------------------------------------------------------------
# Comparison of a release with the default branch
# ----------------------------------------------------------------------


class AnsweringProcessor(GitHubProcessor):
    """GitHub client answering every API request with a fixed JSON answer."""

    def __init__(self, answer: dict[str, Any] | None) -> None:
        super().__init__()
        self.answer = answer
        self.paths: list[str] = []

    def _api_get(self, path: str) -> dict[str, Any] | None:
        self.paths.append(path)
        return self.answer


def test_comparison_with_default_branch_takes_renamed_files_under_both_names() -> None:
    processor = AnsweringProcessor(
        {
            "ahead_by": 2,
            "files": [
                {"filename": "demo/new.tpa", "previous_filename": "demo/old.tph"},
                {"filename": "README.md"},
            ],
        }
    )

    comparison = processor.compare_with_default_branch("author", "demo", "v 2")

    assert processor.paths == ["repos/author/demo/compare/v%202...HEAD"]
    assert comparison == GitHubComparison(
        ahead_by=2, files=("demo/new.tpa", "demo/old.tph", "README.md"), truncated=False
    )


def test_comparison_listing_the_maximum_of_files_is_truncated() -> None:
    files = [{"filename": f"doc{index}.md"} for index in range(300)]

    comparison = AnsweringProcessor(
        {"ahead_by": 1, "files": files}
    ).compare_with_default_branch("author", "demo", "v2")

    assert comparison is not None and comparison.truncated


def test_comparison_with_an_unknown_tag_is_none() -> None:
    assert AnsweringProcessor(None).compare_with_default_branch("author", "demo", "v2") is None
