"""Data models for synchronization results and configuration."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from constants import (
    MOD_SYNC_GITHUB_CHECK_INTERVAL_HOURS,
    MOD_SYNC_GITHUB_RECIPES_FILE,
    MOD_SYNC_ORDER_FORBIDS_FILE,
    MOD_SYNC_RULE_REPORT_FILE,
    MOD_SYNC_SOURCE_CHECKS_FILE,
    MOD_SYNC_WEASEL_CHECK_INTERVAL_HOURS,
)
from core.mod_definition.ComponentChanges import ComponentChanges
from util.mod_sync.models.source_check import (
    ConsultationOutcome,
    SourceCheck,
    SourceProvider,
)


class SyncStatus(Enum):
    """Status of a mod synchronization."""

    CREATED = "created"
    UPDATED = "updated"
    UNCHANGED = "unchanged"
    ERROR = "error"
    SKIPPED = "skipped"
    # New mod whose source could not be consulted: not created, retried at the next run
    DEFERRED = "deferred"


@dataclass
class ModSyncResult:
    """Result of synchronizing a single mod."""

    tp2_name: str
    status: SyncStatus
    message: str = ""
    sources_used: list[str] = field(default_factory=list)
    component_changes: ComponentChanges = field(default_factory=ComponentChanges)

    def __str__(self) -> str:
        icon = {
            SyncStatus.CREATED: "✓",
            SyncStatus.UPDATED: "✓",
            SyncStatus.UNCHANGED: "→",
            SyncStatus.ERROR: "✗",
            SyncStatus.SKIPPED: "⚠",
            SyncStatus.DEFERRED: "⏸",
        }[self.status]
        text = f"{icon} {self.tp2_name}: {self.status.value} {self.message}"
        if self.component_changes:
            text += f" [{self.component_changes.describe()}]"
        return text


@dataclass
class SyncStats:
    """Statistics from synchronization run."""

    total_lcc_mods: int = 0
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0
    deferred: int = 0
    errors: int = 0
    results: list[ModSyncResult] = field(default_factory=list)
    # Every source consulted or left for a later run: (tp2, check)
    source_checks: list[tuple[str, SourceCheck]] = field(default_factory=list)
    # Updates found but not applied, the definition being left unchanged: (tp2, check, reason)
    pending_updates: list[tuple[str, SourceCheck, str]] = field(default_factory=list)
    github_outdated: list[tuple[str, str, str]] = field(
        default_factory=list
    )  # (tp2, current, latest)
    # Pinned mods: (tp2, previous version, new version), (tp2, release, release date, pinned version)
    github_pins_advanced: list[tuple[str, str, str]] = field(default_factory=list)
    github_releases_after_pin: list[tuple[str, str, str, str]] = field(default_factory=list)
    # New mods left uncreated, no source providing their files yet: (tp2, reason)
    new_mods_not_created: list[tuple[str, str]] = field(default_factory=list)
    # Mods without release, served from their default branch: (tp2, previous reference, reference)
    github_branch_heads: list[tuple[str, str | None, str]] = field(default_factory=list)
    github_rate_limited: bool = False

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

    def add_check(self, tp2_name: str, check: SourceCheck) -> None:
        """Add the check of a mod's source."""
        self.source_checks.append((tp2_name, check))

    def count_checks(self, provider: SourceProvider, outcome: ConsultationOutcome) -> int:
        """Count the checks of a provider having an outcome."""
        return sum(
            1
            for _, check in self.source_checks
            if check.identity.provider is provider and check.outcome is outcome
        )

    def get_summary(self) -> str:
        """Get formatted summary."""
        return f"""
=== Synchronization Summary ===
Total LCC mods: {self.total_lcc_mods}
✓ Created: {self.created}
✓ Updated: {self.updated}
→ Unchanged: {self.unchanged}
⚠ Skipped: {self.skipped}
⏸ Deferred: {self.deferred}
✗ Errors: {self.errors}
"""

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

        if self.github_branch_heads:
            report += "\n=== GitHub Mods Served From Their Default Branch ===\n"
            for tp2, previous, current in self.github_branch_heads:
                moved = f"{previous} → " if previous and previous != current else ""
                report += f"  {tp2}: {moved}{current}\n"

        if self.github_rate_limited:
            report += "\nGitHub API rate limit reached: remaining mods were not checked\n"
        return report

    def _check_counts_report(self) -> str:
        providers = dict.fromkeys(check.identity.provider for _, check in self.source_checks)
        if not providers:
            return ""

        report = "\n=== Source Checks ===\n"
        for provider in providers:
            updates = sum(
                1
                for _, check in self.source_checks
                if check.identity.provider is provider and check.is_update
            )
            report += (
                f"  {provider.value}: "
                f"{self.count_checks(provider, ConsultationOutcome.SUCCEEDED)} answered "
                f"({updates} updates), "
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
    every mod. Identifiers are compared case-insensitively.
    """

    tp2_names: frozenset[str] = frozenset()
    games: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "tp2_names", frozenset(name.lower() for name in self.tp2_names)
        )
        object.__setattr__(self, "games", frozenset(game.lower() for game in self.games))

    def skip_reason(self, tp2_name: str, supported_games: Iterable[str]) -> str | None:
        """Return why a mod is excluded by the filter, or None when it is selected."""
        if self.tp2_names and tp2_name.lower() not in self.tp2_names:
            return "not selected (--only)"

        if self.games and not self.games & {game.lower() for game in supported_games}:
            return "no selected game supported (--game)"

        return None


@dataclass
class SyncConfig:
    """Configuration for mod synchronization."""

    definitions_dir: Path
    # Archives are downloaded there to validate their link and describe them
    archives_dir: Path
    mods_dir: Path | None = None
    force_lcc_refresh: bool = False
    github_token: str | None = None

    # Actions
    create_new: bool = True
    update_existing: bool = True
    extract_tp2: bool = True
    extract_ini: bool = True
    extract_archives: bool = False
    # Check the download source of each mod (GitHub, Weasel Mods) for a new publication
    check_sources: bool = False
    # A new mod is only created once a source provides its files: its source
    # is then checked even when check_sources is off
    skip_new_without_files: bool = True
    github_check_interval_hours: float = MOD_SYNC_GITHUB_CHECK_INTERVAL_HOURS
    weasel_check_interval_hours: float = MOD_SYNC_WEASEL_CHECK_INTERVAL_HOURS
    source_checks_file: Path = MOD_SYNC_SOURCE_CHECKS_FILE
    github_recipes_file: Path = MOD_SYNC_GITHUB_RECIPES_FILE
    order_forbids_file: Path = MOD_SYNC_ORDER_FORBIDS_FILE
    rule_report_file: Path = MOD_SYNC_RULE_REPORT_FILE

    mod_filter: ModFilter = field(default_factory=ModFilter)

    def __post_init__(self) -> None:
        """Convert paths to Path objects."""
        self.definitions_dir = Path(self.definitions_dir)
        self.archives_dir = Path(self.archives_dir)
        self.source_checks_file = Path(self.source_checks_file)
        self.github_recipes_file = Path(self.github_recipes_file)
        self.order_forbids_file = Path(self.order_forbids_file)
        self.rule_report_file = Path(self.rule_report_file)
        if self.mods_dir:
            self.mods_dir = Path(self.mods_dir)
