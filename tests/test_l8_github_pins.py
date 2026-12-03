"""L8: mods downloaded from a GitHub commit, pinned or without release, follow their branch;
mods pinned to an archive link keep it."""

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from typing import Any

import pytest

from core.mod_definition.DefinitionMerger import DefinitionMerger
from tests.conftest import OfflineLCCSource, sha256
from util.mod_sync.models.sync_result import (
    ReviewFinding,
    ReviewKind,
    SourceKind,
    SyncConfig,
    SyncStatus,
)
from util.mod_sync.orchestrator import ModSyncOrchestrator
from util.mod_sync.processors.github_processor import (
    GitHubAsset,
    GitHubCommit,
    GitHubProcessor,
    GitHubRelease,
)
from util.mod_sync.sources.archive_source import ArchiveSource
from util.mod_sync.sources.github_recipes import (
    DirectPin,
    GitHubRecipe,
    GitHubRecipes,
    RecipeMode,
    stored_reference,
)
from util.mod_sync.sources.github_source import GitHubPinError, GitHubSource

# Test archives are not real ones: they are never extracted
pytestmark = pytest.mark.usefixtures("skipped_extraction")

PLATFORM = "windows"
REPOSITORY = "https://github.com/author/demo"
OLD_SHA = "a" * 40
NEW_SHA = "b" * 40
OLD_DATE = datetime(2026, 1, 10, tzinfo=timezone.utc)
NEW_DATE = datetime(2026, 3, 1, tzinfo=timezone.utc)


class FakeGitHub(GitHubProcessor):
    """GitHub serving fixed commits and release, with commit archives in a local directory."""

    def __init__(
        self,
        server_dir: Path,
        commits: dict[str, GitHubCommit],
        release: GitHubRelease | None = None,
        default_branch: str | None = None,
    ):
        super().__init__()
        self.server_dir = server_dir
        self.commits = commits
        self.release = release
        self.default_branch = default_branch
        self.commit_requests: list[str] = []
        self.repository_requests: list[tuple[str, str]] = []

    def is_github_link(self, url: str) -> bool:
        return url.startswith(self.server_dir.as_uri()) or super().is_github_link(url)

    def get_default_branch(self, owner: str, repo: str) -> str | None:
        self.repository_requests.append((owner, repo))
        return self.default_branch

    def get_commit(self, owner: str, repo: str, ref: str) -> GitHubCommit | None:
        self.repository_requests.append((owner, repo))
        self.commit_requests.append(ref)
        return self.commits.get(ref) or next(
            (commit for commit in self.commits.values() if commit.sha.startswith(ref)), None
        )

    def get_latest_release(
        self, owner: str, repo: str, include_prerelease: bool = False
    ) -> GitHubRelease | None:
        self.repository_requests.append((owner, repo))
        return self.release

    def compare_with_default_branch(self, owner: str, repo: str, base: str) -> None:
        return None

    def commit_archive(self, owner: str, repo: str, sha: str) -> tuple[str, str]:
        self.repository_requests.append((owner, repo))
        filename = f"{repo}-{sha}.zip"
        return filename, (self.server_dir / filename).as_uri()


@pytest.fixture
def workspace(tmp_path: Path, offline_lcc: type[OfflineLCCSource]) -> Path:
    for name in ("mods", "archives", "server"):
        (tmp_path / name).mkdir()
    return tmp_path


def serve_commit(workspace: Path, sha: str, content: bytes) -> None:
    (workspace / "server" / f"demo-{sha}.zip").write_bytes(content)


def write_definition(workspace: Path, **fields: Any) -> Path:
    path = workspace / "mods" / "demo.json"
    definition = {
        "tp2": "demo",
        "version": "1",
        "games": ["bg2ee"],
        "links": {"homepage": REPOSITORY},
        **fields,
    }
    path.write_text(json.dumps(definition), encoding="utf-8")
    return path


def synchronizer(workspace: Path, github: FakeGitHub, **options: Any) -> ModSyncOrchestrator:
    config = SyncConfig(
        definitions_dir=workspace / "mods",
        archives_dir=workspace / "archives",
        source_checks_file=workspace / "source_checks.json",
        github_recipes_file=workspace / "github_recipes.json",
        **options,
    )
    orchestrator = ModSyncOrchestrator(config)
    # No delay between two checks of a source
    orchestrator.source_checks.intervals.clear()
    orchestrator.archive_source = ArchiveSource(workspace / "archives", PLATFORM)
    orchestrator.github_processor = github
    orchestrator.github_source = GitHubSource(github)
    return orchestrator


def recipes(workspace: Path) -> GitHubRecipes:
    return GitHubRecipes(workspace / "github_recipes.json")


def master_recipe(sha: str = OLD_SHA, date: datetime = OLD_DATE) -> GitHubRecipe:
    return GitHubRecipe(RecipeMode.BRANCH, sha, date, "master")


# ----------------------------------------------------------------------
# Pinning
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("master", ("master", None)),
        ("a1b2c3d", (None, "a1b2c3d")),
        ("dev@a1b2c3d", ("dev", "a1b2c3d")),
    ],
)
def test_pin_reference_names_a_branch_a_commit_or_both(ref: str, expected: tuple) -> None:
    assert GitHubRecipe.parse_ref(ref) == expected


def test_pinning_a_branch_records_its_last_commit(workspace: Path) -> None:
    write_definition(workspace)
    github = FakeGitHub(workspace / "server", {"master": GitHubCommit(OLD_SHA, OLD_DATE)})

    recipe = synchronizer(workspace, github).pin("Demo", "master")

    assert recipe == master_recipe()
    assert recipe.version == "master@aaaaaaa"
    assert recipes(workspace).get("demo") == recipe


def test_pinning_a_commit_of_a_branch_stays_on_it(workspace: Path) -> None:
    write_definition(workspace)
    github = FakeGitHub(workspace / "server", {"x": GitHubCommit(OLD_SHA, OLD_DATE)})

    recipe = synchronizer(workspace, github).pin("demo", "master@aaaaaaa")

    assert (recipe.mode, recipe.commit, recipe.version) == (
        RecipeMode.COMMIT,
        OLD_SHA,
        "master@aaaaaaa",
    )


def test_unknown_reference_is_refused_and_nothing_recorded(workspace: Path) -> None:
    write_definition(workspace)
    github = FakeGitHub(workspace / "server", {})

    with pytest.raises(GitHubPinError):
        synchronizer(workspace, github).pin("demo", "missing-branch")
    assert recipes(workspace).get("demo") is None


@pytest.mark.parametrize("ref", ["master", OLD_SHA, f"master@{OLD_SHA}"])
def test_repository_override_survives_reload_and_supplies_the_archive(
    workspace: Path,
    ref: str,
) -> None:
    definition_path = write_definition(workspace)
    content = b"fork archive"
    (workspace / "server" / f"fork-{OLD_SHA}.zip").write_bytes(content)
    github = FakeGitHub(workspace / "server", {"master": GitHubCommit(OLD_SHA, OLD_DATE)})

    synchronizer(workspace, github).pin("demo", f"https://github.com/maintainer/fork#{ref}")
    stats = synchronizer(workspace, github).run()

    assert stats.errors == 0
    assert set(github.repository_requests) == {("maintainer", "fork")}
    assert recipes(workspace).get("demo").repository == "https://github.com/maintainer/fork"
    definition = json.loads(definition_path.read_text(encoding="utf-8"))
    assert definition["files"][0]["filename"] == f"fork-{OLD_SHA}.zip"
    assert definition["files"][0]["sha256"] == sha256(content)
    assert definition["links"]["homepage"] == REPOSITORY


def test_repinning_without_url_keeps_repository_and_branch_advancement(
    workspace: Path,
) -> None:
    write_definition(workspace, links={})
    github = FakeGitHub(workspace / "server", {"master": GitHubCommit(OLD_SHA, OLD_DATE)})
    synchronizer(workspace, github).pin("demo", "https://github.com/maintainer/fork#master")
    github.commits = {"develop": GitHubCommit(NEW_SHA, NEW_DATE)}
    (workspace / "server" / f"fork-{NEW_SHA}.zip").write_bytes(b"updated fork")

    synchronizer(workspace, github).pin("demo", "develop")
    synchronizer(workspace, github).run()

    recipe = recipes(workspace).get("demo")
    assert (recipe.repository, recipe.branch, recipe.commit) == (
        "https://github.com/maintainer/fork",
        "develop",
        NEW_SHA,
    )
    assert set(github.repository_requests) == {("maintainer", "fork")}


@pytest.mark.parametrize(
    "ref",
    [
        "https://example.com/owner/repo#master",
        "https://github.com/owner/repo#",
        "https://github.com/owner/repo/tree/master#master",
        "https://github.com/owner/repo#unknown",
    ],
)
def test_invalid_repository_pin_preserves_existing_recipe(workspace: Path, ref: str) -> None:
    write_definition(workspace)
    recipes(workspace).set("demo", master_recipe())
    github = FakeGitHub(workspace / "server", {})

    with pytest.raises(GitHubPinError):
        synchronizer(workspace, github).pin("demo", ref)

    assert recipes(workspace).get("demo") == master_recipe()


@pytest.mark.parametrize(
    ("ref", "expected_reference"),
    [
        ("master", "master"),
        ("aaaaaaa", OLD_SHA),
        ("master@aaaaaaa", f"master@{OLD_SHA}"),
        (
            "https://github.com/maintainer/fork#master",
            "https://github.com/maintainer/fork#master",
        ),
        ("https://example.org/files/demo.7z", "https://example.org/files/demo.7z"),
    ],
)
def test_reference_of_a_pin_designates_it_again(
    workspace: Path, ref: str, expected_reference: str
) -> None:
    write_definition(workspace)
    github = FakeGitHub(workspace / "server", {"master": GitHubCommit(OLD_SHA, OLD_DATE)})
    synchronizer(workspace, github).pin("demo", ref)
    pinned = recipes(workspace).get("demo") or recipes(workspace).direct_pin("demo")

    reference = recipes(workspace).reference("demo")
    synchronizer(workspace, github).pin("demo", reference)

    assert reference == expected_reference
    assert (recipes(workspace).get("demo") or recipes(workspace).direct_pin("demo")) == pinned


def test_listed_mods_show_the_reference_they_are_pinned_with(workspace: Path) -> None:
    write_definition(workspace)
    github = FakeGitHub(workspace / "server", {})
    orchestrator = synchronizer(workspace, github)

    unpinned_entry = orchestrator.list_mods()[0]
    recipes(workspace).set("demo", master_recipe())
    pinned_entry = synchronizer(workspace, github).list_mods()[0]

    assert unpinned_entry.pin is None
    assert pinned_entry.pin == "master"


# ----------------------------------------------------------------------
# Synchronization of a pinned mod
# ----------------------------------------------------------------------


def test_branch_recipe_moves_to_the_last_commit_and_warns(
    workspace: Path, caplog: pytest.LogCaptureFixture
) -> None:
    content = b"archive of the new commit"
    serve_commit(workspace, NEW_SHA, content)
    definition_path = write_definition(
        workspace, files=[{"filename": f"demo-{OLD_SHA}.zip", "size": 1}]
    )
    recipes(workspace).set("demo", master_recipe())
    github = FakeGitHub(workspace / "server", {"master": GitHubCommit(NEW_SHA, NEW_DATE)})

    with caplog.at_level(logging.WARNING):
        stats = synchronizer(workspace, github).run()

    assert [result.status for result in stats.results] == [SyncStatus.UPDATED]
    definition = json.loads(definition_path.read_text(encoding="utf-8"))
    assert definition["version"] == "master@bbbbbbb"
    assert [
        (entry["filename"], entry["size"], entry["sha256"]) for entry in definition["files"]
    ] == [(f"demo-{NEW_SHA}.zip", len(content), sha256(content))]
    assert recipes(workspace).get("demo") == master_recipe(NEW_SHA, NEW_DATE)
    assert stats.github_pins_advanced == [("demo", "master@aaaaaaa", "master@bbbbbbb")]
    [result] = stats.results
    assert (result.source, result.version) == (SourceKind.PIN, "master@bbbbbbb")
    assert [finding.kind for finding in result.review_findings] == [ReviewKind.PIN_MOVED]
    assert "moved to master@bbbbbbb" in caplog.text


def test_release_published_after_the_pinned_commit_is_reported(
    workspace: Path, caplog: pytest.LogCaptureFixture
) -> None:
    serve_commit(workspace, OLD_SHA, b"pinned")
    write_definition(workspace)
    recipes(workspace).set("demo", GitHubRecipe(RecipeMode.COMMIT, OLD_SHA, OLD_DATE, "master"))
    release = GitHubRelease(
        "v5",
        [GitHubAsset("demo-v5.zip", f"{REPOSITORY}/v5.zip", 3)],
        "2026-02-01T00:00:00Z",
        False,
    )
    github = FakeGitHub(workspace / "server", {}, release)

    with caplog.at_level(logging.WARNING):
        stats = synchronizer(workspace, github).run()

    assert github.commit_requests == []
    assert stats.github_releases_after_pin == [("demo", "v5", "2026-02-01", "master@aaaaaaa")]
    assert "release v5 published on 2026-02-01" in caplog.text
    assert "Releases Published After The Pinned Commit" in stats.get_source_report()


def test_release_older_than_the_pinned_commit_is_not_reported(workspace: Path) -> None:
    serve_commit(workspace, OLD_SHA, b"pinned")
    write_definition(workspace)
    recipes(workspace).set("demo", GitHubRecipe(RecipeMode.COMMIT, OLD_SHA, OLD_DATE))
    release = GitHubRelease("v4", [], "2025-12-01T00:00:00Z", False)

    stats = synchronizer(workspace, FakeGitHub(workspace / "server", {}, release)).run()

    assert stats.github_releases_after_pin == []


def test_commit_archive_that_cannot_be_downloaded_leaves_everything_unchanged(
    workspace: Path,
) -> None:
    definition_path = write_definition(
        workspace, files=[{"filename": f"demo-{OLD_SHA}.zip", "size": 1}]
    )
    stored = definition_path.read_text(encoding="utf-8")
    recipes(workspace).set("demo", master_recipe())
    github = FakeGitHub(workspace / "server", {"master": GitHubCommit(NEW_SHA, NEW_DATE)})

    stats = synchronizer(workspace, github).run()

    assert [result.status for result in stats.results] == [SyncStatus.ERROR]
    assert definition_path.read_text(encoding="utf-8") == stored
    assert recipes(workspace).get("demo") == master_recipe()
    assert not (workspace / "source_checks.json").exists()


def test_unpinned_mod_uses_its_latest_release_again(workspace: Path) -> None:
    write_definition(workspace)
    recipes(workspace).set("demo", master_recipe())
    (workspace / "server" / "demo-v5.zip").write_bytes(b"v5")
    asset = GitHubAsset("demo-v5.zip", (workspace / "server" / "demo-v5.zip").as_uri(), 2)
    github = FakeGitHub(
        workspace / "server", {}, GitHubRelease("v5", [asset], "2026-02-01T00:00:00Z", False)
    )
    orchestrator = synchronizer(workspace, github)

    assert orchestrator.unpin("demo")
    orchestrator.run()

    definition = json.loads((workspace / "mods" / "demo.json").read_text(encoding="utf-8"))
    assert (definition["version"], definition["files"][0]["filename"]) == ("5", "demo-v5.zip")


@pytest.mark.parametrize("reference", ["master@aaaaaaa", "commit@aaaaaaa"])
def test_pinned_version_includes_the_authors_tp2_version(reference: str) -> None:
    merger = DefinitionMerger("demo")
    merger.add_source("pin", {"version": reference})
    merger.add_source("tp2", {"version": "v4.4"})

    assert merger.merge({"version": "v4.3 (master@bbbbbbb)"})["version"] == (
        f"v4.4 ({reference})"
    )


def test_pinned_version_keeps_the_stored_tp2_version_when_the_tp2_is_not_parsed() -> None:
    merger = DefinitionMerger("demo")
    merger.add_source("pin", {"version": "master@bbbbbbb"})

    assert merger.merge({"version": "4.5.1 (master@aaaaaaa)"})["version"] == (
        "4.5.1 (master@bbbbbbb)"
    )


@pytest.mark.parametrize("tp2_version", [None, ""])
def test_pin_without_tp2_version_does_not_use_a_release_version(
    tp2_version: str | None,
) -> None:
    merger = DefinitionMerger("demo")
    merger.add_source("pin", {"version": "master@aaaaaaa"})
    merger.add_source("tp2", {"version": tp2_version})
    merger.add_source("lcc", {"version": "19"})

    assert merger.merge({"version": "18"})["version"] == "master@aaaaaaa"


# ----------------------------------------------------------------------
# Repository without release, served from its default branch
# ----------------------------------------------------------------------


def unreleased_github(
    workspace: Path, sha: str = NEW_SHA, date: datetime = NEW_DATE
) -> FakeGitHub:
    return FakeGitHub(workspace / "server", {"main": GitHubCommit(sha, date)}, None, "main")


def test_mod_without_release_takes_the_last_commit_of_its_default_branch(
    workspace: Path,
) -> None:
    content = b"archive of the default branch"
    serve_commit(workspace, NEW_SHA, content)
    definition_path = write_definition(workspace)

    stats = synchronizer(workspace, unreleased_github(workspace)).run()

    assert [result.status for result in stats.results] == [SyncStatus.UPDATED]
    definition = json.loads(definition_path.read_text(encoding="utf-8"))
    assert definition["version"] == "main@bbbbbbb"
    assert [
        (entry["filename"], entry["size"], entry["sha256"]) for entry in definition["files"]
    ] == [(f"demo-{NEW_SHA}.zip", len(content), sha256(content))]
    assert stats.github_branch_heads == [("demo", None, "main@bbbbbbb")]
    assert not (workspace / "github_recipes.json").exists()
    # A first commit has nothing to compare with: nothing to review
    [result] = stats.results
    assert (result.source, result.review_findings) == (SourceKind.BRANCH, [])


def test_new_commit_of_the_default_branch_is_followed_and_reported(workspace: Path) -> None:
    serve_commit(workspace, NEW_SHA, b"new commit")
    definition_path = write_definition(
        workspace,
        version="4.5.1 (main@aaaaaaa)",
        files=[
            {
                "filename": f"demo-{OLD_SHA}.zip",
                "size": 1,
                "download": (workspace / "server" / f"demo-{OLD_SHA}.zip").as_uri(),
            }
        ],
    )

    stats = synchronizer(workspace, unreleased_github(workspace)).run()

    definition = json.loads(definition_path.read_text(encoding="utf-8"))
    assert definition["version"] == "4.5.1 (main@bbbbbbb)"
    assert "demo: main@aaaaaaa → main@bbbbbbb" in stats.get_source_report()
    [result] = stats.results
    assert result.review_findings == [
        ReviewFinding(
            ReviewKind.BRANCH_MOVED, {"previous": "main@aaaaaaa", "current": "main@bbbbbbb"}
        )
    ]


def test_release_published_later_replaces_the_default_branch(workspace: Path) -> None:
    serve_commit(workspace, NEW_SHA, b"branch")
    definition_path = write_definition(workspace)
    github = unreleased_github(workspace)
    synchronizer(workspace, github).run()

    (workspace / "server" / "demo-v5.zip").write_bytes(b"v5")
    asset = GitHubAsset("demo-v5.zip", (workspace / "server" / "demo-v5.zip").as_uri(), 2)
    github.release = GitHubRelease("v5", [asset], "2026-04-01T00:00:00Z", False)
    stats = synchronizer(workspace, github).run()

    definition = json.loads(definition_path.read_text(encoding="utf-8"))
    assert (definition["version"], definition["files"][0]["filename"]) == ("5", "demo-v5.zip")
    assert stats.github_branch_heads == []
    assert not (workspace / "github_recipes.json").exists()


def test_files_served_by_another_host_are_kept_without_release(workspace: Path) -> None:
    definition_path = write_definition(
        workspace,
        files=[{"filename": "demo.zip", "size": 1, "download": "https://example.org/demo.zip"}],
    )
    github = unreleased_github(workspace)

    stats = synchronizer(workspace, github).run()

    [(_, check)] = stats.source_checks
    assert check.explanation == "no release"
    assert github.commit_requests == []
    definition = json.loads(definition_path.read_text(encoding="utf-8"))
    assert (definition["version"], definition["files"][0]["download"]) == (
        "1",
        "https://example.org/demo.zip",
    )


def test_repository_without_commit_has_no_release(workspace: Path) -> None:
    definition_path = write_definition(workspace)
    github = FakeGitHub(workspace / "server", {}, None, "main")

    stats = synchronizer(workspace, github).run()

    [(_, check)] = stats.source_checks
    assert check.explanation == "no release"
    assert stats.github_branch_heads == []
    definition = json.loads(definition_path.read_text(encoding="utf-8"))
    assert (definition["version"], definition["files"]) == ("1", [])


@pytest.mark.parametrize(
    ("version", "reference"),
    [
        ("main@a1b2c3d", "main@a1b2c3d"),
        ("4.5.1 (feature/x@a1b2c3d)", "feature/x@a1b2c3d"),
        ("4.5.1", None),
        ("v2 (beta)", None),
        ("(main@a1b2c3d)", None),
        (None, None),
    ],
)
def test_stored_version_shows_the_reference_of_its_commit(
    version: str | None, reference: str | None
) -> None:
    assert stored_reference(version) == reference


# ----------------------------------------------------------------------
# Mod pinned to an archive link
# ----------------------------------------------------------------------


def serve_file(workspace: Path, filename: str, content: bytes) -> str:
    path = workspace / "server" / filename
    path.write_bytes(content)
    return path.as_uri()


def released_github(workspace: Path) -> FakeGitHub:
    """GitHub publishing a release the archive link pin must ignore."""
    asset = GitHubAsset("demo-v5.zip", serve_file(workspace, "demo-v5.zip", b"v5"), 2)
    return FakeGitHub(
        workspace / "server", {}, GitHubRelease("v5", [asset], "2026-02-01T00:00:00Z", False)
    )


@pytest.mark.parametrize(
    "url",
    [
        f"{REPOSITORY}/releases/download/v1/demo-v1.zip",
        f"{REPOSITORY}/archive/refs/tags/v1.zip",
        "https://example.org/files/demo%20v1.7z",
    ],
)
def test_archive_link_is_pinned_without_consulting_github(workspace: Path, url: str) -> None:
    write_definition(workspace)
    recipes(workspace).set("demo", master_recipe())
    github = FakeGitHub(workspace / "server", {})

    pin = synchronizer(workspace, github).pin("demo", url)

    assert pin == DirectPin(url)
    assert recipes(workspace).direct_pin("demo") == pin
    assert recipes(workspace).get("demo") is None
    assert github.repository_requests == []


def test_repository_page_without_reference_is_refused(workspace: Path) -> None:
    write_definition(workspace)
    recipes(workspace).set("demo", master_recipe())

    with pytest.raises(GitHubPinError):
        synchronizer(workspace, FakeGitHub(workspace / "server", {})).pin("demo", REPOSITORY)

    assert recipes(workspace).get("demo") == master_recipe()


def test_pinned_archive_link_replaces_the_files_and_ignores_the_release(
    workspace: Path,
) -> None:
    content = b"archive chosen by hand"
    url = serve_file(workspace, "demo-hand.zip", content)
    definition_path = write_definition(
        workspace, files=[{"filename": "demo-v1.zip", "size": 1, "sha256": "0" * 64}]
    )
    recipes(workspace).set("demo", DirectPin(url))
    github = released_github(workspace)

    stats = synchronizer(workspace, github).run()

    assert [result.status for result in stats.results] == [SyncStatus.UPDATED]
    definition = json.loads(definition_path.read_text(encoding="utf-8"))
    assert [
        (entry["filename"], entry["size"], entry["sha256"], entry["download"])
        for entry in definition["files"]
    ] == [("demo-hand.zip", len(content), sha256(content), url)]
    assert github.repository_requests == []
    [result] = stats.results
    assert (result.source, result.review_findings) == (SourceKind.DIRECT_PIN, [])


def test_files_of_a_pinned_archive_link_never_change_and_other_lcc_links_are_reported(
    workspace: Path,
    offline_lcc: type[OfflineLCCSource],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    url = serve_file(workspace, "demo-hand.zip", b"archive chosen by hand")
    recipes(workspace).set("demo", DirectPin(url))
    definition_path = write_definition(workspace)
    synchronizer(workspace, released_github(workspace)).run()
    stored = definition_path.read_text(encoding="utf-8")

    lcc_links = [url, "https://example.org/demo-lcc.zip", "https://mirror.org/demo.rar"]
    lcc_mod = {
        "tp2": "demo",
        "games": ["bg2ee"],
        "files": [{"filename": "demo-lcc.zip", "download": lcc_links[1]}],
        "archive_links": lcc_links,
    }
    monkeypatch.setattr(offline_lcc, "MODS", {"demo": lcc_mod})
    with caplog.at_level(logging.WARNING):
        stats = synchronizer(workspace, released_github(workspace)).run()

    assert definition_path.read_text(encoding="utf-8") == stored
    other_links = ", ".join(lcc_links[1:])
    assert stats.direct_pins_with_other_lcc_archives == [("demo", other_links)]
    assert f"demo: LCC links {other_links}" in stats.get_source_report()
    assert "check them by hand" in caplog.text


def test_unpinned_archive_link_uses_the_sources_again(workspace: Path) -> None:
    url = serve_file(workspace, "demo-hand.zip", b"archive chosen by hand")
    write_definition(workspace)
    recipes(workspace).set("demo", DirectPin(url))
    orchestrator = synchronizer(workspace, released_github(workspace))

    assert orchestrator.unpin("demo")
    orchestrator.run()

    definition = json.loads((workspace / "mods" / "demo.json").read_text(encoding="utf-8"))
    assert [entry["filename"] for entry in definition["files"]] == ["demo-v5.zip"]
