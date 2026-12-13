"""Core installation engine with all AutoIt logic ported to Python."""

from collections.abc import Callable, Iterator
import logging
from pathlib import Path
import re
import shutil
from typing import Any

from constants import (
    DWN_TP2_LANGUAGE,
    DWN_TP2_PREFIX,
    EXTRACT_DIR,
    TP2_EXTENSION,
    WEIDU_SETUP_PREFIX,
)
from core.atomic_io import write_text_atomic
from core.Mod import Mod
from core.PathCase import resolve_case_or_keep
from core.Platform import EXECUTABLE_SUFFIX, make_executable
from core.tp2.Tp2Models import WeiDUTp2
from core.tp2.WeiDUTp2Parser import WeiDUTp2Parser
from core.TranslationManager import tr
from core.validators.StructureValidator import StructureValidator
from core.weidu_types import (
    DEFAULT_STRINGS,
    WEIDU_TRANSLATION_KEYS,
    AttemptEvidence,
    BatchOutcome,
    ComponentInfo,
    ComponentStatus,
    InstallResult,
    ProcessCallbacks,
    ProcessResult,
)
from core.WeiDUDebugParser import WeiDUDebugParser
from core.WeiDULogParser import WeiDULogParser, weidu_log_path

logger = logging.getLogger(__name__)

# Mod identifiers allowed in a generated file name and TP2 script: a Windows file
# name without "~" and "%", which WeiDU reads in a TP2, nor a leading dot or space
SAFE_MOD_ID = re.compile(r'[^<>:"/\\|?*~%.\s\x00-\x1f][^<>:"/\\|?*~%\x00-\x1f]*(?<=\S)')

# WeiDU executable, and the extracted folders searched after the game folder itself
WEIDU_EXE_NAME = f"weidu{EXECUTABLE_SUFFIX}"
WEIDU_EXTRACTED_FOLDERS = ("weidu64", "weidu")

# Options of every WeiDU process: no pause, no update, no viewing of the readme
WEIDU_UNATTENDED_OPTIONS = ("--no-exit-pause", "--noautoupdate", "--skip-at-view")


class _OutputRelay:
    """Forward the WeiDU output and report each component of the batch it reaches."""

    def __init__(self, callbacks: ProcessCallbacks, starts: Callable[[str], bool]):
        self._callbacks = callbacks
        self._starts = starts
        self._pending = ""
        self._reached = -1

    def __call__(self, text: str, stream_type: str) -> None:
        """Relay one chunk of output; components are detected on complete lines."""
        self._callbacks.output(text, stream_type)
        if stream_type != "stdout":
            return
        *lines, self._pending = (self._pending + text).split("\n")
        for line in lines:
            if self._starts(line):
                self._reached += 1
                self._callbacks.component_reached(self._reached)


# ============================================================================
# Installer Engine
# ============================================================================


class WeiDUInstallerEngine:
    """WeiDU installation engine."""

    def __init__(self, game_dir: str | Path):
        self.game_dir = Path(game_dir)
        self.weidu_exe: Path | None = None
        self.tp2_parser = WeiDUTp2Parser(self.game_dir)

    # ------------------------------------------------------------------
    # Paths
    # ------------------------------------------------------------------

    def setup_exe(self, tp2: str) -> Path:
        """Get the path to the WeiDU executable."""
        return self.game_dir / f"{WEIDU_SETUP_PREFIX}{tp2}{EXECUTABLE_SUFFIX}"

    def debug_file(self, tp2: str) -> Path:
        """Get the path to the debug file."""
        return self.debug_file_in(self.game_dir, tp2)

    @staticmethod
    def debug_file_in(game_dir: Path, tp2: str) -> Path:
        """Path of the DEBUG file that WeiDU writes for a TP2 in a game folder."""
        return resolve_case_or_keep(game_dir, f"{WEIDU_SETUP_PREFIX}{tp2}.debug".upper())

    def debug_backup_file(self, tp2: str) -> Path:
        """Get the path to the debug backup file."""
        return resolve_case_or_keep(
            self.game_dir, f"{WEIDU_SETUP_PREFIX}{tp2}.debug_backup".upper()
        )

    @property
    def weidu_log(self) -> Path:
        """Get the path to the WeiDU log."""
        return weidu_log_path(self.game_dir)

    @property
    def weidu_conf(self) -> Path:
        """Get the path to the weidu.conf."""
        return self.game_dir / "weidu.conf"

    # ------------------------------------------------------------------
    # Core API
    # ------------------------------------------------------------------

    def install_components(
        self,
        tp2: str,
        components: list[ComponentInfo],
        language: str,
        extra_args: list[str] | None,
        input_lines: list[str] | None,
        runner_factory: Callable[..., Any],
        callbacks: ProcessCallbacks | None = None,
    ) -> dict[str, InstallResult]:
        """Install one batch of components and prove the outcome of each one.

        Args:
            tp2: Name of the tp2 file (without extension)
            components: Components installed by the same WeiDU process
            language: WeiDU language index
            extra_args: Optional extra WeiDU arguments
            input_lines: Answers sent to WeiDU prompts
            runner_factory: Builds the process runner from (cmd, cwd, input_lines,
                on_output, on_error)
            callbacks: Hooks around the process; `before_launch` runs once every
                preparation succeeded and may raise to prevent the launch

        Returns:
            Results by component reference
        """
        callbacks = callbacks or ProcessCallbacks()

        tp2_path = StructureValidator.locate_tp2(self.game_dir, tp2)
        if tp2_path is None:
            return self._failed_results(components, self._missing_tp2_message(tp2, components))

        if not self._create_or_update_setup(tp2):
            return self._failed_results(
                components, f"Failed to create {self.setup_exe(tp2).name}"
            )

        definition = self._parse_definition(tp2_path)
        strings = self.get_weidu_strings(definition, language)
        try:
            self._backup_debug(tp2)
        except OSError as error:
            return self._failed_results(
                components,
                tr(
                    "page.installation.debug_locked",
                    file=self.debug_file(tp2).name,
                    error=error,
                ),
            )

        cmd = self._build_command(tp2, components, language, extra_args)
        callbacks.command_created(cmd)
        callbacks.before_launch()

        starts = WeiDUDebugParser().component_start_matcher(strings)
        runner = runner_factory(
            cmd,
            self.game_dir,
            input_lines,
            on_output=_OutputRelay(callbacks, starts),
            on_error=callbacks.error,
        )
        callbacks.runner_created(runner)
        try:
            outcome = runner.run()
        finally:
            callbacks.runner_finished()

        return self._collect_results(tp2, components, language, definition, strings, outcome)

    def install_no_weidu_components(
        self,
        mod_id: str,
        components: list[ComponentInfo],
        runner_factory: Callable[..., Any],
        callbacks: ProcessCallbacks | None = None,
    ) -> dict[str, InstallResult]:
        """Register extracted download-only components in WeiDU.log.

        The files are already extracted: a generated TP2 only records the
        components, so that WeiDU.log stays the reference of the installation.
        Uninstalling that entry leaves the extracted files in place.

        Args:
            mod_id: Mod identifier
            components: Download-only components of this mod
            runner_factory: Builds the process runner, as for `install_components`
            callbacks: Hooks around the WeiDU process

        Returns:
            Results by component reference
        """
        mod = components[0].mod
        tp2 = f"{DWN_TP2_PREFIX}{mod_id}"
        try:
            self._verify_extracted_payload(mod)
            self._write_registration_tp2(tp2, mod)
        except (OSError, ValueError) as error:
            return self._failed_results(components, str(error))

        return self.install_components(
            tp2, components, DWN_TP2_LANGUAGE, [], [], runner_factory, callbacks
        )

    def locate_weidu(self) -> bool:
        """Find the WeiDU executable in the game folder, then in the extracted WeiDU folders.

        Returns:
            True when found; `weidu_exe` then holds its path
        """
        try:
            self.weidu_exe = next(
                (path for path in self._weidu_candidates() if path.is_file()), None
            )
            if self.weidu_exe is not None:
                # Run as is to uninstall: the extraction of its archive loses the permission
                make_executable(self.weidu_exe)
        except OSError as error:
            logger.warning("WeiDU search failed: %s", error)
            self.weidu_exe = None
        return self.weidu_exe is not None

    def init_weidu_log(self) -> None:
        """Initialize WeiDU.log file if it doesn't exist."""
        if not self.weidu_log.exists():
            try:
                write_text_atomic(self.weidu_log, "")
                logger.info("Created weidu.log")
            except Exception as e:
                logger.error("Failed to create WeiDU.log: %s", e)
                raise
        else:
            logger.debug("WeiDU.log already exists, skipping initialization")

    def init_weidu_conf(self, language: str) -> None:
        """
        Initialize weidu.conf file if it doesn't exist.

        The weidu.conf file tells WeiDU which language directory to use for dialogs.
        This prevents WeiDU from prompting the user to select a language.

        Args:
            language: Language code to set in the configuration
        """
        if not self.weidu_conf.exists():
            try:
                write_text_atomic(self.weidu_conf, f"lang_dir = {language}\n")
                logger.info("Created weidu.conf with lang_dir = %s", language)
            except Exception as e:
                logger.error("Failed to create weidu.conf: %s", e)
                raise
        else:
            logger.debug("weidu.conf already exists, skipping initialization")

    def uninstall_command(self, tp2_path: str, language: str, numbers: list[str]) -> list[str]:
        """WeiDU command removing components of one TP2, given in reverse log order.

        The components must be the last entries of WeiDU.log: WeiDU would otherwise
        reinstall by itself every component logged after them.

        Args:
            tp2_path: TP2 path as written in WeiDU.log
            language: Language recorded in WeiDU.log for these components
            numbers: Component numbers
        """
        return [
            str(self.weidu_exe),
            tp2_path,
            *WEIDU_UNATTENDED_OPTIONS,
            "--language",
            language,
            "--force-uninstall-list",
            *numbers,
        ]

    def installed_identities(self) -> set[tuple[str, str, str]]:
        """Read WeiDU.log once and return its (TP2, component, language) triples.

        The result is a snapshot: any WeiDU process launched afterwards makes it stale.
        """
        return WeiDULogParser().logged_identities(self.game_dir)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _collect_results(
        self,
        tp2: str,
        components: list[ComponentInfo],
        language: str,
        definition: WeiDUTp2 | None,
        strings: dict[str, str],
        outcome: ProcessResult,
    ) -> dict[str, InstallResult]:
        """Cross-check the DEBUG of this attempt, the exit code and WeiDU.log."""
        stdout, stderr, return_code = outcome.stdout, outcome.stderr, outcome.exit_code

        debug_file = self.debug_file(tp2)
        attempt = WeiDUDebugParser().read_attempt(debug_file, strings=strings)
        report, errors, debug_content = attempt.report, attempt.errors, attempt.content
        statuses = report.statuses
        self._restore_debug(tp2)

        if return_code is None:
            errors = errors + [tr("page.installation.process_not_started")]
        installed = self.installed_identities()
        unlogged = definition.unlogged_components() if definition else set()
        batch = BatchOutcome(
            has_failure=ComponentStatus.ERROR in statuses.values(),
            has_warning=ComponentStatus.WARNING in statuses.values(),
            reliable_mapping=len(statuses) <= len(components),
        )

        results = {}
        for index, comp in enumerate(components):
            key = comp.component.key
            evidence = AttemptEvidence(
                return_code,
                statuses.get(index),
                (tp2.lower(), key, str(language)) in installed,
            )
            status = evidence.conclude(batch, unlogged=key in unlogged)
            messages = report.messages.get(index, [])
            results[comp.comp_id] = InstallResult(
                status=status,
                return_code=-1 if return_code is None else return_code,
                stdout=stdout,
                stderr=stderr,
                warnings=self._warning_details(status, messages, debug_file),
                errors=(messages or errors)
                if status in (ComponentStatus.ERROR, ComponentStatus.UNKNOWN)
                else [],
                debug_log=debug_content if len(components) == 1 else "",
                evidence=evidence,
            )
        return results

    @staticmethod
    def _warning_details(
        status: ComponentStatus, messages: list[str], debug_file: Path
    ) -> list[str]:
        """Warnings printed for a component; WeiDU does not always detail them."""
        if status != ComponentStatus.WARNING:
            return []
        return messages or [tr("page.installation.warning_no_details", file=debug_file.name)]

    @staticmethod
    def _failed_results(
        components: list[ComponentInfo], message: str
    ) -> dict[str, InstallResult]:
        """Results of a batch that failed before WeiDU could start."""
        return {
            comp.comp_id: InstallResult(
                status=ComponentStatus.ERROR,
                return_code=-1,
                stdout="",
                stderr=message,
                warnings=[],
                errors=[message],
                evidence=AttemptEvidence(None, None, in_log=False),
            )
            for comp in components
        }

    @staticmethod
    def _missing_tp2_message(tp2: str, components: list[ComponentInfo]) -> str:
        """Explain why WeiDU cannot start when the TP2 is absent from the game.

        The TP2 of a provided mod may only appear once its provider is
        installed (lolfixer and BWS-FR-Fixpack), so the provider is named.
        """
        mod = components[0].mod if components else None
        if mod is not None and mod.provided_by:
            return tr(
                "page.installation.tp2_missing_provided", tp2=tp2, provider=mod.provided_by
            )
        return tr("page.installation.tp2_missing", tp2=tp2)

    def _verify_extracted_payload(self, mod: Mod) -> None:
        """Raise ValueError unless the download-only files can be found."""
        if not SAFE_MOD_ID.fullmatch(mod.id):
            raise ValueError(tr("page.installation.invalid_mod_id", mod=mod.id))

        if mod.tp2:
            prepared = StructureValidator.locate_tp2(self.game_dir, mod.tp2) is not None
        else:
            folder = self.game_dir / EXTRACT_DIR / mod.id
            prepared = folder.is_dir() and any(path.is_file() for path in folder.rglob("*"))
        if not prepared:
            raise ValueError(tr("page.installation.unverified_files"))

    def _write_registration_tp2(self, tp2: str, mod: Mod) -> None:
        """Write the TP2 that records every download-only component of a mod."""
        numbers = [component.key for component in mod.get_components() if component.is_dwn()]
        if not all(number.isdigit() for number in numbers):
            raise ValueError(tr("page.installation.invalid_mod_id", mod=mod.id))

        script = f"BACKUP ~weidu_external/backup/{tp2}~\nAUTHOR ~BWS-NG~\n"
        for number in numbers:
            label = f"{mod.id} ({number})"
            script += f"BEGIN ~{label}~ DESIGNATED {number}\nPRINT ~{label}~\n"

        target = self.game_dir / f"{WEIDU_SETUP_PREFIX}{tp2}{TP2_EXTENSION}"
        if not target.is_file() or target.read_text(encoding="utf-8") != script:
            write_text_atomic(target, script)
            logger.info("Wrote registration installer %s", target.name)

    def _create_or_update_setup(self, tp2: str) -> bool:
        """
        Create or update setup-{tp2} from the WeiDU executable.

        Outside Windows the copy is made executable: the extraction of the
        WeiDU archive does not keep that permission.

        Args:
            tp2: Name of the tp2 file (without extension)

        Returns:
            True if successful
        """
        setup = self.setup_exe(tp2)
        up_to_date = setup.exists() and setup.stat().st_size == self.weidu_exe.stat().st_size

        try:
            if not up_to_date:
                shutil.copy2(self.weidu_exe, setup)
                logger.info("Created/updated %s", setup.name)
            make_executable(setup)
            return True
        except Exception as e:
            if setup.exists():
                logger.warning("Failed to update %s: %s", setup.name, e)
                return True
            logger.error("Failed to create %s: %s", setup.name, e)
            return False

    def _build_command(self, tp2, components, language, extra_args):
        """
        Build the WeiDU installation command.

        Args:
            tp2: Name of the tp2 file
            components: Components to install
            language: Language code
            extra_args: Optional extra arguments

        Returns:
            Command as list of strings
        """
        cmd = [
            str(self.setup_exe(tp2)),
            *WEIDU_UNATTENDED_OPTIONS,
            "--language",
            str(language),
            "--force-install-list",
            *[component.component.key for component in components],
            "--logapp",
        ]

        if extra_args:
            cmd.extend(extra_args)
        return cmd

    def _backup_debug(self, tp2: str) -> None:
        """Move the existing DEBUG aside, so that WeiDU writes this attempt alone."""
        debug_file = self.debug_file(tp2)
        backup_file = self.debug_backup_file(tp2)

        if not debug_file.exists():
            return

        try:
            if backup_file.exists():
                self._append_debug(backup_file, debug_file, into=backup_file)
            else:
                debug_file.rename(backup_file)
        except OSError:
            logger.error("Could not isolate %s before launching WeiDU", debug_file)
            raise

    def _restore_debug(self, tp2: str) -> None:
        """Put the earlier DEBUG text back in front of the one of this attempt."""
        debug_file = self.debug_file(tp2)
        backup_file = self.debug_backup_file(tp2)

        if not debug_file.exists() or not backup_file.exists():
            return

        try:
            self._append_debug(backup_file, debug_file, into=debug_file)
        except Exception as e:
            logger.warning("Could not restore debug file: %s", e)

    @staticmethod
    def _append_debug(earlier: Path, later: Path, into: Path) -> None:
        """Write the earlier DEBUG text then the later one into one of them, delete the other."""
        later_content = later.read_text(encoding="utf-8", errors="ignore")
        earlier_content = earlier.read_text(encoding="utf-8", errors="ignore")
        write_text_atomic(into, earlier_content + "\n" + later_content)
        (later if into == earlier else earlier).unlink()

    def _parse_definition(self, path: Path) -> WeiDUTp2 | None:
        """Parse a located TP2; None when it cannot be read."""
        try:
            return self.tp2_parser.parse_file(path)
        except Exception as error:
            logger.warning("Could not read %s: %s", path, error)
            return None

    @staticmethod
    def get_weidu_strings(weidu_tp2: WeiDUTp2 | None, language: str) -> dict[str, str]:
        """WeiDU messages as the TP2 translates them in a language.

        Args:
            weidu_tp2: Parsed TP2 definition, or None
            language: Language index (e.g., "0" for first language)

        Returns:
            Translated WeiDU strings; the defaults for what the TP2 does not translate
        """
        if weidu_tp2 is None or not weidu_tp2.languages:
            return DEFAULT_STRINGS
        index = int(language) if language.isdigit() else -1
        if index >= len(weidu_tp2.languages) or index < 0:
            logger.warning(
                "Invalid language index %s for %s, using defaults", language, weidu_tp2.name
            )
            return DEFAULT_STRINGS

        translations = weidu_tp2.translations.get(weidu_tp2.languages[index].language_code, {})
        return {
            key: translations.get(ref_id.removeprefix("@"), DEFAULT_STRINGS[key])
            if ref_id.startswith("@")
            else DEFAULT_STRINGS[key]
            for key, ref_id in WEIDU_TRANSLATION_KEYS.items()
        }

    def _weidu_candidates(self) -> Iterator[Path]:
        """Places of the WeiDU executable, by priority: the game folder, then any folder one level below."""
        yield self.game_dir / WEIDU_EXE_NAME
        extracted = [self.game_dir / EXTRACT_DIR / name for name in WEIDU_EXTRACTED_FOLDERS]
        for folder in [*extracted, self.game_dir]:
            if not folder.is_dir():
                continue
            yield folder / WEIDU_EXE_NAME
            yield from (child / WEIDU_EXE_NAME for child in folder.iterdir())
