"""Time the core processings on the shipped catalogue, to decide and check optimisations.

Every measure runs several times; the report keeps each duration, the median
and the minimum. The application state is never touched: caches, user data
and logs are written in a temporary VAR_DIR deleted at the end, and the
shipped catalogue of data/ is always the one measured. Run from the project root:

    python -m util.bench_core [--repeat 5] [--game eet] [--tp2-dir DIR] [--compare FILE]

The report is written to var/dev/bench-report.json. When a previous report
exists (or --compare is given), the medians are compared with it before it is
replaced. Durations depend on the machine: only compare reports made on it.

Some measures call private methods (_verify_tree, _validate_zip, _extract_zip):
they are the very steps the planned optimisations target.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
import json
import os
from pathlib import Path
import platform
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import zipfile

# VAR_DIR_ENVIRONMENT_VARIABLE is read once by `constants`, hence set before any
# project import: nothing the measured code writes reaches var/ of the checkout
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["BWS_NG_VAR_DIR"] = tempfile.mkdtemp(prefix="bws-ng-bench-var-")

from PySide6.QtCore import QCoreApplication, QEventLoop

from constants import VAR_DIR
from core.ArchiveExtractor import ArchiveExtractor, ExtractionLimits
from core.CatalogueLocation import CatalogueLocation
from core.ComponentReference import ComponentReference, IndexManager
from core.DataUpdater import DataUpdater
from core.GameManager import GameManager
from core.GameModels import GameDefinition
from core.InstallationJournal import (
    InstallationJournal,
    JournalDecision,
    Operation,
    OperationDecision,
    RunPlan,
    RunSequence,
)
from core.LocalizedCache import LocalizedCacheManager
from core.models.PauseEntry import PauseEntry
from core.ModManager import ModManager
from core.RuleManager import RuleManager
from core.TranslationManager import get_translator
from core.ValidationOrchestrator import ValidationOrchestrator
from core.weidu_types import AttemptEvidence, ComponentStatus

# Match application import order until the parser/engine cycle is removed.
from core.WeiDUInstallerEngine import WeiDUInstallerEngine  # noqa: F401
from core.WeiDUTp2Parser import WeiDUTp2Parser
from ui.pages.mod_selection.SelectionController import SelectionController

# Relative to the project root the tool runs from, like the other util reports
REPORT_PATH = Path("var/dev/bench-report.json")
DEFAULT_REPEAT = 5
DEFAULT_GAME = "eet"

# auto_resolve explores selection transitions: it is measured on a sampled
# selection of a realistic size, from a fixed seed to stay comparable
RESOLVE_SELECTION_SIZE = 300
RESOLVE_REFERENCE_COUNT = 10
RESOLVE_SEED = 1

TP2_FILE_COUNT = 20
WIDE_DIRECTORY_FILE_COUNT = 20_000

# Failures of one batch decided together, in a journal of the largest sequence
JOURNAL_DECIDED_FAILURES = 20


# ============================================================================
# REPORT
# ============================================================================


@dataclass
class Measurement:
    """Durations of one processing, in milliseconds, and what it worked on."""

    name: str
    description: str
    durations_ms: list[float]
    details: dict[str, int | str] = field(default_factory=dict)

    @property
    def median_ms(self) -> float:
        return statistics.median(self.durations_ms)

    @property
    def min_ms(self) -> float:
        return min(self.durations_ms)

    def to_dict(self) -> dict[str, object]:
        return {
            **asdict(self),
            "median_ms": round(self.median_ms, 2),
            "min_ms": round(self.min_ms, 2),
        }


@dataclass
class SkippedMeasurement:
    """Processing that could not be measured in this environment."""

    name: str
    reason: str


@dataclass
class BenchReport:
    """Measures of one run and the environment they were made in."""

    environment: dict[str, str | int]
    measurements: list[Measurement] = field(default_factory=list)
    skipped: list[SkippedMeasurement] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "environment": self.environment,
            "measurements": [measurement.to_dict() for measurement in self.measurements],
            "skipped": [asdict(skipped) for skipped in self.skipped],
        }

    def write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    def print_summary(self, previous_medians: dict[str, float]) -> None:
        print(f"\n{'Measure':<34}{'Median ms':>12}{'Min ms':>12}{'Previous':>12}{'Ratio':>8}")
        for measurement in self.measurements:
            previous = previous_medians.get(measurement.name)
            comparison = (
                f"{previous:>12.1f}{measurement.median_ms / previous:>8.2f}"
                if previous
                else f"{'-':>12}{'-':>8}"
            )
            print(
                f"{measurement.name:<34}{measurement.median_ms:>12.1f}"
                f"{measurement.min_ms:>12.1f}{comparison}"
            )
        for skipped in self.skipped:
            print(f"{skipped.name:<34}skipped: {skipped.reason}")


def read_previous_medians(path: Path) -> dict[str, float]:
    """Medians of a previous report by measure name; empty when there is none."""
    if not path.is_file():
        return {}

    report = json.loads(path.read_text(encoding="utf-8"))
    return {
        measurement["name"]: measurement["median_ms"]
        for measurement in report.get("measurements", [])
    }


# ============================================================================
# TIMING
# ============================================================================


def time_runs(
    action: Callable[[], object], repeat: int, before_each: Callable[[], None] | None = None
) -> list[float]:
    """Durations in milliseconds of `repeat` runs; `before_each` is not timed."""
    durations = []
    for _ in range(repeat):
        if before_each:
            before_each()

        started = time.perf_counter()
        action()
        durations.append((time.perf_counter() - started) * 1000)
    return durations


def wait_for_cache(manager: LocalizedCacheManager) -> None:
    """Prepare a cache the way the application starts, and wait for its outcome."""
    loop = QEventLoop()
    outcome: list[bool | str] = []

    def finish(result: bool | str) -> None:
        outcome.append(result)
        loop.quit()

    manager.cache_ready.connect(finish)
    manager.cache_error.connect(finish)
    try:
        manager.prepare_cache()
        if not outcome:
            loop.exec()
    finally:
        manager.cache_ready.disconnect(finish)
        manager.cache_error.disconnect(finish)

    if outcome != [True]:
        raise RuntimeError(f"{manager.cache_label} not ready: {outcome}")


# ============================================================================
# BENCHMARK
# ============================================================================


@dataclass(frozen=True)
class SequenceSelection:
    """Editorial order of the largest sequence of a game, with what precedes it."""

    seq_idx: int
    order: list[ComponentReference]
    earlier: set[ComponentReference]
    selection: set[ComponentReference]

    @classmethod
    def largest(cls, game: GameDefinition) -> SequenceSelection:
        """Select every component of every sequence; measure the largest one."""
        orders = [
            [
                reference
                for reference in ComponentReference.from_string_list(list(sequence.order))
                if not PauseEntry.is_pause(str(reference))
            ]
            for sequence in game.sequences
        ]
        seq_idx = max(range(len(orders)), key=lambda index: len(orders[index]))

        return cls(
            seq_idx=seq_idx,
            order=orders[seq_idx],
            earlier={reference for order in orders[:seq_idx] for reference in order},
            selection={reference for order in orders for reference in order},
        )


class CoreBenchmark:
    """Measures the core processings against the shipped catalogue."""

    def __init__(self, repeat: int, game_id: str, tp2_dir: Path | None) -> None:
        self.repeat = repeat
        self.game_id = game_id
        self.tp2_dir = tp2_dir

        self.catalogue = CatalogueLocation.active()
        self.work_dir = VAR_DIR / "bench"
        self.report = BenchReport(environment=self._environment())

        # One cache directory per manager: a cold build of one never removes the other
        self.mod_manager = ModManager(
            self.catalogue.mods_dir, cache_dir=self.work_dir / "cache" / "mods"
        )
        self.rule_manager = RuleManager(
            self.mod_manager,
            self.catalogue.rules_dir,
            mods_dir=self.mod_manager.mods_dir,
            cache_dir=self.work_dir / "cache" / "rules",
        )

    def run(self) -> BenchReport:
        """Run every measure; a later measure relies on the caches loaded by the first ones."""
        self._measure_cache_builds()
        self._measure_cache_loads()

        game = self._load_game()
        sequence = SequenceSelection.largest(game)
        self.report.environment["selection_size"] = len(sequence.selection)
        self.report.environment["sequence_size"] = len(sequence.order)

        self._measure_selection_validation(sequence)
        self._measure_order_validation(sequence)
        self._measure_preferred_order(sequence)
        self._measure_auto_resolve(game, sequence)
        self._measure_journal_decisions(sequence)
        self._measure_tp2_parsing()
        self._measure_tree_verification()
        self._measure_catalogue_archive()
        return self.report

    # ========================================
    # CATALOGUE CACHES
    # ========================================

    def _measure_cache_builds(self) -> None:
        for manager, name in ((self.mod_manager, "mods"), (self.rule_manager, "rules")):
            durations = time_runs(
                lambda manager=manager: wait_for_cache(manager),
                self.repeat,
                before_each=lambda manager=manager: self._clear_cache(manager),
            )
            self._add(
                f"catalogue.{name}.cold_start",
                f"prepare_cache() without cache: fingerprint, build of every language, load ({name})",
                durations,
            )

        self.report.environment["mods"] = len(self.mod_manager.get_all_mods())
        self.report.environment["rules"] = len(self.rule_manager._all_rules)

    def _measure_cache_loads(self) -> None:
        managers = (self.mod_manager, self.rule_manager)
        self._add(
            "catalogue.freshness",
            "needs_cache_rebuild() of mods and rules: fingerprint of every source",
            time_runs(
                lambda: [manager.needs_cache_rebuild() for manager in managers], self.repeat
            ),
        )
        self._add(
            "catalogue.warm_load",
            "load_cache() of mods then rules for the current language",
            time_runs(lambda: [manager.load_cache() for manager in managers], self.repeat),
        )

    @staticmethod
    def _clear_cache(manager: LocalizedCacheManager) -> None:
        shutil.rmtree(manager.cache_dir, ignore_errors=True)
        manager.cache_dir.mkdir(parents=True)

    # ========================================
    # RULES AND ORDER
    # ========================================

    def _load_game(self) -> GameDefinition:
        game_manager = GameManager(self.catalogue.games_dir)
        game_manager.load_games()

        game = game_manager.get(self.game_id)
        if game is None:
            raise SystemExit(f"Unknown game: {self.game_id}")
        return game

    def _measure_selection_validation(self, sequence: SequenceSelection) -> None:
        violations = self.rule_manager.selection_violations(sequence.selection)
        self._add(
            "rules.selection_violations",
            "selection_violations() of every component of the game",
            time_runs(
                lambda: self.rule_manager.selection_violations(sequence.selection), self.repeat
            ),
            violations=len(violations),
        )

    def _measure_order_validation(self, sequence: SequenceSelection) -> None:
        def validate() -> list:
            # No moved component: a full validation every time
            return self.rule_manager.validate_order(
                self.game_id,
                sequence.seq_idx,
                sequence.order,
                None,
                sequence.earlier,
                set(),
                sequence.selection,
            )

        self._add(
            "order.validate_order",
            "Full validate_order() of the editorial order of the largest sequence",
            time_runs(validate, self.repeat),
            violations=len(validate()),
        )

    def _measure_preferred_order(self, sequence: SequenceSelection) -> None:
        def schedule() -> object:
            return self.rule_manager.preferred_order(
                sequence.order, sequence.earlier, sequence.selection
            )

        suggested = schedule()
        self._add(
            "order.preferred_order",
            "preferred_order() of the editorial order of the largest sequence",
            time_runs(schedule, self.repeat),
            scheduled=len(suggested.components),
            cycle=len(suggested.cycle),
        )

    def _measure_auto_resolve(self, game: GameDefinition, sequence: SequenceSelection) -> None:
        candidates = sorted(sequence.selection, key=str)
        sampled = set(random.Random(RESOLVE_SEED).sample(candidates, RESOLVE_SELECTION_SIZE))

        controller = SelectionController()
        controller.set_game(game)
        # Replaces what set_game() forced: the measured selection stays the sampled one
        indexes = IndexManager.get_indexes()
        indexes.selection_index.clear()
        indexes.selection_index.update(sampled)
        orchestrator = ValidationOrchestrator(self.rule_manager, controller)

        violations = self.rule_manager.selection_violations(sampled)
        references = list(
            dict.fromkeys(violation.affected_components[0] for violation in violations)
        )[:RESOLVE_REFERENCE_COUNT]
        if not references:
            self._skip("order.auto_resolve", "no violation in the sampled selection")
            return

        proposals = [orchestrator.auto_resolve(reference) for reference in references]
        self._add(
            "order.auto_resolve",
            f"auto_resolve() of the first {len(references)} references in violation "
            f"of a sampled selection",
            time_runs(
                lambda: [orchestrator.auto_resolve(reference) for reference in references],
                self.repeat,
            ),
            selection=len(sampled),
            references=len(references),
            resolved=sum(proposal is not None for proposal in proposals),
        )

    # ========================================
    # INSTALLATION JOURNAL
    # ========================================

    def _measure_journal_decisions(self, sequence: SequenceSelection) -> None:
        journal = self._journal_of(sequence)
        operations = journal.sequences[0].operations
        # Spread over the sequence, like the failures of a large batch
        step = len(operations) // JOURNAL_DECIDED_FAILURES
        failed = list(range(0, step * JOURNAL_DECIDED_FAILURES, step))

        def fail_again() -> None:
            for position in failed:
                operations[position].status = ComponentStatus.ERROR
                operations[position].decision = None

        def accept_failures() -> None:
            journal.decide_many(
                JournalDecision(0, position, OperationDecision.ACCEPT_FAILURE)
                for position in failed
            )

        def project_losses() -> set[tuple[int, int]]:
            return journal.blocked_positions(self.rule_manager, preview=True)

        fail_again()
        self._add(
            "journal.blocked_positions",
            f"blocked_positions() previewing {len(failed)} failures awaiting a decision "
            f"in the journal of the largest sequence",
            time_runs(project_losses, self.repeat),
            operations=len(operations),
            blocked=len(project_losses()),
        )
        self._add(
            "journal.decide_failures",
            f"Accept {len(failed)} failures of a batch in the journal of the largest sequence",
            time_runs(accept_failures, self.repeat, before_each=fail_again),
            operations=len(operations),
            decisions=len(failed),
        )
        self._add(
            "journal.to_document",
            "to_document() of the journal of the largest sequence, without writing it",
            time_runs(journal.to_document, self.repeat),
            journal_bytes=journal.path.stat().st_size,
        )

    def _journal_of(self, sequence: SequenceSelection) -> InstallationJournal:
        """Saved journal planning every component of the sequence, each one already tried."""
        folder = self.work_dir / "journal-game"
        folder.mkdir(parents=True)
        references = [str(reference) for reference in sequence.order]
        plan = RunPlan(
            self.game_id,
            {"game": str(folder)},
            {0: references},
            sorted(str(reference) for reference in sequence.selection),
            "en_US",
            ["en_US"],
            True,
        )
        operations = [
            Operation(
                reference,
                reference.split(":", 1)[0],
                0,
                position,
                ["1"],
                [],
                [],
                "std",
                version="v1",
                status=ComponentStatus.SUCCESS,
                evidence=AttemptEvidence(0, ComponentStatus.SUCCESS, in_log=True),
                messages=["installed"],
                archive_owner=reference.split(":", 1)[0],
                archive_sha256="a" * 64,
            )
            for position, reference in enumerate(references)
        ]
        journal = InstallationJournal(
            folder / "installation-run.json",
            plan,
            [RunSequence(str(folder), RunSequence.identify(folder), operations)],
        )
        journal.save()
        return journal

    # ========================================
    # TP2 PARSING
    # ========================================

    def _measure_tp2_parsing(self) -> None:
        name = "tp2.parse_largest"
        if self.tp2_dir is None:
            self._skip(name, "no --tp2-dir given")
            return

        tp2_files = sorted(
            self.tp2_dir.rglob("*.tp2"), key=lambda path: path.stat().st_size, reverse=True
        )[:TP2_FILE_COUNT]
        if not tp2_files:
            self._skip(name, f"no TP2 file under {self.tp2_dir}")
            return

        failures: list[Path] = []

        def parse_all() -> None:
            failures.clear()
            for tp2_file in tp2_files:
                try:
                    WeiDUTp2Parser(tp2_file.parent).parse_file(tp2_file)
                except Exception:
                    failures.append(tp2_file)

        self._add(
            name,
            f"Parse of the {len(tp2_files)} largest TP2 files, includes and TRA included",
            time_runs(parse_all, self.repeat),
            files=len(tp2_files),
            failures=len(failures),
        )

    # ========================================
    # ARCHIVES
    # ========================================

    def _measure_tree_verification(self) -> None:
        tree = self.work_dir / "wide-tree"
        (tree / "empty").mkdir(parents=True)
        for index in range(WIDE_DIRECTORY_FILE_COUNT):
            (tree / f"file{index:05}.txt").write_bytes(b"x")

        result = ArchiveExtractor._verify_tree(tree, ExtractionLimits())
        self._add(
            "archive.verify_tree_wide",
            f"_verify_tree() of one directory of {WIDE_DIRECTORY_FILE_COUNT} files",
            time_runs(
                lambda: ArchiveExtractor._verify_tree(tree, ExtractionLimits()), self.repeat
            ),
            entries=result.entries,
            size=result.size,
        )

    def _measure_catalogue_archive(self) -> None:
        archive = self._zip_catalogue()
        extract_dir = self.work_dir / "catalogue-extracted"
        updater = DataUpdater()

        self._add(
            "catalogue.zip_validate",
            "DataUpdater._validate_zip() of the shipped catalogue zipped (testzip CRC)",
            time_runs(lambda: updater._validate_zip(archive), self.repeat),
            archive_bytes=archive.stat().st_size,
        )
        self._add(
            "catalogue.zip_extract",
            "DataUpdater._extract_zip() of the shipped catalogue zipped",
            time_runs(
                lambda: updater._extract_zip(archive, extract_dir),
                self.repeat,
                before_each=lambda: shutil.rmtree(extract_dir, ignore_errors=True),
            ),
        )

    def _zip_catalogue(self) -> Path:
        archive = self.work_dir / "catalogue.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
            for path in sorted(self.catalogue.root.rglob("*")):
                if path.is_file():
                    zf.write(path, path.relative_to(self.catalogue.root).as_posix())
        return archive

    # ========================================
    # HELPERS
    # ========================================

    def _add(
        self, name: str, description: str, durations: list[float], **details: int | str
    ) -> None:
        measurement = Measurement(name, description, durations, details)
        self.report.measurements.append(measurement)
        print(f"{name}: {measurement.median_ms:.1f} ms", flush=True)

    def _skip(self, name: str, reason: str) -> None:
        self.report.skipped.append(SkippedMeasurement(name, reason))
        print(f"{name}: skipped ({reason})", flush=True)

    def _environment(self) -> dict[str, str | int]:
        return {
            "date": datetime.now().isoformat(timespec="seconds"),
            "commit": _git_commit(),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "game": self.game_id,
            "repeat": self.repeat,
        }


def _git_commit() -> str:
    """Current commit, marked when the working tree has changes; empty outside git."""
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        status = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return ""
    return f"{commit}+dirty" if status.strip() else commit


# ============================================================================
# ENTRY POINT
# ============================================================================


@contextmanager
def isolated_application() -> Iterator[None]:
    """Qt application and translator of a headless run; the temporary VAR_DIR is removed after."""
    app = QCoreApplication(sys.argv[:1])
    get_translator()
    try:
        yield
    finally:
        del app
        shutil.rmtree(VAR_DIR, ignore_errors=True)


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repeat", type=int, default=DEFAULT_REPEAT, help="runs per measure")
    parser.add_argument(
        "--game", default=DEFAULT_GAME, help="game whose sequences are measured"
    )
    parser.add_argument("--tp2-dir", type=Path, help="folder searched for TP2 files to parse")
    parser.add_argument("--report", type=Path, default=REPORT_PATH, help="report written")
    parser.add_argument(
        "--compare", type=Path, help="report compared with, the previous report by default"
    )
    return parser.parse_args()


def main() -> None:
    arguments = parse_arguments()
    if arguments.repeat < 1:
        raise SystemExit("--repeat must be at least 1")

    previous_medians = read_previous_medians(arguments.compare or arguments.report)
    with isolated_application():
        report = CoreBenchmark(arguments.repeat, arguments.game, arguments.tp2_dir).run()

    report.print_summary(previous_medians)
    report.write(arguments.report)
    print(f"\nReport: {arguments.report}")


if __name__ == "__main__":
    main()
