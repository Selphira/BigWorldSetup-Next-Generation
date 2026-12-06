"""Report of a quick installation: what became of every component of the logs."""

from types import SimpleNamespace

import pytest

from core.QuickInstallReport import QuickInstallReport, ReportCategory
from core.weidu_types import ComponentStatus


def journal(*sequences: list[tuple[str, ComponentStatus]]) -> SimpleNamespace:
    """Journal whose sequences hold these (reference, status) operations."""
    return SimpleNamespace(
        sequences=[
            SimpleNamespace(
                operations=[
                    SimpleNamespace(
                        reference=reference,
                        status=status,
                        is_pause=reference.startswith("pause"),
                    )
                    for reference, status in operations
                ]
            )
            for operations in sequences
        ]
    )


@pytest.mark.parametrize(
    ("status", "category"),
    [
        (ComponentStatus.SUCCESS, ReportCategory.INSTALLED),
        (ComponentStatus.ALREADY_INSTALLED, ReportCategory.INSTALLED),
        (ComponentStatus.WARNING, ReportCategory.WARNINGS),
        (ComponentStatus.SKIPPED, ReportCategory.SKIPPED),
        (ComponentStatus.BLOCKED, ReportCategory.BLOCKED),
        (ComponentStatus.ERROR, ReportCategory.FAILED),
        (ComponentStatus.UNKNOWN, ReportCategory.FAILED),
        (ComponentStatus.STOPPED, ReportCategory.FAILED),
    ],
)
def test_each_status_falls_in_one_category(
    status: ComponentStatus, category: ReportCategory
) -> None:
    assert ReportCategory.of(status) is category


def test_missing_components_are_listed_in_installation_order_by_category() -> None:
    run = journal(
        [("a:0", ComponentStatus.SUCCESS), ("pause:1", ComponentStatus.PENDING)],
        [
            ("b:0", ComponentStatus.ERROR),
            ("c:0", ComponentStatus.BLOCKED),
            ("d:0", ComponentStatus.WARNING),
            ("e:0", ComponentStatus.ERROR),
        ],
    )

    report = QuickInstallReport.build(run, [], [])

    assert report.count(ReportCategory.INSTALLED) == 1
    assert report.count(ReportCategory.WARNINGS) == 1
    assert report.count(ReportCategory.FAILED) == 2
    assert report.not_installed() == [
        (ReportCategory.FAILED, "b:0"),
        (ReportCategory.FAILED, "e:0"),
        (ReportCategory.BLOCKED, "c:0"),
    ]
    assert not report.is_complete


def test_run_is_complete_when_nothing_was_left_out() -> None:
    run = journal([("a:0", ComponentStatus.SUCCESS), ("b:0", ComponentStatus.WARNING)])

    assert QuickInstallReport.build(run, [], []).is_complete
    assert not QuickInstallReport.build(run, ["big"], []).is_complete
    assert not QuickInstallReport.build(run, [], ["gone:0"]).is_complete


def test_without_journal_only_what_was_left_out_is_reported() -> None:
    report = QuickInstallReport.build(None, ["big"], ["gone:0"])

    assert report.not_installed() == []
    assert report.left_out_mods == ("big",)
    assert report.set_aside_entries == ("gone:0",)
