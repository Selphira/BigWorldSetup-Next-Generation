"""Result of a quick installation, shown once every component was played."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from core.InstallationJournal import InstallationJournal
from core.weidu_types import ComponentStatus


class ReportCategory(Enum):
    """What became of a component of the run, in the order the report lists them."""

    INSTALLED = "installed"
    WARNINGS = "warnings"
    FAILED = "failed"
    SKIPPED = "skipped"
    BLOCKED = "blocked"

    @classmethod
    def of(cls, status: ComponentStatus) -> ReportCategory:
        if status is ComponentStatus.WARNING:
            return cls.WARNINGS
        if status.is_installed:
            return cls.INSTALLED
        if status is ComponentStatus.SKIPPED:
            return cls.SKIPPED
        if status is ComponentStatus.BLOCKED:
            return cls.BLOCKED
        return cls.FAILED

    @property
    def is_installed(self) -> bool:
        return self in (ReportCategory.INSTALLED, ReportCategory.WARNINGS)


@dataclass(frozen=True, slots=True)
class QuickInstallReport:
    """Components of the run by category, and what the run left out before installing.

    Attributes:
        components: References of the run, in installation order, by category
        left_out_mods: Mods left out because their archive could not be used
        set_aside_entries: WeiDU.log entries set aside before the run, the catalogue
            not knowing them
    """

    components: dict[ReportCategory, tuple[str, ...]]
    left_out_mods: tuple[str, ...] = ()
    set_aside_entries: tuple[str, ...] = ()

    @classmethod
    def build(
        cls,
        journal: InstallationJournal | None,
        left_out_mods: list[str],
        set_aside_entries: list[str],
    ) -> QuickInstallReport:
        """Report of a run; without journal, only what was left out is reported."""
        components: dict[ReportCategory, list[str]] = {
            category: [] for category in ReportCategory
        }
        for sequence in journal.sequences if journal else ():
            for operation in sequence.operations:
                if not operation.is_pause:
                    components[ReportCategory.of(operation.status)].append(operation.reference)

        return cls(
            components={category: tuple(refs) for category, refs in components.items()},
            left_out_mods=tuple(left_out_mods),
            set_aside_entries=tuple(set_aside_entries),
        )

    def count(self, category: ReportCategory) -> int:
        return len(self.components.get(category, ()))

    def not_installed(self) -> list[tuple[ReportCategory, str]]:
        """Components the game lacks, with what became of them, in installation order."""
        return [
            (category, reference)
            for category, references in self.components.items()
            if not category.is_installed
            for reference in references
        ]

    @property
    def is_complete(self) -> bool:
        """Whether every component of the logs is in the game."""
        return not (self.not_installed() or self.left_out_mods or self.set_aside_entries)
