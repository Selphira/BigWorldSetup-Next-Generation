"""Latest GitHub release of a mod, or else last commit of its default branch, as definition
file entries and source check."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import PurePosixPath
from typing import Any

from core.NonWeiDUPackager import NON_WEIDU_GAME_EXTENSIONS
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
from util.mod_sync.processors.github_processor import (
    GitHubAsset,
    GitHubComparison,
    GitHubProcessor,
    GitHubRelease,
    GitHubUnavailableError,
)
from util.mod_sync.sources.archive_source import ALL_PLATFORMS
from util.mod_sync.sources.github_recipes import GitHubRecipe, RecipeMode

logger = logging.getLogger(__name__)

# Extensions of the WeiDU sources of a mod: its installation and its texts
WEIDU_SOURCE_EXTENSIONS = frozenset({"tp2", "tpa", "tph", "tpp", "tra", "d", "baf"})

# Changes of the default branch worth a release: what the game or WeiDU reads,
# not the readme, the screenshots or the continuous integration of the repository
INSTALLED_EXTENSIONS = NON_WEIDU_GAME_EXTENSIONS | WEIDU_SOURCE_EXTENSIONS


@dataclass(frozen=True, slots=True)
class GitHubBranchAhead:
    """Default branch changing installed files since the latest release.

    Attributes:
        commits: Commits of the branch missing from the release, whatever they change
        compare_url: Page listing the changes since the release
    """

    commits: int
    compare_url: str


@dataclass(frozen=True, slots=True)
class GitHubUpdate:
    """Latest release of a mod repository.

    Attributes:
        branch_ahead: Changes of the default branch the release lacks, None when
            it lacks none worth a review or the comparison was not answered
    """

    repository: str
    tag_name: str
    files: list[dict[str, Any]]
    branch_ahead: GitHubBranchAhead | None = None

    @property
    def version(self) -> str:
        return self.tag_name.lstrip("vV")

    def describe(
        self, identity: SourceIdentity, stored_definition: dict[str, Any] | None
    ) -> SourceCheck:
        """Return the check this release establishes against the stored definition."""
        return _answered_check(
            identity,
            AnnouncedVersion(self.tag_name, "github:release"),
            self.version,
            self.files,
            stored_definition,
        )


@dataclass(frozen=True, slots=True)
class GitHubPinnedUpdate:
    """Commit a pinned mod is now downloaded from, with what deserves review."""

    repository: str
    recipe: GitHubRecipe
    previous: GitHubRecipe
    newer_release: GitHubRelease | None
    files: list[dict[str, Any]]

    @property
    def advanced(self) -> bool:
        return self.recipe.commit != self.previous.commit

    def describe(
        self, identity: SourceIdentity, stored_definition: dict[str, Any] | None
    ) -> SourceCheck:
        """Return the check this commit establishes against the stored definition."""
        return _answered_check(
            identity,
            AnnouncedVersion(self.recipe.version, "github:commit"),
            self.recipe.version,
            self.files,
            stored_definition,
        )


@dataclass(frozen=True, slots=True)
class GitHubBranchUpdate:
    """Last commit of the default branch of a repository without release.

    Its recipe is transient: never recorded, so that a release published
    later is used without intervention.
    """

    repository: str
    recipe: GitHubRecipe
    files: list[dict[str, Any]]

    @property
    def version(self) -> str:
        return self.recipe.version

    def describe(
        self, identity: SourceIdentity, stored_definition: dict[str, Any] | None
    ) -> SourceCheck:
        """Return the check this commit establishes against the stored definition."""
        return _answered_check(
            identity,
            AnnouncedVersion(self.version, "github:branch"),
            self.version,
            self.files,
            stored_definition,
        )


def _answered_check(
    identity: SourceIdentity,
    version: AnnouncedVersion,
    definition_version: str,
    files: list[dict[str, Any]],
    stored_definition: dict[str, Any] | None,
) -> SourceCheck:
    """Compare the files GitHub serves with the stored ones.

    The download links are conclusive: release assets and commit archives
    are served under the tag or the commit they belong to. The version is a
    hint only, since the stored one may come from the TP2.
    """
    stored = stored_definition or {}
    stored_files = GitHubSource._stored_files(stored_definition)
    file_links = ChangeEvidence(
        EvidenceKind.FILE_ID,
        Certainty.CONCLUSIVE,
        _download_links(files),
        _download_links(stored_files),
    )
    version_hint = ChangeEvidence(
        EvidenceKind.VERSION,
        Certainty.HINT,
        definition_version,
        str(stored["version"]) if stored.get("version") is not None else None,
    )
    finding = (
        UpdateFinding.NEW_PUBLICATION if file_links.shows_change else UpdateFinding.UNCHANGED
    )
    return SourceCheck(
        identity=identity,
        outcome=ConsultationOutcome.SUCCEEDED,
        finding=finding,
        acquisition=Acquisition.AUTOMATIC,
        version=version,
        publication_id=version.label,
        candidates=tuple(_candidate(entry) for entry in files),
        evidence=(file_links, version_hint),
    )


def _download_links(files: list[dict[str, Any]]) -> str:
    return "\n".join(sorted(str(entry.get("download") or "") for entry in files))


def _candidate(entry: dict[str, Any]) -> CandidateFile:
    return CandidateFile(
        filename=entry.get("filename"),
        download_url=entry.get("download"),
        size=entry.get("size"),
        platforms=tuple(entry.get("platforms") or ()),
    )


class GitHubPinError(Exception):
    """The reference a mod is pinned to cannot be resolved."""


class GitHubSource:
    """Describe the latest GitHub release of a mod as ``files`` entries.

    A repository without release is described by the source archive of the
    last commit of its default branch. For a release, one entry is produced per platform having an asset; an asset without
    platform marker covers the platforms left without one. Hashes come from
    the API digest; without digest, a stored hash is kept only for the very
    same asset (same download URL and size), since a name and a size do not
    identify the content of a new release.
    """

    def __init__(self, processor: GitHubProcessor):
        self.processor = processor

    @staticmethod
    def identity(repository: tuple[str, str], recipe: GitHubRecipe | None) -> SourceIdentity:
        """Return the identity of a repository, followed by its releases or by a pin.

        A pin is a variant of its own: pinning or unpinning a mod makes it due.
        A branch pin keeps its identity while the branch moves.
        """
        selection = None
        if recipe:
            followed = recipe.branch if recipe.mode is RecipeMode.BRANCH else recipe.commit
            selection = f"{recipe.mode.value}:{followed}"
        owner, repo = repository
        return SourceIdentity(SourceProvider.GITHUB, f"{owner}/{repo}", selection)

    @staticmethod
    def unanswered(
        identity: SourceIdentity, outcome: ConsultationOutcome, explanation: str
    ) -> SourceCheck:
        """Return a check that establishes nothing: deferred, failed, or without release."""
        return SourceCheck(
            identity=identity,
            outcome=outcome,
            finding=UpdateFinding.UNDETERMINED,
            acquisition=Acquisition.AUTOMATIC,
            explanation=explanation,
        )

    def find_repository(self, *definitions: dict[str, Any] | None) -> tuple[str, str] | None:
        """Return the repository of the homepage, or else of a download link.

        Args:
            definitions: Mod data in priority order (stored definition, LCC data)

        Returns:
            (owner, repo), or None when the mod is not on GitHub
        """
        for definition in filter(None, definitions):
            for url in self._candidate_urls(definition):
                if self.processor.is_github_link(url) and (
                    repository := self.processor.extract_repo_info(url)
                ):
                    return repository
        return None

    def fetch(
        self, repository: tuple[str, str], stored_definition: dict[str, Any] | None
    ) -> GitHubUpdate | None:
        """Return the latest release of a repository, compared with its default branch.

        Args:
            repository: (owner, repo), as found by ``find_repository``
            stored_definition: Stored definition, whose hashes may still apply

        Returns:
            The release, or None when the repository has no release

        Raises:
            GitHubUnavailableError: GitHub did not answer
        """
        owner, repo = repository
        release = self.processor.get_latest_release(owner, repo)
        if release is None:
            logger.debug(f"No GitHub release found for {owner}/{repo}")
            return None

        stored_files = self._stored_files(stored_definition)
        files = self._file_entries(release, stored_files)
        if not files:
            logger.info(
                f"No downloadable asset in {owner}/{repo} {release.tag_name}: "
                "using the source archive of the tag"
            )
            filename, url = self.processor.tag_archive(owner, repo, release.tag_name)
            files = [self._source_archive_entry(filename, url, stored_files)]

        return GitHubUpdate(
            repository=f"{owner}/{repo}",
            tag_name=release.tag_name,
            files=files,
            branch_ahead=self._branch_ahead(repository, release.tag_name),
        )

    def fetch_default_branch(
        self, repository: tuple[str, str], stored_definition: dict[str, Any] | None
    ) -> GitHubBranchUpdate | None:
        """Return the last commit of the default branch of a repository without release.

        Files stored from another host are kept: the repository may only hold
        the sources of a mod published elsewhere.

        Returns:
            The commit, or None when the stored files come from another host
            or the repository has no commit

        Raises:
            GitHubUnavailableError: GitHub did not answer
        """
        owner, repo = repository
        stored_files = self._stored_files(stored_definition)
        if self._served_elsewhere(stored_files):
            logger.debug(f"No GitHub release for {owner}/{repo}: files served elsewhere kept")
            return None

        branch = self.processor.get_default_branch(owner, repo)
        head = self.processor.get_commit(owner, repo, branch) if branch else None
        if head is None:
            logger.debug(f"No GitHub release nor commit found for {owner}/{repo}")
            return None

        recipe = GitHubRecipe(
            mode=RecipeMode.BRANCH, commit=head.sha, date=head.date, branch=branch
        )
        return GitHubBranchUpdate(
            repository=f"{owner}/{repo}",
            recipe=recipe,
            files=[
                self._source_archive_entry(
                    *self.processor.commit_archive(owner, repo, head.sha), stored_files
                )
            ],
        )

    def fetch_pinned(
        self,
        repository: tuple[str, str],
        recipe: GitHubRecipe,
        stored_definition: dict[str, Any] | None,
    ) -> GitHubPinnedUpdate:
        """Return the commit a pinned mod is downloaded from.

        A branch recipe moves to the last commit of its branch; a commit
        recipe never moves. Either way, a release published after the commit
        is reported: it may make the pin unnecessary.

        Raises:
            GitHubPinError: The branch no longer exists
            GitHubUnavailableError: GitHub did not answer
        """
        owner, repo = repository
        current = recipe
        if recipe.mode is RecipeMode.BRANCH:
            head = self.processor.get_commit(owner, repo, recipe.branch)
            if head is None:
                raise GitHubPinError(f"Branch {recipe.branch} not found in {owner}/{repo}")
            current = recipe.moved_to(head)

        release = self.processor.get_latest_release(owner, repo)
        newer_release = release if release and release.published_date > current.date else None

        return GitHubPinnedUpdate(
            repository=f"{owner}/{repo}",
            recipe=current,
            previous=recipe,
            newer_release=newer_release,
            files=[
                self._source_archive_entry(
                    *self.processor.commit_archive(owner, repo, current.commit),
                    self._stored_files(stored_definition),
                )
            ],
        )

    def _branch_ahead(self, repository: tuple[str, str], tag: str) -> GitHubBranchAhead | None:
        """Return the changes of installed files the default branch holds beyond a release.

        The comparison only completes the release: a failure leaves it unreported,
        except a rate limit, which stops the checks of the run.

        Raises:
            GitHubUnavailableError: The API rate limit is exhausted
        """
        owner, repo = repository
        try:
            comparison = self.processor.compare_with_default_branch(owner, repo, tag)
        except GitHubUnavailableError as e:
            if e.rate_limited:
                raise
            logger.warning(f"Default branch of {owner}/{repo} not compared with {tag}: {e}")
            return None

        if comparison is None or not self._changes_installed_files(comparison):
            return None
        return GitHubBranchAhead(
            commits=comparison.ahead_by,
            compare_url=self.processor.compare_url(owner, repo, tag),
        )

    @staticmethod
    def _changes_installed_files(comparison: GitHubComparison) -> bool:
        """Whether a comparison changes files the game or WeiDU reads.

        A truncated list may leave them out: it is presumed to change some.
        """
        if comparison.ahead_by == 0:
            return False
        if comparison.truncated:
            return True
        return any(
            PurePosixPath(path).suffix[1:].lower() in INSTALLED_EXTENSIONS
            for path in comparison.files
        )

    def resolve_pin(self, repository: tuple[str, str], ref: str) -> GitHubRecipe:
        """Return the recipe a pin reference ("branch", "sha" or "branch@sha") designates.

        Raises:
            GitHubPinError: The reference does not exist in the repository
            GitHubUnavailableError: GitHub did not answer
        """
        owner, repo = repository
        branch, commit_ref = GitHubRecipe.parse_ref(ref)
        commit = self.processor.get_commit(owner, repo, commit_ref or branch)
        if commit is None:
            raise GitHubPinError(f"Reference {ref} not found in {owner}/{repo}")

        mode = RecipeMode.COMMIT if commit_ref else RecipeMode.BRANCH
        return GitHubRecipe(mode=mode, commit=commit.sha, date=commit.date, branch=branch)

    @staticmethod
    def _source_archive_entry(
        filename: str, url: str, stored_files: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Return the entry of a source archive, keeping what was stored for the same link.

        GitHub generates these archives on demand: their size is unknown until
        the archive is downloaded.
        """
        stored_entry = next(
            (entry for entry in stored_files if entry.get("download") == url), {}
        )

        entry: dict[str, Any] = {"filename": filename}
        for field in ("size", "sha256"):
            if field in stored_entry:
                entry[field] = stored_entry[field]
        entry["download"] = url
        return entry

    # ------------------------------------------------------------------
    # Repository lookup
    # ------------------------------------------------------------------

    @staticmethod
    def _candidate_urls(definition: dict[str, Any]) -> list[str]:
        links = definition.get("links")
        homepage = links.get("homepage") if isinstance(links, dict) else None
        downloads = [entry.get("download") for entry in GitHubSource._stored_files(definition)]
        return [url for url in (homepage, *downloads) if isinstance(url, str) and url]

    def _served_elsewhere(self, stored_files: list[dict[str, Any]]) -> bool:
        """Tell whether a stored file is downloaded from another host than GitHub."""
        return any(
            isinstance(download := entry.get("download"), str)
            and download
            and not self.processor.is_github_link(download)
            for entry in stored_files
        )

    @staticmethod
    def _stored_files(definition: dict[str, Any] | None) -> list[dict[str, Any]]:
        files = (definition or {}).get("files")
        return (
            [entry for entry in files if isinstance(entry, dict)]
            if isinstance(files, list)
            else []
        )

    # ------------------------------------------------------------------
    # File entries
    # ------------------------------------------------------------------

    def _file_entries(
        self, release: GitHubRelease, stored_files: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Return one entry per platform having an asset, sorted by filename."""
        grouped_assets = self.processor.group_assets_by_os(release.assets)
        generic_assets = grouped_assets.pop(None, [])

        entries = [
            self._file_entry(
                self.processor.select_best_asset_for_os(grouped_assets[platform]),
                [platform],
                stored_files,
            )
            for platform in ALL_PLATFORMS
            if platform in grouped_assets
        ]

        uncovered_platforms = [
            platform for platform in ALL_PLATFORMS if platform not in grouped_assets
        ]
        if generic_assets and uncovered_platforms:
            platforms = (
                uncovered_platforms if len(uncovered_platforms) < len(ALL_PLATFORMS) else None
            )
            entries.append(
                self._file_entry(
                    self.processor.select_best_asset_for_os(generic_assets),
                    platforms,
                    stored_files,
                )
            )

        return sorted(entries, key=lambda entry: entry["filename"])

    @staticmethod
    def _file_entry(
        asset: GitHubAsset, platforms: list[str] | None, stored_files: list[dict[str, Any]]
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {"filename": asset.name, "size": asset.size}

        sha256 = asset.sha256 or GitHubSource._stored_hash(asset, stored_files)
        if sha256:
            entry["sha256"] = sha256

        entry["download"] = asset.url
        if platforms:
            entry["platforms"] = platforms
        return entry

    @staticmethod
    def _stored_hash(asset: GitHubAsset, stored_files: list[dict[str, Any]]) -> str | None:
        """Return the stored hash of the same asset, identified by download URL and size."""
        for stored_entry in stored_files:
            if (
                stored_entry.get("download") == asset.url
                and stored_entry.get("size") == asset.size
            ):
                return stored_entry.get("sha256") or None
        return None
