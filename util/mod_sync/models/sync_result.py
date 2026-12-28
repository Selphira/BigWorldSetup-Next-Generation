"""Data models for synchronization results and configuration."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path

from core.mod_definition.ComponentChanges import ComponentChanges
from util.mod_sync.constants import (
    MOD_SYNC_ARCHIVES_DIR,
    MOD_SYNC_DEFINITIONS_DIR,
    MOD_SYNC_EXTRACTED_DIR,
    MOD_SYNC_ORDER_FORBIDS_FILE,
    MOD_SYNC_OVERRIDES_FILE,
    MOD_SYNC_RULE_EXCLUSIONS_FILE,
    MOD_SYNC_RULE_REPORT_FILE,
    MOD_SYNC_SOURCE_CHECKS_FILE,
)
from util.mod_sync.models.source_check import (
    ConsultationOutcome,
    SourceCheck,
    SourceProvider,
)
from util.mod_sync.sources.github_recipes import stored_reference


class SyncStatus(Enum):
    """Status of a mod synchronization."""

    CREATED = "created"
    UPDATED = "updated"
    UNCHANGED = "unchanged"
    ERROR = "error"
    SKIPPED = "skipped"
    # New mod whose source could not be consulted: not created, retried at the next run
    DEFERRED = "deferred"
    # Mod in progress or left when the run was stopped: nothing of it was recorded
    CANCELLED = "cancelled"

    @property
    def wrote_definition(self) -> bool:
        """Whether the definition of the mod was written with what the run found."""
        return self in (SyncStatus.CREATED, SyncStatus.UPDATED)


class SyncReason(Enum):
    """Why a mod ended with its status.

    The value is the suffix of the i18n key ``mod_sync.reason.<value>``; the
    English template, filled with the result arguments, describes it in logs
    and in the command line output.
    """

    template: str

    def __new__(cls, key: str, template: str) -> SyncReason:
        member = object.__new__(cls)
        member._value_ = key
        member.template = template
        return member

    # Mod left out of the run
    CREATE_DISABLED = ("create_disabled", "create_new disabled")

    # New mod not created
    NO_FILES = ("no_files", "No source provides files")
    SOURCE_CHECK_FAILED = ("source_check_failed", "Source check failed")
    SOURCE_CHECK_DEFERRED = ("source_check_deferred", "Source check deferred")

    # Archive of the machine platform not obtained: the definition is not written
    BRANCH_ARCHIVE_NOT_DOWNLOADED = (
        "branch_archive_not_downloaded",
        "Archive of default branch commit {version} not downloaded",
    )
    PIN_ARCHIVE_NOT_DOWNLOADED = (
        "pin_archive_not_downloaded",
        "Archive of pinned commit {version} not downloaded",
    )
    WEASEL_ARCHIVE_NOT_DOWNLOADED = (
        "weasel_archive_not_downloaded",
        "Archive of Weasel Mods publication {version} not downloaded",
    )
    ARCHIVE_NOT_OBTAINED = ("archive_not_obtained", "Archive {archive} not obtained")
    ARCHIVE_NOT_EXTRACTED = ("archive_not_extracted", "Archive {archive} not extracted")

    # Failures
    UNREADABLE_DEFINITION = ("unreadable_definition", "Unreadable definition")
    SAVE_FAILED = ("save_failed", "Save failed")
    RULES_FAILED = ("rules_failed", "TP2 rules failed after component synchronization")
    # Run stopped before the mod was processed to the end
    CANCELLED = ("cancelled", "Synchronization stopped")
    # Unforeseen exception, which describes itself
    UNEXPECTED_ERROR = ("unexpected_error", "")

    def describe(self, arguments: Mapping[str, str], detail: str | None = None) -> str:
        """Return the English description, followed by the untranslated detail if any."""
        return ": ".join(part for part in (self.template.format(**arguments), detail) if part)


class SourceKind(Enum):
    """Publication a mod is downloaded from; the value suffixes ``mod_sync.source.<value>``."""

    RELEASE = "release"  # latest GitHub release
    BRANCH = "branch"  # latest commit of the default branch, without release
    PIN = "pin"  # pinned GitHub commit
    WEASEL = "weasel"  # Weasel Mods package page
    DIRECT = "direct"  # archive link of LCC, downloaded as is
    DIRECT_PIN = "direct_pin"  # archive link pinned by hand, downloaded as is


class ReviewKind(Enum):
    """Observation calling for a review of a mod, described by its English template."""

    template: str

    def __new__(cls, key: str, template: str) -> ReviewKind:
        member = object.__new__(cls)
        member._value_ = key
        member.template = template
        return member

    OUTDATED = ("outdated", "Outdated: {current} → {latest}")
    PIN_MOVED = ("pin_moved", "Pinned commit moved: {previous} → {current}")
    RELEASE_AFTER_PIN = (
        "release_after_pin",
        "Release {release} ({published}) newer than pinned {pinned}",
    )
    BRANCH_MOVED = ("branch_moved", "Default branch moved: {previous} → {current}")
    BRANCH_AHEAD_OF_RELEASE = (
        "branch_ahead_of_release",
        "Default branch {commits} commits ahead of release {release}: {link}",
    )
    UPDATE_NOT_APPLIED = ("update_not_applied", "{provider} update not applied: {explanation}")
    OTHER_LCC_ARCHIVE = (
        "other_lcc_archive",
        "LCC links another archive than the pinned one: {links}",
    )
    COPY_RULE_UNMATCHED = (
        "copy_rule_unmatched",
        "Copy rule {rule} of component {component} matches no file of the archive",
    )


# Argument of a finding giving the page to review it on
REVIEW_LINK_ARGUMENT = "link"


@dataclass(frozen=True, slots=True)
class ReviewFinding:
    """One observation to review about a mod, with the arguments of its template."""

    kind: ReviewKind
    arguments: Mapping[str, str] = field(default_factory=dict)

    @property
    def link(self) -> str | None:
        """Page to review the observation on, when it gives one."""
        return self.arguments.get(REVIEW_LINK_ARGUMENT)

    def __str__(self) -> str:
        return self.kind.template.format(**self.arguments)


@dataclass
class ModSyncResult:
    """Result of synchronizing a single mod.

    Attributes:
        reason: Why the mod ended with its status, when it is not self-explanatory
        reason_arguments: Arguments of the reason template
        detail: Untranslated cause (exception, HTTP answer, provider explanation)
        previous_version: Version of the stored definition, before the run
        version: Version found for the mod, applied or not; the stored one
            when no source announced another
        source: Publication the mod is downloaded from, checked during the run or not
        source_check: Check of the source made during the run, answered or not
        review_findings: Observations calling for a review
    """

    tp2_name: str
    status: SyncStatus
    reason: SyncReason | None = None
    reason_arguments: Mapping[str, str] = field(default_factory=dict)
    detail: str | None = None
    previous_version: str | None = None
    version: str | None = None
    source: SourceKind | None = None
    source_check: SourceCheck | None = None
    review_findings: list[ReviewFinding] = field(default_factory=list)
    component_changes: ComponentChanges = field(default_factory=ComponentChanges)

    @property
    def message(self) -> str:
        """English description of the reason, for logs and the command line."""
        if self.reason is None:
            return self.detail or ""
        return self.reason.describe(self.reason_arguments, self.detail)

    def concluded(
        self,
        status: SyncStatus,
        reason: SyncReason | None = None,
        detail: str | None = None,
        **reason_arguments: str,
    ) -> ModSyncResult:
        """Return a copy of this result ending with a status and its reason."""
        return replace(
            self,
            status=status,
            reason=reason,
            reason_arguments=reason_arguments,
            detail=detail,
            review_findings=list(self.review_findings),
        )

    @property
    def new_version_applied(self) -> bool:
        """Whether the definition was written with a version other than the stored one."""
        return (
            self.status.wrote_definition
            and bool(self.version)
            and self.version != self.previous_version
        )

    @property
    def needs_review(self) -> bool:
        return bool(self.review_findings)

    def findings_of(self, kind: ReviewKind) -> list[ReviewFinding]:
        """Return the review findings of a kind."""
        return [finding for finding in self.review_findings if finding.kind is kind]

    def __str__(self) -> str:
        icon = {
            SyncStatus.CREATED: "✓",
            SyncStatus.UPDATED: "✓",
            SyncStatus.UNCHANGED: "→",
            SyncStatus.ERROR: "✗",
            SyncStatus.SKIPPED: "⚠",
            SyncStatus.DEFERRED: "⏸",
            SyncStatus.CANCELLED: "⏹",
        }[self.status]
        text = f"{icon} {self.tp2_name}: {self.status.value} {self.message}"
        if self.component_changes:
            text += f" [{self.component_changes.describe()}]"
        return text


# Reasons of a new mod left uncreated until a source provides its files
NEW_MOD_WAITING_REASONS = frozenset({SyncReason.NO_FILES, SyncReason.SOURCE_CHECK_DEFERRED})


@dataclass
class SyncStats:
    """Statistics from synchronization run.

    The source reports are derived from the results, which carry the source
    check and the review findings of each mod.
    """

    total_lcc_mods: int = 0
    # Mods kept by the filter, the only ones processed and reported
    selected_mods: int = 0
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0
    deferred: int = 0
    errors: int = 0
    cancelled: int = 0
    results: list[ModSyncResult] = field(default_factory=list)
    github_rate_limited: bool = False
    # The run was asked to stop: the TP2 rules pass did not take place
    stopped: bool = False

    @property
    def source_checks(self) -> list[tuple[str, SourceCheck]]:
        """Every source consulted or left for a later run: (tp2, check)."""
        return [
            (result.tp2_name, result.source_check)
            for result in self.results
            if result.source_check is not None
        ]

    @property
    def pending_updates(self) -> list[tuple[str, SourceCheck, str]]:
        """Updates found but not applied, the definition left unchanged: (tp2, check, reason)."""
        return [
            (result.tp2_name, result.source_check, result.message)
            for result in self.results
            if result.source_check is not None
            and result.findings_of(ReviewKind.UPDATE_NOT_APPLIED)
        ]

    @property
    def github_outdated(self) -> list[tuple[str, str, str]]:
        """GitHub mods older than their latest release: (tp2, current, latest)."""
        return [
            (tp2, finding.arguments["current"], finding.arguments["latest"])
            for tp2, finding in self._findings(ReviewKind.OUTDATED)
        ]

    @property
    def github_pins_advanced(self) -> list[tuple[str, str, str]]:
        """Pinned mods moved to a new commit: (tp2, previous version, new version)."""
        return [
            (tp2, finding.arguments["previous"], finding.arguments["current"])
            for tp2, finding in self._findings(ReviewKind.PIN_MOVED)
        ]

    @property
    def github_releases_after_pin(self) -> list[tuple[str, str, str, str]]:
        """Releases published after a pinned commit: (tp2, release, date, pinned version)."""
        return [
            (
                tp2,
                finding.arguments["release"],
                finding.arguments["published"],
                finding.arguments["pinned"],
            )
            for tp2, finding in self._findings(ReviewKind.RELEASE_AFTER_PIN)
        ]

    @property
    def github_branches_ahead_of_release(self) -> list[tuple[str, str, str, str]]:
        """Default branches changing installed files since the release a mod is downloaded from:
        (tp2, release, commits ahead, compare page)."""
        return [
            (
                tp2,
                finding.arguments["release"],
                finding.arguments["commits"],
                finding.arguments[REVIEW_LINK_ARGUMENT],
            )
            for tp2, finding in self._findings(ReviewKind.BRANCH_AHEAD_OF_RELEASE)
        ]

    @property
    def direct_pins_with_other_lcc_archives(self) -> list[tuple[str, str]]:
        """Mods pinned to an archive link while LCC links others: (tp2, LCC links)."""
        return [
            (tp2, finding.arguments["links"])
            for tp2, finding in self._findings(ReviewKind.OTHER_LCC_ARCHIVE)
        ]

    @property
    def new_mods_not_created(self) -> list[tuple[str, str]]:
        """New mods left uncreated, no source providing their files yet: (tp2, reason)."""
        return [
            (result.tp2_name, result.message)
            for result in self.results
            if result.reason in NEW_MOD_WAITING_REASONS
        ]

    @property
    def github_branch_heads(self) -> list[tuple[str, str | None, str]]:
        """Mods served from their default branch by GitHub's answer: (tp2, previous, reference).

        The version of such a mod shows its commit reference, after the TP2
        version once the mod is parsed.
        """
        return [
            (
                result.tp2_name,
                stored_reference(result.previous_version),
                stored_reference(result.version) or result.version,
            )
            for result in self.results
            if result.source is SourceKind.BRANCH
            and result.version
            and result.source_check is not None
            and result.source_check.outcome is ConsultationOutcome.SUCCEEDED
        ]

    def add_result(self, result: ModSyncResult) -> None:
        """Add a mod result and update counters."""
        self.results.append(result)
        match result.status:
            case SyncStatus.CREATED:
                self.created += 1
            case SyncStatus.UPDATED:
                self.updated += 1
            case SyncStatus.UNCHANGED:
                self.unchanged += 1
            case SyncStatus.SKIPPED:
                self.skipped += 1
            case SyncStatus.DEFERRED:
                self.deferred += 1
            case SyncStatus.ERROR:
                self.errors += 1
            case SyncStatus.CANCELLED:
                self.cancelled += 1

    @property
    def checked_providers(self) -> list[SourceProvider]:
        """Providers of the sources checked or left for a later run, in order of first check."""
        return list(dict.fromkeys(check.identity.provider for _, check in self.source_checks))

    def count_checks(self, provider: SourceProvider, outcome: ConsultationOutcome) -> int:
        """Count the checks of a provider having an outcome."""
        return sum(
            1
            for _, check in self.source_checks
            if check.identity.provider is provider and check.outcome is outcome
        )

    def count_updates(self, provider: SourceProvider) -> int:
        """Count the checks of a provider having found an update."""
        return sum(
            1
            for _, check in self.source_checks
            if check.identity.provider is provider and check.is_update
        )

    def get_summary(self) -> str:
        """Get formatted summary; a stopped run tells it and counts its cancelled mods."""
        summary = f"""
=== Synchronization Summary ===
Total LCC mods: {self.total_lcc_mods}
Selected mods: {self.selected_mods}
✓ Created: {self.created}
✓ Updated: {self.updated}
→ Unchanged: {self.unchanged}
⚠ Skipped: {self.skipped}
⏸ Deferred: {self.deferred}
✗ Errors: {self.errors}
"""
        if self.stopped:
            summary += (
                f"⏹ Cancelled: {self.cancelled}\n"
                "Synchronization stopped: TP2 rules of saved mods not resolved\n"
            )
        return summary

    def get_component_report(self) -> str:
        """Get the component changes to review, one line per mod."""
        changed = [result for result in self.results if result.component_changes]
        if not changed:
            return ""

        report = "\n=== Component Changes ===\n"
        for result in changed:
            report += f"  {result.tp2_name}: {result.component_changes.describe()}\n"
        return report

    def get_source_report(self) -> str:
        """Get the source report: checks per provider, failures, then GitHub details."""
        report = (
            self._check_counts_report()
            + self._failed_checks_report()
            + self._pending_updates_report()
            + self._new_mods_not_created_report()
        )
        if self.github_outdated:
            report += "\n=== Outdated GitHub Mods ===\n"
            for tp2, current, latest in self.github_outdated:
                report += f"  {tp2}: {current} → {latest}\n"

        if self.github_pins_advanced:
            report += "\n=== Pinned GitHub Mods Moved To A New Commit ===\n"
            for tp2, previous, current in self.github_pins_advanced:
                report += f"  {tp2}: {previous} → {current}\n"

        if self.github_releases_after_pin:
            report += "\n=== Releases Published After The Pinned Commit ===\n"
            for tp2, tag, published, pinned in self.github_releases_after_pin:
                report += f"  {tp2}: release {tag} ({published}) newer than {pinned}\n"

        if self.github_branches_ahead_of_release:
            report += "\n=== Default Branch Ahead Of The Latest Release ===\n"
            for tp2, tag, commits, compare in self.github_branches_ahead_of_release:
                report += f"  {tp2}: {commits} commits after {tag}, {compare}\n"

        if self.direct_pins_with_other_lcc_archives:
            report += "\n=== Pinned Archive Links Differing From LCC ===\n"
            for tp2, links in self.direct_pins_with_other_lcc_archives:
                report += f"  {tp2}: LCC links {links}\n"

        if self.github_branch_heads:
            report += "\n=== GitHub Mods Served From Their Default Branch ===\n"
            for tp2, previous, current in self.github_branch_heads:
                moved = f"{previous} → " if previous and previous != current else ""
                report += f"  {tp2}: {moved}{current}\n"

        if self.github_rate_limited:
            report += "\nGitHub API rate limit reached: remaining mods were not checked\n"
        return report

    def _check_counts_report(self) -> str:
        providers = self.checked_providers
        if not providers:
            return ""

        report = "\n=== Source Checks ===\n"
        for provider in providers:
            report += (
                f"  {provider.value}: "
                f"{self.count_checks(provider, ConsultationOutcome.SUCCEEDED)} answered "
                f"({self.count_updates(provider)} updates), "
                f"{self.count_checks(provider, ConsultationOutcome.DEFERRED)} deferred, "
                f"{self.count_checks(provider, ConsultationOutcome.FAILED)} failed\n"
            )
        return report

    def _pending_updates_report(self) -> str:
        if not self.pending_updates:
            return ""

        report = "\n=== Source Updates Not Applied ===\n"
        for tp2, check, reason in self.pending_updates:
            report += (
                f"  {tp2} ({check.identity.provider.value}): {check.explanation}; {reason}\n"
            )
        return report

    def _new_mods_not_created_report(self) -> str:
        if not self.new_mods_not_created:
            return ""

        report = "\n=== New Mods Not Created ===\n"
        for tp2, reason in self.new_mods_not_created:
            report += f"  {tp2}: {reason}\n"
        return report

    def _findings(self, kind: ReviewKind) -> list[tuple[str, ReviewFinding]]:
        return [
            (result.tp2_name, finding)
            for result in self.results
            for finding in result.findings_of(kind)
        ]

    def _failed_checks_report(self) -> str:
        failed = [
            (tp2, check)
            for tp2, check in self.source_checks
            if check.outcome is ConsultationOutcome.FAILED
        ]
        if not failed:
            return ""

        report = "\n=== Failed Source Checks ===\n"
        for tp2, check in failed:
            report += f"  {tp2} ({check.identity.provider.value}): {check.explanation}\n"
        return report


@dataclass(frozen=True)
class ModFilter:
    """Explicit selection of the mods a synchronization run may touch.

    An empty criterion selects everything, so the default filter keeps
    every mod. Identifiers are compared case-insensitively. The mods left
    out are neither processed nor reported.
    """

    tp2_names: frozenset[str] = frozenset()
    games: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "tp2_names", frozenset(name.lower() for name in self.tp2_names)
        )
        object.__setattr__(self, "games", frozenset(game.lower() for game in self.games))

    def selects(self, tp2_name: str, supported_games: Iterable[str]) -> bool:
        """Tell whether a mod is kept by the filter."""
        if self.tp2_names and tp2_name.lower() not in self.tp2_names:
            return False

        return not self.games or bool(self.games & {game.lower() for game in supported_games})


@dataclass
class SyncConfig:
    """Configuration for mod synchronization."""

    definitions_dir: Path = MOD_SYNC_DEFINITIONS_DIR
    # Archives are downloaded there to validate their link and describe them
    archives_dir: Path = MOD_SYNC_ARCHIVES_DIR
    # The TP2 and INI files are extracted there from the archives, then read
    mods_dir: Path = MOD_SYNC_EXTRACTED_DIR
    github_token: str | None = None

    # Actions
    create_new: bool = True
    # A new mod is only created once its source provides its files
    skip_new_without_files: bool = True
    source_checks_file: Path = MOD_SYNC_SOURCE_CHECKS_FILE
    overrides_file: Path = MOD_SYNC_OVERRIDES_FILE
    order_forbids_file: Path = MOD_SYNC_ORDER_FORBIDS_FILE
    rule_exclusions_file: Path = MOD_SYNC_RULE_EXCLUSIONS_FILE
    rule_report_file: Path = MOD_SYNC_RULE_REPORT_FILE

    mod_filter: ModFilter = field(default_factory=ModFilter)

    def __post_init__(self) -> None:
        """Convert paths to Path objects."""
        self.definitions_dir = Path(self.definitions_dir)
        self.archives_dir = Path(self.archives_dir)
        self.source_checks_file = Path(self.source_checks_file)
        self.overrides_file = Path(self.overrides_file)
        self.order_forbids_file = Path(self.order_forbids_file)
        self.rule_exclusions_file = Path(self.rule_exclusions_file)
        self.rule_report_file = Path(self.rule_report_file)
        self.mods_dir = Path(self.mods_dir)
