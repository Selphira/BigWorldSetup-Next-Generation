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

from constants import (
    MOD_SYNC_GITHUB_CHECK_INTERVAL_HOURS,
    MOD_SYNC_STOPPED_EXIT_CODE,
    MOD_SYNC_WEASEL_CHECK_INTERVAL_HOURS,
)
from core.enums.GameEnum import GameEnum

if TYPE_CHECKING:
    from util.mod_sync.models.sync_progress import ModEntry, SyncStep
    from util.mod_sync.models.sync_result import ModSyncResult
    from util.mod_sync.orchestrator import ModSyncOrchestrator


class ConsoleObserver:
    """Prints the mod being processed, with its rank among the selected mods."""

    def __init__(self) -> None:
        self._total = 0
        self._current = 0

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
        definitions_dir=Path(args.definitions_dir),
        archives_dir=Path(args.archives_dir),
        mods_dir=Path(args.mods_dir) if args.mods_dir else None,
        force_lcc_refresh=args.force_refresh,
        github_token=args.github_token,
        create_new=not args.no_create,
        update_existing=not args.no_update,
        extract_tp2=not args.no_tp2,
        extract_ini=not args.no_ini,
        extract_archives=args.extract_archives,
        # A pin is applied by the run it is recorded in
        check_sources=args.check_sources or bool(args.pin) or bool(args.unpin),
        skip_new_without_files=not args.keep_new_without_files,
        github_check_interval_hours=args.github_interval,
        weasel_check_interval_hours=args.weasel_interval,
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
    for tp2_name in unpins:
        if not orchestrator.unpin(tp2_name):
            print(f"{tp2_name} was not pinned")

    for tp2_name, ref in pins:
        recipe = orchestrator.pin(tp2_name, ref)
        print(
            f"Pinned {tp2_name} to {recipe.version} ({recipe.mode.value}, {recipe.date:%Y-%m-%d})"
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
        "--definitions-dir",
        type=str,
        default="data/mods",
        help="Path to definitions directory (default: data/mods)",
    )
    parser.add_argument(
        "--archives-dir",
        type=str,
        help=(
            "Path to archives directory, required with --cli: archives newly served "
            "or without size and hash are downloaded there to be validated"
        ),
    )
    parser.add_argument(
        "--mods-dir",
        type=str,
        help="Path to extracted mods directory",
    )
    parser.add_argument(
        "--force-refresh",
        action="store_true",
        help="Force LCC cache refresh",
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
            "the source of a new mod is checked and the mod is only created with files"
        ),
    )
    parser.add_argument(
        "--no-update",
        action="store_true",
        help="Don't update existing definitions",
    )
    parser.add_argument(
        "--no-tp2",
        action="store_true",
        help="Don't extract from TP2 files",
    )
    parser.add_argument(
        "--no-ini",
        action="store_true",
        help="Don't extract from INI files",
    )
    parser.add_argument(
        "--extract-archives",
        action="store_true",
        help="Extract archives for TP2/INI parsing (only .tp2/.tra files)",
    )
    parser.add_argument(
        "--seven-z-path",
        type=str,
        default="7z",
        help="Path to 7z executable (default: 7z)",
    )
    parser.add_argument(
        "--check-sources",
        "--check-github",
        dest="check_sources",
        action="store_true",
        help=(
            "Check the download source of each mod (GitHub release or pinned commit, "
            "Weasel Mods page) for a new publication; --check-github is an alias"
        ),
    )
    parser.add_argument(
        "--github-interval",
        type=float,
        default=MOD_SYNC_GITHUB_CHECK_INTERVAL_HOURS,
        metavar="HOURS",
        help=(
            "Minimal delay between two GitHub checks of a mod, 0 to always check "
            f"(default: {MOD_SYNC_GITHUB_CHECK_INTERVAL_HOURS:g})"
        ),
    )
    parser.add_argument(
        "--weasel-interval",
        type=float,
        default=MOD_SYNC_WEASEL_CHECK_INTERVAL_HOURS,
        metavar="HOURS",
        help=(
            "Minimal delay between two Weasel Mods checks of a mod, 0 to always check "
            f"(default: {MOD_SYNC_WEASEL_CHECK_INTERVAL_HOURS:g})"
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
            "Implies --check-sources"
        ),
    )
    parser.add_argument(
        "--unpin",
        action="append",
        default=[],
        metavar="TP2",
        help="Download a pinned mod from its latest release again. Implies --check-sources",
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
    if args.cli and not args.archives_dir:
        parser.error("--archives-dir is required with --cli: archives are validated there")

    # Setup logging
    setup_logging(args.verbose)

    # Run appropriate mode
    if args.cli:
        run_cli(args)
    else:
        run_gui()


if __name__ == "__main__":
    main()
