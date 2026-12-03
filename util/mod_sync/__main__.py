"""Main entry point for mod synchronization tool.

Can be run in two modes:
1. GUI mode (default): python -m util.mod_sync
2. CLI mode: python -m util.mod_sync --cli [options]
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
import logging
from pathlib import Path
import signal
import sys
import threading
from types import FrameType
from typing import TYPE_CHECKING

from core.enums.GameEnum import GameEnum
from util.mod_sync.constants import MOD_SYNC_ARCHIVES_DIR

if TYPE_CHECKING:
    from util.mod_sync.models.sync_progress import ListStep, ModEntry, SyncStep
    from util.mod_sync.models.sync_result import ModSyncResult
    from util.mod_sync.orchestrator import ModSyncOrchestrator


# Exit code of the command line run stopped by Ctrl+C, the shell convention for SIGINT
MOD_SYNC_STOPPED_EXIT_CODE = 130


class ConsoleObserver:
    """Prints the mod being processed, with its rank among the selected mods."""

    def __init__(self) -> None:
        self._total = 0
        self._current = 0

    def list_progress(self, step: ListStep, done: int, total: int) -> None:
        # Each LCC download is printed, and the beginning of the other readings
        if step.value == "lcc_download":
            print(f"Downloading LCC file {done + 1}/{total}")
        elif step.value == "catalogue":
            print("Indexing the catalogued components")
        elif step.value == "definitions" and done == 0:
            print(f"Reading the definitions of {total} LCC mods")

    def mods_selected(self, entries: list[ModEntry]) -> None:
        self._total = len(entries)

    def mod_started(self, tp2_name: str) -> None:
        self._current += 1
        print(f"[{self._current}/{self._total}] Processing: {tp2_name}")

    def step_started(self, tp2_name: str, step: SyncStep) -> None:
        pass

    def step_progress(self, tp2_name: str, done: int, total: int) -> None:
        pass

    def mod_finished(self, result: ModSyncResult) -> None:
        pass

    def rules_progress(self, done: int, total: int) -> None:
        if done == 0:
            print(f"Resolving TP2/INI rules: {total} mods")
        elif done == total:
            print("TP2/INI rules written")


class InterruptStopsRun:
    """Turns a first Ctrl+C into a stop of the run; a second one interrupts it at once.

    The stop is honoured between two steps of a mod or two blocks of a
    download, so nothing is left half written; a forced interruption gives
    no such guarantee.
    """

    def __init__(self, cancel_event: threading.Event) -> None:
        self._cancel_event = cancel_event
        self._previous_handler: Callable[[int, FrameType | None], object] | int | None = (
            signal.SIG_DFL
        )

    def __enter__(self) -> InterruptStopsRun:
        self._previous_handler = signal.signal(signal.SIGINT, self._interrupted)
        return self

    def __exit__(self, *exc_info: object) -> None:
        signal.signal(signal.SIGINT, self._previous_handler)

    def _interrupted(self, signal_number: int, frame: FrameType | None) -> None:
        if self._cancel_event.is_set():
            raise KeyboardInterrupt

        self._cancel_event.set()
        print("Stopping synchronization... (Ctrl+C again to quit at once)", file=sys.stderr)


def setup_logging(verbose: bool = False) -> None:
    """Setup logging configuration.

    Args:
        verbose: Enable debug logging
    """
    level = logging.DEBUG if verbose else logging.WARNING
    logging.basicConfig(
        level=level,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def run_gui() -> None:
    """Run GUI mode."""
    from PySide6.QtWidgets import QApplication

    from core.TranslationManager import get_translator
    from ui.Stylesheet import apply_theme
    from util.mod_sync.gui.sync_dialog import ModSyncDialog
    from util.mod_sync.gui.sync_settings import open_sync_settings, read_sync_language

    app = QApplication(sys.argv)
    app.setApplicationName("BWS-EE Mod Sync")
    app.setOrganizationName("BWS-EE")
    apply_theme(app)

    # The translator needs the application before any text is translated
    get_translator(app).set_language(read_sync_language(open_sync_settings()))

    dialog = ModSyncDialog()
    dialog.show()

    sys.exit(app.exec())


def run_cli(args: argparse.Namespace) -> None:
    """Run CLI mode.

    Args:
        args: Parsed command line arguments
    """
    from util.mod_sync.models.sync_result import ModFilter, SyncConfig
    from util.mod_sync.orchestrator import ModSyncOrchestrator

    config = SyncConfig(
        archives_dir=Path(args.archives_dir),
        github_token=args.github_token,
        create_new=not args.no_create,
        skip_new_without_files=not args.keep_new_without_files,
        mod_filter=ModFilter(tp2_names=frozenset(args.only), games=frozenset(args.game)),
    )

    cancel_event = threading.Event()
    try:
        orchestrator = ModSyncOrchestrator(config)
        apply_pins(orchestrator, args.pin, args.unpin)
        with InterruptStopsRun(cancel_event):
            stats = orchestrator.run(ConsoleObserver(), cancel_event)

        # Display summary
        print(stats.get_summary())

        # Display component changes to review
        if component_report := stats.get_component_report():
            print(component_report)

        # Display source checks report
        if source_report := stats.get_source_report():
            print(source_report)

        # Display errors if any
        if stats.errors > 0:
            print("\nErrors:")
            for result in stats.results:
                if result.status.value == "error":
                    print(f"  ✗ {result.tp2_name}: {result.message}")

        # Exit with error code if the run was stopped or there were errors
        if stats.stopped:
            print(
                "TP2/INI rules not written: synchronize the processed mods again "
                "up to the end of the run"
            )
            sys.exit(MOD_SYNC_STOPPED_EXIT_CODE)
        sys.exit(1 if stats.errors > 0 else 0)

    except KeyboardInterrupt:
        print("Synchronization interrupted", file=sys.stderr)
        sys.exit(MOD_SYNC_STOPPED_EXIT_CODE)
    except Exception as e:
        print(f"Fatal error: {e}", file=sys.stderr)
        sys.exit(1)


def parse_pin(value: str) -> tuple[str, str]:
    """Parse a --pin value "TP2=REF"."""
    tp2_name, separator, ref = value.partition("=")
    if not separator or not tp2_name or not ref:
        raise argparse.ArgumentTypeError(f"expected TP2=REF, got {value!r}")
    return tp2_name, ref


def apply_pins(
    orchestrator: ModSyncOrchestrator, pins: list[tuple[str, str]], unpins: list[str]
) -> None:
    """Record the requested pins before synchronizing; any failure stops the run."""
    from util.mod_sync.sources.github_recipes import DirectPin

    for tp2_name in unpins:
        if not orchestrator.unpin(tp2_name):
            print(f"{tp2_name} was not pinned")

    for tp2_name, ref in pins:
        recipe = orchestrator.pin(tp2_name, ref)
        if isinstance(recipe, DirectPin):
            print(f"Pinned {tp2_name} to the archive link {recipe.url}")
        else:
            print(
                f"Pinned {tp2_name} to {recipe.version} "
                f"({recipe.mode.value}, {recipe.date:%Y-%m-%d})"
            )


def main() -> None:
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Synchronize mod definitions from multiple sources (LCC, TP2, INI)"
    )

    # Mode selection
    parser.add_argument(
        "--cli",
        action="store_true",
        help="Run in CLI mode instead of GUI",
    )

    # CLI-specific arguments
    parser.add_argument(
        "--archives-dir",
        type=str,
        default=str(MOD_SYNC_ARCHIVES_DIR),
        help=(
            "Path to archives directory: archives newly served or without size and hash "
            f"are downloaded there to be validated (default: {MOD_SYNC_ARCHIVES_DIR})"
        ),
    )
    parser.add_argument(
        "--github-token",
        type=str,
        help="GitHub API token for higher rate limits",
    )
    parser.add_argument(
        "--no-create",
        action="store_true",
        help="Don't create new definitions",
    )
    parser.add_argument(
        "--keep-new-without-files",
        action="store_true",
        help=(
            "Create new definitions even when no source provides their files; by default, "
            "a new mod is only created with files"
        ),
    )
    parser.add_argument(
        "--pin",
        type=parse_pin,
        action="append",
        default=[],
        metavar="TP2=REF",
        help=(
            "Download a GitHub mod from a commit instead of its latest release: "
            "REF is a branch (follows its last commit), a commit hash or branch@hash "
            "(stays on that commit). Prefix REF with https://github.com/OWNER/REPO# "
            "to persist a repository override; later pins without a URL keep it. "
            "A link without # is an archive link (GitHub or elsewhere), downloaded as is: "
            "the files of the mod no longer change, and other LCC archive links are reported"
        ),
    )
    parser.add_argument(
        "--unpin",
        action="append",
        default=[],
        metavar="TP2",
        help="Download a pinned mod from its sources again",
    )
    parser.add_argument(
        "--only",
        nargs="+",
        action="extend",
        default=[],
        metavar="TP2",
        help="Only synchronize these mods (tp2 names, case-insensitive)",
    )
    parser.add_argument(
        "--game",
        nargs="+",
        action="extend",
        default=[],
        choices=[game.value for game in GameEnum],
        help="Only synchronize mods supporting at least one of these games",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable verbose logging",
    )

    args = parser.parse_args()

    # Setup logging
    setup_logging(args.verbose)

    # Run appropriate mode
    if args.cli:
        run_cli(args)
    else:
        run_gui()


if __name__ == "__main__":
    main()
