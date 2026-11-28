"""L8: a mod is checked again once its interval has passed or its source has changed."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from util.mod_sync.models.source_check import SourceIdentity, SourceProvider
from util.mod_sync.sources.github_recipes import GitHubRecipe, RecipeMode
from util.mod_sync.sources.github_source import GitHubSource
from util.mod_sync.sources.source_check_log import SourceCheckLog

CHECKED_AT = datetime(2026, 11, 28, 12, tzinfo=timezone.utc)
REPOSITORY = ("author", "demo")
RELEASES = GitHubSource.identity(REPOSITORY, None)
INTERVALS = {SourceProvider.GITHUB: timedelta(hours=24)}


def checked_log(log_path: Path, identity: SourceIdentity = RELEASES) -> SourceCheckLog:
    log = SourceCheckLog(log_path, INTERVALS)
    log.record("Demo", identity, CHECKED_AT)
    return log


def test_recorded_mod_waits_for_the_interval_of_its_provider(tmp_path: Path) -> None:
    log = checked_log(tmp_path / "checks.json")

    assert not log.is_due("demo", RELEASES, CHECKED_AT + timedelta(hours=23))
    assert log.is_due("demo", RELEASES, CHECKED_AT + timedelta(hours=24))


def test_checks_survive_an_interrupted_run(tmp_path: Path) -> None:
    checked_log(tmp_path / "checks.json")

    reloaded = SourceCheckLog(tmp_path / "checks.json", INTERVALS)

    assert not reloaded.is_due("DEMO", RELEASES, CHECKED_AT + timedelta(hours=1))


def test_pinning_or_another_host_makes_the_mod_due(tmp_path: Path) -> None:
    log = checked_log(tmp_path / "checks.json")
    soon = CHECKED_AT + timedelta(hours=1)
    pin = GitHubRecipe(RecipeMode.BRANCH, "a" * 40, CHECKED_AT, branch="master")
    weasel = SourceIdentity(
        SourceProvider.WEASEL, "https://downloads.weaselmods.net/download/demo/"
    )

    assert log.is_due("demo", GitHubSource.identity(REPOSITORY, pin), soon)
    assert log.is_due("demo", weasel, soon)


def test_branch_pin_keeps_its_identity_while_the_branch_moves() -> None:
    pin = GitHubRecipe(RecipeMode.BRANCH, "a" * 40, CHECKED_AT, branch="master")
    moved = GitHubRecipe(RecipeMode.BRANCH, "b" * 40, CHECKED_AT, branch="master")

    assert GitHubSource.identity(REPOSITORY, pin) == GitHubSource.identity(REPOSITORY, moved)


def test_provider_without_interval_is_always_due(tmp_path: Path) -> None:
    weasel = SourceIdentity(
        SourceProvider.WEASEL, "https://downloads.weaselmods.net/download/demo/"
    )
    log = checked_log(tmp_path / "checks.json", weasel)

    assert log.is_due("demo", weasel, CHECKED_AT)


def test_forgotten_mod_is_due(tmp_path: Path) -> None:
    log = checked_log(tmp_path / "checks.json")

    log.forget("demo")

    assert log.is_due("demo", RELEASES, CHECKED_AT)
    assert SourceCheckLog(tmp_path / "checks.json", INTERVALS).is_due(
        "demo", RELEASES, CHECKED_AT
    )


def test_unreadable_log_makes_every_mod_due(tmp_path: Path) -> None:
    log_path = tmp_path / "checks.json"
    log_path.write_text('{"demo": "2026-11-28T12:00:00+00:00"}', encoding="utf-8")

    assert SourceCheckLog(log_path, INTERVALS).is_due("demo", RELEASES, CHECKED_AT)


def test_applied_publication_survives_a_run_on_its_own_source_only(tmp_path: Path) -> None:
    weasel = SourceIdentity(
        SourceProvider.WEASEL, "https://downloads.weaselmods.net/download/demo/"
    )
    SourceCheckLog(tmp_path / "checks.json", INTERVALS).record(
        "demo", weasel, CHECKED_AT, publication="8.4"
    )

    reloaded = SourceCheckLog(tmp_path / "checks.json", INTERVALS)

    assert reloaded.applied_publication("demo", weasel) == "8.4"
    assert reloaded.applied_publication("demo", RELEASES) is None
