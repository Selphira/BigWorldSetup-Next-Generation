"""Main orchestrator for mod synchronization."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import timedelta
import json
import logging
from pathlib import Path, PurePosixPath
import threading
from typing import Any
from urllib.parse import urlparse

from core.ArchiveExtractor import list_archive_files
from core.CompactJSONEncoder import CompactJSONEncoder
from core.mod_definition.CatalogueComponents import CatalogueComponents
from core.mod_definition.DefinitionMerger import DefinitionMerger
from core.mod_definition.IniSource import IniSource
from core.mod_definition.OrderForbids import OrderForbids
from core.mod_definition.RuleExclusions import RuleExclusions
from core.mod_definition.Tp2Rules import RuleOmission
from core.mod_definition.Tp2Source import DeferredTp2Rules, TP2Source, labels_language
from core.NonWeiDUCopyRules import declared_copy_rules, strip_wrappers
from util.mod_sync.constants import LCC_ARCHIVE_LINKS_KEY
from util.mod_sync.extractors.selective_extractor import SelectiveExtractor
from util.mod_sync.models.source_check import (
    ConsultationOutcome,
    SourceCheck,
    SourceIdentity,
    SourceProvider,
    UpdateFinding,
)
from util.mod_sync.models.sync_progress import (
    ListObserver,
    ListStep,
    ModEntry,
    ModProgress,
    SilentSyncObserver,
    SyncCancelled,
    SyncObserver,
    SyncStep,
)
from util.mod_sync.models.sync_result import (
    REVIEW_LINK_ARGUMENT,
    ComponentChanges,
    ModSyncResult,
    ReviewFinding,
    ReviewKind,
    SourceKind,
    SyncConfig,
    SyncReason,
    SyncStats,
    SyncStatus,
)
from util.mod_sync.processors.github_processor import GitHubProcessor, GitHubUnavailableError
from util.mod_sync.sources.archive_source import (
    ArchiveDownloadError,
    ArchiveFile,
    ArchiveSource,
)
from util.mod_sync.sources.github_recipes import (
    REPOSITORY_SEPARATOR,
    DirectPin,
    GitHubRecipe,
    GitHubRecipes,
    stored_reference,
)
from util.mod_sync.sources.github_source import GitHubPinError, GitHubPinnedUpdate, GitHubSource
from util.mod_sync.sources.lcc_source import LCCSource
from util.mod_sync.sources.lcc_urls import archive_file_entry
from util.mod_sync.sources.source_check_log import SourceCheckLog
from util.mod_sync.sources.sync_overrides import LccOverrides, OverridesFile
from util.mod_sync.sources.weasel_source import WeaselSource, WeaselUnavailableError

# Minimal delay between two GitHub checks of a mod (keeps runs under the API rate limit)
MOD_SYNC_GITHUB_CHECK_INTERVAL_HOURS = 4.0

# Minimal delay between two Weasel Mods checks of a mod
MOD_SYNC_WEASEL_CHECK_INTERVAL_HOURS = 4.0

# Schemes of a pin reference naming an archive link rather than a commit
LINK_SCHEMES = ("http", "https")


logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SelectedMod:
    """LCC mod kept by the filter, with its definition as stored before the run.

    Attributes:
        tp2_name: Identifier of the mod in LCC
        lcc_data: What LCC tells about the mod
        definition_path: Existing definition file, or the one to create
        existing: Stored definition; None for a new mod or an unreadable definition
        read_error: Why the stored definition could not be read
    """

    tp2_name: str
    lcc_data: dict
    definition_path: Path
    existing: dict | None = None
    read_error: str | None = None

    @property
    def is_new(self) -> bool:
        return self.existing is None and self.read_error is None

    @property
    def games(self) -> set[str]:
        """Games of the mod: stored games include those derived by the merger (sod, eet)."""
        stored_games = (self.existing or {}).get("games")
        return {
            *(self.lcc_data.get("games") or []),
            *(stored_games if isinstance(stored_games, list) else []),
        }

    @property
    def stored_version(self) -> str | None:
        """Version of the stored definition, before the run."""
        stored_version = (self.existing or {}).get("version")
        return str(stored_version) if stored_version else None

    def entry(self, pin: str | None = None) -> ModEntry:
        """Describe the mod before it is processed, with the reference it is pinned with."""
        stored = self.existing or {}
        return ModEntry(
            tp2_name=self.tp2_name,
            name=self.lcc_data.get("name") or str(stored.get("name") or self.tp2_name),
            local_names=dict(self.lcc_data.get("local_names") or {}),
            version=self.stored_version,
            homepage=self._homepage(self.lcc_data) or self._homepage(stored),
            games=frozenset(game.lower() for game in self.games),
            definition_path=self.definition_path,
            pin=pin,
        )

    def cancelled(self) -> ModSyncResult:
        """Return the result of the mod when the run stops before its end."""
        return ModSyncResult(
            tp2_name=self.tp2_name,
            status=SyncStatus.CANCELLED,
            reason=SyncReason.CANCELLED,
            previous_version=self.stored_version,
            version=self.stored_version,
        )

    @staticmethod
    def _homepage(data: dict) -> str | None:
        links = data.get("links")
        return links.get("homepage") if isinstance(links, dict) else None


@dataclass(frozen=True, slots=True)
class SourceUpdate:
    """What the check of a mod's source brings to its definition.

    Only a check the provider answered is recorded, and a pinned commit only
    moves once the definition using it is saved.

    Attributes:
        check: Check of the source; None when the mod has no source to check
        source: Publication the answered check found the mod downloaded from
        source_name: Merger source of ``data`` ("github", "pin", "weasel", "direct")
        data: Version and files the source brings
        pinned: Commit a pinned mod is now downloaded from
        required_archive: Reason reported when the files of the publication
            cannot be saved, its archive not being downloaded and described
            (size and hash); None when the files need no new archive
        refresh_archive: The local archive may be outdated even under the
            same name and link: download it again
        publication: Publication applied, recorded with the check
        review_findings: Observations of the check calling for a review
    """

    check: SourceCheck | None = None
    source: SourceKind | None = None
    source_name: str = "github"
    data: dict[str, Any] | None = None
    pinned: GitHubPinnedUpdate | None = None
    required_archive: SyncReason | None = None
    refresh_archive: bool = False
    publication: str | None = None
    review_findings: tuple[ReviewFinding, ...] = ()


@dataclass(slots=True)
class PendingRules:
    """Rules of a mod parsed by the first pass, written by the second one.

    Attributes:
        tp2: Requirements of the TP2, resolved once every component is saved
        ini_order: Order rules of the INI; None when no INI was read
    """

    tp2: DeferredTp2Rules | None = None
    ini_order: list[dict] | None = None

    def sources(self) -> dict[str, dict]:
        """Merger sources holding the rules, the TP2 requirements resolved now."""
        sources: dict[str, dict] = {}
        if self.ini_order is not None:
            sources["ini"] = {"order_rules": self.ini_order}
        if self.tp2 is not None:
            sources["tp2"] = {"requirement_rules": self.tp2.build()}
        return sources

    def omissions(self, sources: dict[str, dict]) -> tuple[RuleOmission, ...]:
        rules = sources.get("tp2", {}).get("requirement_rules")
        return rules.omissions if rules is not None else ()


@dataclass(frozen=True, slots=True)
class ProcessedArchives:
    """Files of a mod once the archive of the machine platform is processed.

    Attributes:
        files: File entries, describing the archives obtained
        machine_archive: Archive of the machine platform, if one is available
        unavailable_archive: Archive of the machine platform that had to be
            downloaded or described, and could not be
        download_error: Why an archive of the machine platform could not be downloaded
    """

    files: list
    machine_archive: ArchiveFile | None = None
    unavailable_archive: str | None = None
    download_error: ArchiveDownloadError | None = None


class ModSyncOrchestrator:
    """Main orchestrator for mod definition synchronization."""

    def __init__(self, config: SyncConfig):
        """Initialize orchestrator.

        Args:
            config: Synchronization configuration
        """
        self.config = config
        self.stats = SyncStats()
        self._definition_paths: dict[str, Path] = {}
        self._pending_rules: dict[str, PendingRules] = {}
        # Rules are resolved only after all successful component updates.
        self.catalogue = CatalogueComponents()

        # Ensure the directories written by the run exist; the TP2 parser requires its own
        self.config.definitions_dir.mkdir(parents=True, exist_ok=True)
        self.config.mods_dir.mkdir(parents=True, exist_ok=True)

        # Initialize sources
        self.lcc_source = LCCSource(
            overrides=LccOverrides.load(OverridesFile(config.overrides_file))
        )
        self.rule_exclusions = RuleExclusions.load(config.rule_exclusions_file)
        self.tp2_source = TP2Source(
            config.mods_dir,
            self.catalogue,
            OrderForbids.load(config.order_forbids_file),
            defer_rules=True,
            exclusions=self.rule_exclusions,
        )
        self.ini_source = IniSource(config.mods_dir)
        self.archive_source = ArchiveSource(config.archives_dir)
        self.github_processor = GitHubProcessor(config.github_token)
        self.github_source = GitHubSource(self.github_processor)
        self.weasel_source = WeaselSource()
        self.source_checks = SourceCheckLog(
            config.source_checks_file,
            {
                SourceProvider.GITHUB: timedelta(hours=MOD_SYNC_GITHUB_CHECK_INTERVAL_HOURS),
                SourceProvider.WEASEL: timedelta(hours=MOD_SYNC_WEASEL_CHECK_INTERVAL_HOURS),
            },
        )
        self.github_recipes = GitHubRecipes(config.overrides_file)
        self.selective_extractor = SelectiveExtractor()

    def run(
        self,
        observer: SyncObserver | None = None,
        cancel_event: threading.Event | None = None,
    ) -> SyncStats:
        """Run full synchronization.

        Args:
            observer: Receives the selected mods, then the steps and the result of each one
            cancel_event: Set to stop the run, from another thread: the mod in
                progress and the remaining ones are cancelled, and the TP2 rules
                pass does not take place

        Returns:
            Synchronization statistics
        """
        observer = observer or SilentSyncObserver()
        logger.info("Starting mod synchronization...")
        self.stats = SyncStats()
        self._pending_rules.clear()
        observer.list_progress(ListStep.CATALOGUE, 0, 0)
        self.catalogue.load(self.config.definitions_dir)

        # 1. Fetch LCC data
        lcc_mods = self._read_lcc_mods(observer)
        self.stats.total_lcc_mods = len(lcc_mods)

        # 2. Select the mods to process, the filter seeing their stored games
        selected_mods = self._select_mods(lcc_mods, observer)
        self.stats.selected_mods = len(selected_mods)
        logger.info(f"Processing {len(selected_mods)} of {len(lcc_mods)} LCC mods")
        observer.mods_selected([self._entry(mod) for mod in selected_mods])

        # 3. Update components first, keeping parsed requirements for the second pass.
        results = self._process_selected(selected_mods, observer, cancel_event)

        # 4. Resolve requirements against saved components, regardless of LCC iteration
        # order; a result this pass changes is reported again. A stopped run leaves
        # the saved mods with their stored rules until the next complete run.
        if not self.stats.stopped:
            for revised_result in self._finalize_rules(results, observer):
                observer.mod_finished(revised_result)
        for result in results:
            self.stats.add_result(result)

        logger.info(
            "Synchronization stopped" if self.stats.stopped else "Synchronization complete"
        )
        logger.info(self.stats.get_summary())

        return self.stats

    def list_mods(self, observer: ListObserver | None = None) -> list[ModEntry]:
        """Describe every LCC mod a run may process, with its stored definition, processing none.

        Args:
            observer: Receives the readings done, LCC then the definitions

        Raises:
            RuntimeError: LCC could not be read
        """
        observer = observer or SilentSyncObserver()
        lcc_mods = self._read_lcc_mods(observer)
        return [self._entry(mod) for mod in self._read_mods(lcc_mods, observer)]

    def _entry(self, mod: SelectedMod) -> ModEntry:
        return mod.entry(self.github_recipes.reference(mod.tp2_name))

    def _read_lcc_mods(self, observer: ListObserver) -> dict[str, dict]:
        """Read LCC and index the stored definitions its mods are matched with."""
        self._index_definitions()

        def report_file(downloaded: bool, done: int, total: int) -> None:
            step = ListStep.LCC_DOWNLOAD if downloaded else ListStep.LCC_CACHE
            observer.list_progress(step, done, total)

        if not self.lcc_source.fetch_all(report_file):
            raise RuntimeError("Failed to fetch LCC data")
        return self.lcc_source.get_all_mods()

    def _read_mods(
        self, lcc_mods: dict[str, dict], observer: ListObserver
    ) -> list[SelectedMod]:
        """Read the stored definition of each LCC mod, reporting the mods read."""
        total = len(lcc_mods)
        mods: list[SelectedMod] = []
        observer.list_progress(ListStep.DEFINITIONS, 0, total)
        for tp2_name, lcc_data in lcc_mods.items():
            mods.append(self._read_mod(tp2_name, lcc_data))
            observer.list_progress(ListStep.DEFINITIONS, len(mods), total)
        return mods

    def _process_selected(
        self,
        selected_mods: list[SelectedMod],
        observer: SyncObserver,
        cancel_event: threading.Event | None,
    ) -> list[ModSyncResult]:
        """Process the selected mods one after the other, until the last one or a stop.

        A stop interrupts the mod in progress before anything of it is
        recorded: that mod and the remaining ones are reported cancelled.
        """
        results: list[ModSyncResult] = []
        try:
            for mod in selected_mods:
                progress = ModProgress(observer, mod.tp2_name, cancel_event)
                progress.checkpoint()
                observer.mod_started(mod.tp2_name)
                result = self._process_mod_or_error(mod, progress)
                observer.mod_finished(result)
                results.append(result)
        except SyncCancelled:
            self.stats.stopped = True
            remaining_mods = selected_mods[len(results) :]
            logger.warning(f"Synchronization stopped: {len(remaining_mods)} mods cancelled")
            for mod in remaining_mods:
                result = mod.cancelled()
                observer.mod_finished(result)
                results.append(result)
        return results

    def _process_mod_or_error(self, mod: SelectedMod, progress: ModProgress) -> ModSyncResult:
        """Process a mod, an unforeseen failure ending it in error; a stop goes through."""
        try:
            result = self._process_mod(mod, progress)
        except SyncCancelled:
            raise
        except Exception as e:
            logger.error(f"Error processing {mod.tp2_name}: {e}", exc_info=True)
            return ModSyncResult(
                tp2_name=mod.tp2_name,
                status=SyncStatus.ERROR,
                reason=SyncReason.UNEXPECTED_ERROR,
                detail=str(e),
            )

        logger.debug(str(result))
        return result

    def _select_mods(
        self, lcc_mods: dict[str, dict], observer: ListObserver
    ) -> list[SelectedMod]:
        """Return the LCC mods kept by the filter, with their stored definition."""
        return [
            mod
            for mod in self._read_mods(lcc_mods, observer)
            if self.config.mod_filter.selects(mod.tp2_name, mod.games)
        ]

    def _read_mod(self, tp2_name: str, lcc_data: dict) -> SelectedMod:
        """Read the stored definition of an LCC mod, if it has one."""
        definition_path = self._definition_path(tp2_name)
        if not definition_path.exists():
            return SelectedMod(tp2_name, lcc_data, definition_path)

        try:
            existing = json.loads(definition_path.read_text(encoding="utf-8"))
        except Exception as e:
            return SelectedMod(tp2_name, lcc_data, definition_path, read_error=str(e))

        if not isinstance(existing, dict):
            return SelectedMod(
                tp2_name,
                lcc_data,
                definition_path,
                read_error="definition is not a JSON object",
            )
        return SelectedMod(tp2_name, lcc_data, definition_path, existing)

    def _finalize_rules(
        self, results: list[ModSyncResult], observer: SyncObserver
    ) -> list[ModSyncResult]:
        """Write the TP2 and INI rules of successful mods and report discarded references.

        The first pass writes no rule: they are all written here, in one
        fixed order, so a definition is not rewritten twice by each run.
        Failed and unselected mods keep their stored components and rules. A
        second-pass save failure is reported without counting the mod twice.

        Returns:
            The results this pass changed, already replaced in ``results``
        """
        to_finalize = [
            index
            for index, result in enumerate(results)
            if result.tp2_name in self._pending_rules
            and result.status not in (SyncStatus.ERROR, SyncStatus.SKIPPED)
        ]
        # No mod has rules to write: the pass is not announced
        if to_finalize:
            observer.rules_progress(0, len(to_finalize))

        omissions: list[RuleOmission] = []
        revised_results: list[ModSyncResult] = []
        for done, index in enumerate(to_finalize, start=1):
            result = results[index]
            pending = self._pending_rules.pop(result.tp2_name)
            try:
                if pending.ini_order is not None:
                    pending.ini_order = self.rule_exclusions.filter_order_rules(
                        result.tp2_name, pending.ini_order, self.catalogue
                    )
                sources = pending.sources()
                path = self._definition_path(result.tp2_name)
                existing = json.loads(path.read_text(encoding="utf-8"))
                merger = DefinitionMerger(result.tp2_name.lower())
                for source_name, source in sources.items():
                    merger.add_source(source_name, source)
                merged = merger.merge(existing)
                if merger.has_changes(existing, merged):
                    self._save_definition(path, merged)
                    if result.status == SyncStatus.UNCHANGED:
                        results[index] = replace(result, status=SyncStatus.UPDATED)
                omissions.extend(pending.omissions(sources))
            except Exception as e:
                logger.error(
                    f"Error generating TP2 rules for {result.tp2_name}: {e}", exc_info=True
                )
                results[index] = result.concluded(
                    SyncStatus.ERROR, SyncReason.RULES_FAILED, str(e)
                )

            if results[index] is not result:
                revised_results.append(results[index])
            observer.rules_progress(done, len(to_finalize))

        report = self.config.rule_report_file
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(
            json.dumps(
                [asdict(omission) for omission in omissions], indent=2, ensure_ascii=False
            )
            + "\n",
            encoding="utf-8",
        )
        logger.warning(
            f"TP2 rule filtering: {len(omissions)} references kept dormant or discarded; "
            f"report: {report}"
        )
        return revised_results

    def pin(self, tp2_name: str, ref: str) -> GitHubRecipe | DirectPin:
        """Download a mod from a GitHub commit rather than from its latest release,
        or from an archive link whatever its sources publish.

        Args:
            tp2_name: Mod to pin, which must have a definition
            ref: Branch, SHA or branch@SHA, optionally prefixed with a GitHub repository URL#.
                Without a URL, keep the repository override of an existing pin.
                A link without "#" is an archive link, on GitHub or elsewhere.

        Returns:
            The recorded recipe; the mod is checked again at the next run

        Raises:
            GitHubPinError: No GitHub repository, unknown reference, or
                repository page given without reference
            GitHubUnavailableError: GitHub did not answer
        """
        definition = self._read_definition_to_pin(tp2_name)
        if self._is_link(ref) and REPOSITORY_SEPARATOR not in ref:
            return self._pin_archive_link(tp2_name, ref)

        previous = self.github_recipes.get(tp2_name)
        repository_url = previous.repository if previous else None
        if REPOSITORY_SEPARATOR in ref:
            repository_url, ref = ref.split(REPOSITORY_SEPARATOR, 1)
            if not ref or not self.github_processor.GITHUB_REPO_PATTERN.fullmatch(
                repository_url
            ):
                raise GitHubPinError("Expected a GitHub repository URL#branch or URL#commit")

        repository = (
            self.github_processor.extract_repo_info(repository_url)
            if repository_url
            else self.github_source.find_repository(definition)
        )
        if repository is None:
            raise GitHubPinError(f"{tp2_name} has no GitHub repository")

        recipe = self.github_source.resolve_pin(repository, ref)
        if repository_url:
            recipe = replace(
                recipe, repository=f"https://github.com/{repository[0]}/{repository[1]}"
            )
        self.github_recipes.set(tp2_name, recipe)
        self.source_checks.forget(tp2_name)
        logger.info(
            f"Pinned {tp2_name} to {recipe.version} ({recipe.mode.value}, {recipe.date:%Y-%m-%d})"
        )
        return recipe

    def unpin(self, tp2_name: str) -> bool:
        """Download a mod from its sources again; tell whether it was pinned."""
        if not self.github_recipes.remove(tp2_name):
            return False
        self.source_checks.forget(tp2_name)
        logger.info(f"Unpinned {tp2_name}: its sources are used again")
        return True

    def _pin_archive_link(self, tp2_name: str, url: str) -> DirectPin:
        """Record the archive link a mod is downloaded from; it is downloaded at the next run."""
        if self.github_processor.GITHUB_REPO_PATTERN.fullmatch(url):
            raise GitHubPinError(
                "Expected an archive link, or a GitHub repository URL#branch or URL#commit"
            )

        direct_pin = DirectPin(url)
        self.github_recipes.set(tp2_name, direct_pin)
        self.source_checks.forget(tp2_name)
        logger.info(f"Pinned {tp2_name} to the archive link {url}")
        return direct_pin

    @staticmethod
    def _is_link(ref: str) -> bool:
        parsed = urlparse(ref)
        return parsed.scheme in LINK_SCHEMES and bool(parsed.netloc)

    def _read_definition_to_pin(self, tp2_name: str) -> dict:
        self._index_definitions()
        definition_path = self._definition_paths.get(tp2_name.lower())
        if definition_path is None:
            raise GitHubPinError(f"No definition for {tp2_name}")
        try:
            return json.loads(definition_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise GitHubPinError(f"Unreadable definition {definition_path.name}: {e}") from e

    def _process_mod(self, mod: SelectedMod, progress: ModProgress) -> ModSyncResult:
        """Process a single mod.

        Args:
            mod: Mod selected, with its stored definition
            progress: Receives the steps of the mod; tells when the run is asked to stop

        Returns:
            Sync result for this mod

        Raises:
            SyncCancelled: The run was asked to stop before the mod was saved
                or its source check recorded; archives already downloaded are kept
        """
        tp2_name, lcc_data, existing = mod.tp2_name, mod.lcc_data, mod.existing
        is_new = mod.is_new

        # Every result starts from the stored version, until a source announces another
        outline = ModSyncResult(
            tp2_name=tp2_name,
            status=SyncStatus.UNCHANGED,
            previous_version=mod.stored_version,
            version=mod.stored_version,
        )

        # An unreadable definition is never replaced: it may hold manual work.
        if mod.read_error:
            logger.error(f"Error reading existing definition {tp2_name}: {mod.read_error}")
            return outline.concluded(
                SyncStatus.ERROR, SyncReason.UNREADABLE_DEFINITION, mod.read_error
            )

        # Check if we should process this mod
        if is_new and not self.config.create_new:
            return outline.concluded(SyncStatus.SKIPPED, SyncReason.CREATE_DISABLED)

        # Gather data from all sources, the release first: it decides the files
        merger = DefinitionMerger(tp2_name.lower())
        merger.add_source("lcc", lcc_data)

        stored_files = (existing or {}).get("files")
        files = files_before_update = stored_files if isinstance(stored_files, list) else []

        progress.step_started(SyncStep.SOURCE_CHECK)
        source_update = self._check_source(tp2_name, existing, lcc_data)
        if source_update.data:
            merger.add_source(source_update.source_name, source_update.data)
            files = source_update.data.get("files") or files
        outline = self._with_source(outline, existing, lcc_data, source_update)

        # A new mod requiring files can only get them from its source
        if is_new and self.config.skip_new_without_files and not files:
            return self._leave_uncreated(outline, source_update.check)

        # Unchecked mod downloaded from a commit (check deferred, GitHub unavailable):
        # its stored files still come from that commit, whose reference the version keeps
        if kept_reference := self._unchecked_reference(tp2_name, existing, source_update):
            merger.add_source("pin", {"version": kept_reference})

        # Archive of the machine: downloaded when newly served, described when it is not
        processed = ProcessedArchives(files)
        if files:
            processed = self._process_archives(
                tp2_name, files, files_before_update, source_update.refresh_archive, progress
            )
            merger.add_source("archive", {"files": processed.files})
        files, machine_archive = processed.files, processed.machine_archive

        # A new archive is only described once downloaded: nothing is saved otherwise
        if processed.unavailable_archive or (
            source_update.required_archive
            and not all(isinstance(entry, dict) and "size" in entry for entry in files)
        ):
            return self._leave_unchanged(outline, is_new, source_update, processed)

        # A non-WeiDU mod has nothing to parse: its archive is only checked against its copy rules
        if lcc_data.get("weidu") is False:
            if machine_archive:
                outline = self._with_copy_rule_findings(outline, existing, machine_archive)

        # Without its files, the archive would leave the definition without components
        elif machine_archive and not self._extract(tp2_name, machine_archive, progress):
            return self._leave_unextracted(outline, is_new, source_update, machine_archive)

        # Extracted files are read only when they come from the current archive
        elif self._extraction_readable(tp2_name, machine_archive, files):
            self._add_parsed_sources(merger, tp2_name, existing, progress)

        # Merge; a new definition has no stored components to compare with
        progress.step_started(SyncStep.MERGE)
        merged = merger.merge(existing)
        component_changes = merger.component_changes if existing else ComponentChanges()

        # Nothing of the mod is recorded before this point: a stop still interrupts it,
        # whether it is found unchanged or about to be saved (the save step checks again)
        progress.checkpoint()

        # Check if anything changed
        if existing and not merger.has_changes(existing, merged):
            commit_findings = self._commit_source_update(tp2_name, source_update)
            return self._concluded_with_definition(
                outline, SyncStatus.UNCHANGED, merged, component_changes, commit_findings
            )

        # Save definition
        progress.step_started(SyncStep.SAVE)
        try:
            self._save_definition(mod.definition_path, merged)
        except Exception as e:
            logger.error(f"Error saving definition {tp2_name}: {e}")
            return outline.concluded(SyncStatus.ERROR, SyncReason.SAVE_FAILED, str(e))
        self.catalogue.update(tp2_name, merged)

        # The saved definition no longer refers to the archives it replaced
        if machine_archive:
            self.archive_source.retire_unlisted(files_before_update, merged["files"])
        commit_findings = self._commit_source_update(tp2_name, source_update)

        status = SyncStatus.CREATED if is_new else SyncStatus.UPDATED
        return self._concluded_with_definition(
            outline, status, merged, component_changes, commit_findings
        )

    def _with_source(
        self,
        outline: ModSyncResult,
        existing: dict | None,
        lcc_data: dict,
        source_update: SourceUpdate,
    ) -> ModSyncResult:
        """Complete the result of a mod with its source, as checked during the run or not.

        A source the check did not reach is the one the definition shows; a
        source that answered tells where the mod is now downloaded from.
        """
        check = source_update.check
        answered = check is not None and check.outcome is ConsultationOutcome.SUCCEEDED
        announced_version = (source_update.data or {}).get("version")
        return replace(
            outline,
            source=(
                source_update.source
                if answered
                else self._stored_source(outline.tp2_name, existing, lcc_data)
            ),
            source_check=check,
            version=str(announced_version) if announced_version else outline.version,
            review_findings=list(source_update.review_findings),
        )

    def _stored_source(
        self, tp2_name: str, existing: dict | None, lcc_data: dict
    ) -> SourceKind | None:
        """Return the publication a definition shows it is downloaded from, without consulting it."""
        if (existing or {}).get("provided_by"):
            return None

        if self.github_recipes.direct_pin(tp2_name):
            return SourceKind.DIRECT_PIN

        if self.github_recipes.get(tp2_name):
            return SourceKind.PIN

        if self._direct_files(tp2_name, lcc_data):
            return SourceKind.DIRECT

        if self.github_source.find_repository(existing, lcc_data):
            served_from_branch = stored_reference((existing or {}).get("version"))
            return SourceKind.BRANCH if served_from_branch else SourceKind.RELEASE

        if WeaselSource.find_page(existing):
            return SourceKind.WEASEL
        return None

    @staticmethod
    def _concluded_with_definition(
        outline: ModSyncResult,
        status: SyncStatus,
        definition: dict,
        component_changes: ComponentChanges,
        commit_findings: list[ReviewFinding],
    ) -> ModSyncResult:
        """Return the result of a mod whose definition is saved or found unchanged."""
        version = definition.get("version")
        return replace(
            outline,
            status=status,
            version=str(version) if version else None,
            component_changes=component_changes,
            review_findings=[*outline.review_findings, *commit_findings],
        )

    @staticmethod
    def _leave_uncreated(outline: ModSyncResult, check: SourceCheck | None) -> ModSyncResult:
        """Report a new mod no source provides files for: its definition is not created.

        Nothing is recorded, the source check included: the mod is checked
        again at the next run, whatever the check interval.
        """
        if check and check.outcome is ConsultationOutcome.FAILED:
            result = outline.concluded(
                SyncStatus.ERROR, SyncReason.SOURCE_CHECK_FAILED, check.explanation
            )
        elif check and check.outcome is ConsultationOutcome.DEFERRED:
            result = outline.concluded(
                SyncStatus.DEFERRED, SyncReason.SOURCE_CHECK_DEFERRED, check.explanation
            )
        else:
            result = outline.concluded(SyncStatus.SKIPPED, SyncReason.NO_FILES)

        logger.info(f"{outline.tp2_name}: {result.message}, definition not created")
        return result

    @staticmethod
    def _leave_unchanged(
        outline: ModSyncResult,
        is_new: bool,
        source_update: SourceUpdate,
        processed: ProcessedArchives,
    ) -> ModSyncResult:
        """Report a mod whose archive could not be obtained: its definition is not written.

        A new mod is not created, an existing definition stays as it is. The
        source check is not recorded either: the mod is checked again at the next run.
        """
        detail = str(processed.download_error) if processed.download_error else None
        if source_update.required_archive:
            result = outline.concluded(
                SyncStatus.ERROR,
                source_update.required_archive,
                detail,
                version=outline.version or "",
            )
        else:
            result = outline.concluded(
                SyncStatus.ERROR,
                SyncReason.ARCHIVE_NOT_OBTAINED,
                detail,
                archive=str(processed.unavailable_archive),
            )
        return ModSyncOrchestrator._not_written(result, is_new, source_update)

    @staticmethod
    def _leave_unextracted(
        outline: ModSyncResult,
        is_new: bool,
        source_update: SourceUpdate,
        machine_archive: ArchiveFile,
    ) -> ModSyncResult:
        """Report a mod whose archive could not be extracted: its definition is not written.

        Its components and languages could not be read: a new mod is not
        created, an existing definition stays as it is, and the mod is checked
        again at the next run.
        """
        result = outline.concluded(
            SyncStatus.ERROR, SyncReason.ARCHIVE_NOT_EXTRACTED, archive=machine_archive.filename
        )
        return ModSyncOrchestrator._not_written(result, is_new, source_update)

    @staticmethod
    def _not_written(
        result: ModSyncResult, is_new: bool, source_update: SourceUpdate
    ) -> ModSyncResult:
        """Log a definition left unwritten, and report the source update it does not apply."""
        outcome = "definition not created" if is_new else "definition left unchanged"
        logger.warning(f"{result.tp2_name}: {result.message}, {outcome}")
        if check := source_update.check:
            result.review_findings.append(
                ReviewFinding(
                    ReviewKind.UPDATE_NOT_APPLIED,
                    {
                        "provider": check.identity.provider.value,
                        "explanation": check.explanation,
                    },
                )
            )
        return result

    def _add_parsed_sources(
        self,
        merger: DefinitionMerger,
        tp2_name: str,
        existing: dict | None,
        progress: ModProgress,
    ) -> None:
        """Add the data parsed from the extracted TP2 and INI files of a mod."""
        progress.step_started(SyncStep.PARSE)

        stored_games = (existing or {}).get("games")
        supported_games = set(stored_games) if stored_games else None

        stored_languages = (existing or {}).get("languages")
        tp2_data = self.tp2_source.extract(
            tp2_name,
            supported_games,
            labels_language(stored_languages if isinstance(stored_languages, dict) else None),
        )
        if tp2_data:
            deferred = tp2_data.pop("deferred_rules", None)
            if isinstance(deferred, DeferredTp2Rules):
                self._pending_rules.setdefault(tp2_name, PendingRules()).tp2 = deferred
            merger.add_source("tp2", tp2_data)

        if ini_data := self.ini_source.extract(tp2_name):
            # Written by the second pass with the TP2 rules, in one fixed order
            ini_order = ini_data.pop("order_rules", None)
            if ini_order is not None:
                self._pending_rules.setdefault(tp2_name, PendingRules()).ini_order = ini_order
            merger.add_source("ini", ini_data)

    def _check_source(
        self, tp2_name: str, existing: dict | None, lcc_data: dict
    ) -> SourceUpdate:
        """Check the source of a mod: its GitHub repository, or else its Weasel Mods page.

        A mod provided by another one has no publication of its own: a source
        found for it (an LCC entry shared with a fork, for instance) would
        replace the files of its provider. An archive link pinned by hand, or
        else the one LCC gives, is downloaded as is, without check: the
        repository hosting it may publish other mods. Every other mod having a
        source is counted, checked or not.
        """
        if provider := (existing or {}).get("provided_by"):
            logger.debug(f"Source check of {tp2_name} skipped: provided by {provider}")
            return SourceUpdate()

        if direct_pin := self.github_recipes.direct_pin(tp2_name):
            logger.debug(f"Source check of {tp2_name} skipped: pinned to an archive link")
            return self._pinned_link_update(tp2_name, direct_pin, existing, lcc_data)

        if direct_files := self._direct_files(tp2_name, lcc_data):
            logger.debug(f"Source check of {tp2_name} skipped: archive linked directly")
            return SourceUpdate(
                source=SourceKind.DIRECT, source_name="direct", data={"files": direct_files}
            )

        update = self._check_github(tp2_name, existing, lcc_data) or self._check_weasel(
            tp2_name, existing, lcc_data
        )
        return update or SourceUpdate()

    @staticmethod
    def _pinned_link_update(
        tp2_name: str, direct_pin: DirectPin, existing: dict | None, lcc_data: dict
    ) -> SourceUpdate:
        """Keep the files of a mod pinned to an archive link, whatever its sources publish.

        The stored entry of the pinned link is kept as is; a newly pinned link
        gets an entry its archive processing downloads and describes. The
        archive links LCC gives besides the pinned one are reported for a
        manual check.
        """
        stored_files = (existing or {}).get("files")
        pinned_files = [
            entry
            for entry in (stored_files if isinstance(stored_files, list) else [])
            if isinstance(entry, dict) and entry.get("download") == direct_pin.url
        ]

        findings: list[ReviewFinding] = []
        other_links = [
            link for link in lcc_data.get(LCC_ARCHIVE_LINKS_KEY) or [] if link != direct_pin.url
        ]
        if other_links:
            links = ", ".join(other_links)
            findings.append(ReviewFinding(ReviewKind.OTHER_LCC_ARCHIVE, {"links": links}))
            logger.warning(
                f"{tp2_name} is pinned to {direct_pin.url} while LCC links {links}: "
                "check them by hand"
            )

        return SourceUpdate(
            source=SourceKind.DIRECT_PIN,
            source_name="direct",
            data={"files": pinned_files or [archive_file_entry(direct_pin.url)]},
            review_findings=tuple(findings),
        )

    def _direct_files(self, tp2_name: str, lcc_data: dict) -> list[dict] | None:
        """Return the archive LCC links directly for a mod, unless a pin chooses its commit."""
        if self.github_recipes.get(tp2_name):
            return None
        return lcc_data.get("files") or None

    def _check_github(
        self, tp2_name: str, existing: dict | None, lcc_data: dict
    ) -> SourceUpdate | None:
        """Check the latest release, or the pinned commit, of a mod; None without repository."""
        recipe = self.github_recipes.get(tp2_name)
        repository = (
            self.github_processor.extract_repo_info(recipe.repository)
            if recipe and recipe.repository
            else self.github_source.find_repository(existing, lcc_data)
        )
        if repository is None:
            return None

        identity = GitHubSource.identity(repository, recipe)
        return self._consult_github(tp2_name, identity, repository, recipe, existing)

    def _consult_github(
        self,
        tp2_name: str,
        identity: SourceIdentity,
        repository: tuple[str, str],
        recipe: GitHubRecipe | None,
        existing: dict | None,
    ) -> SourceUpdate:
        """Consult GitHub, unless the mod was checked recently or the rate limit is reached.

        Once the rate limit is reached, no other mod is checked. A failed
        check is not recorded: the mod stays due at the next run.
        """
        if self.stats.github_rate_limited:
            return self._unanswered(
                identity, ConsultationOutcome.DEFERRED, "GitHub rate limit reached"
            )

        if not self.source_checks.is_due(tp2_name, identity):
            logger.debug(f"GitHub check of {tp2_name} deferred: checked recently")
            return self._unanswered(identity, ConsultationOutcome.DEFERRED, "checked recently")

        try:
            if recipe:
                return self._pinned_check(tp2_name, identity, repository, recipe, existing)
            return self._release_check(tp2_name, identity, repository, existing)
        except GitHubUnavailableError as e:
            if e.rate_limited:
                self.stats.github_rate_limited = True
                logger.warning(f"{e}: GitHub is no longer checked during this run")
                return self._unanswered(identity, ConsultationOutcome.DEFERRED, str(e))
            logger.warning(f"GitHub check of {tp2_name} failed: {e}")
            return self._unanswered(identity, ConsultationOutcome.FAILED, str(e))
        except GitHubPinError as e:
            logger.warning(f"Pinned GitHub mod {tp2_name}: {e}")
            return self._unanswered(identity, ConsultationOutcome.FAILED, str(e))

    @staticmethod
    def _unanswered(
        identity: SourceIdentity, outcome: ConsultationOutcome, explanation: str
    ) -> SourceUpdate:
        return SourceUpdate(check=GitHubSource.unanswered(identity, outcome, explanation))

    def _release_check(
        self,
        tp2_name: str,
        identity: SourceIdentity,
        repository: tuple[str, str],
        existing: dict | None,
    ) -> SourceUpdate:
        update = self.github_source.fetch(repository, existing)
        if update is None:
            return self._branch_check(tp2_name, identity, repository, existing)

        findings = []
        current_version = str((existing or {}).get("version") or "")
        if self.github_processor.compare_versions(current_version, update.tag_name):
            findings.append(
                ReviewFinding(
                    ReviewKind.OUTDATED, {"current": current_version, "latest": update.tag_name}
                )
            )
            logger.info(f"Outdated: {tp2_name} {current_version} → {update.tag_name}")

        # Fixes may wait on the default branch: whether to follow it is decided by hand
        if ahead := update.branch_ahead:
            findings.append(
                ReviewFinding(
                    ReviewKind.BRANCH_AHEAD_OF_RELEASE,
                    {
                        "release": update.tag_name,
                        "commits": str(ahead.commits),
                        REVIEW_LINK_ARGUMENT: ahead.compare_url,
                    },
                )
            )
            logger.info(
                f"{tp2_name}: default branch {ahead.commits} commits ahead of "
                f"{update.tag_name}, {ahead.compare_url}"
            )

        return SourceUpdate(
            check=update.describe(identity, existing),
            source=SourceKind.RELEASE,
            data={"version": update.version, "files": update.files},
            review_findings=tuple(findings),
        )

    def _branch_check(
        self,
        tp2_name: str,
        identity: SourceIdentity,
        repository: tuple[str, str],
        existing: dict | None,
    ) -> SourceUpdate:
        """Check the default branch of a repository without release.

        The mod is versioned like a pinned one, but its commit is not recorded:
        the stored version is the only trace of it.
        """
        update = self.github_source.fetch_default_branch(repository, existing)
        if update is None:
            return self._unanswered(identity, ConsultationOutcome.SUCCEEDED, "no release")

        logger.info(
            f"No GitHub release for {tp2_name}: using its default branch {update.version}"
        )

        # Only a new commit of the branch is worth a review
        findings = []
        previous_reference = stored_reference((existing or {}).get("version"))
        if previous_reference and previous_reference != update.version:
            findings.append(
                ReviewFinding(
                    ReviewKind.BRANCH_MOVED,
                    {"previous": previous_reference, "current": update.version},
                )
            )

        return SourceUpdate(
            check=update.describe(identity, existing),
            source=SourceKind.BRANCH,
            source_name="pin",
            data={"version": update.version, "files": update.files},
            required_archive=SyncReason.BRANCH_ARCHIVE_NOT_DOWNLOADED,
            review_findings=tuple(findings),
        )

    def _pinned_check(
        self,
        tp2_name: str,
        identity: SourceIdentity,
        repository: tuple[str, str],
        recipe: GitHubRecipe,
        existing: dict | None,
    ) -> SourceUpdate:
        update = self.github_source.fetch_pinned(repository, recipe, existing)

        findings = []
        if release := update.newer_release:
            published = f"{release.published_date:%Y-%m-%d}"
            findings.append(
                ReviewFinding(
                    ReviewKind.RELEASE_AFTER_PIN,
                    {
                        "release": release.tag_name,
                        "published": published,
                        "pinned": update.recipe.version,
                    },
                )
            )
            logger.warning(
                f"Pinned GitHub mod {tp2_name}: release {release.tag_name} published on {published}, "
                f"after {update.recipe.version} ({update.recipe.date:%Y-%m-%d}); consider unpinning it"
            )

        return SourceUpdate(
            check=update.describe(identity, existing),
            source=SourceKind.PIN,
            source_name="pin",
            data={"version": update.recipe.version, "files": update.files},
            pinned=update,
            required_archive=SyncReason.PIN_ARCHIVE_NOT_DOWNLOADED,
            review_findings=tuple(findings),
        )

    def _check_weasel(
        self, tp2_name: str, existing: dict | None, lcc_data: dict
    ) -> SourceUpdate | None:
        """Check the package page of a mod on Weasel Mods; None when it has none.

        The version the page announces is the one of the definition: a TP2
        read from an earlier extraction never replaces it. While the page is
        not consulted, the version last applied from it is kept.
        """
        page_url = WeaselSource.find_page(existing, lcc_data)
        if page_url is None:
            return None

        identity = WeaselSource.identity(page_url)
        applied_version = self.source_checks.applied_publication(tp2_name, identity)
        kept_version = {"version": applied_version} if applied_version else None

        if not self.source_checks.is_due(tp2_name, identity):
            logger.debug(f"Weasel Mods check of {tp2_name} deferred: checked recently")
            check = WeaselSource.unanswered(
                identity, ConsultationOutcome.DEFERRED, "checked recently"
            )
            return SourceUpdate(check=check, source_name="weasel", data=kept_version)

        try:
            publication = self.weasel_source.fetch(page_url)
        except WeaselUnavailableError as e:
            logger.warning(f"Weasel Mods check of {tp2_name} failed: {e}")
            check = WeaselSource.unanswered(identity, ConsultationOutcome.FAILED, str(e))
            return SourceUpdate(check=check, source_name="weasel", data=kept_version)

        check = publication.describe(
            identity, existing, applied_version or (existing or {}).get("version")
        )
        if check.is_update:
            logger.info(f"Weasel Mods update of {tp2_name}: {check.explanation}")

        # A new version never goes with the hash of the archive it replaces
        data: dict[str, Any] = {"version": publication.version}
        renews_archive = check.finding is not UpdateFinding.UNCHANGED
        if renews_archive:
            data["files"] = publication.file_entries(existing)
        return SourceUpdate(
            check=check,
            source=SourceKind.WEASEL,
            source_name="weasel",
            data=data,
            required_archive=(
                SyncReason.WEASEL_ARCHIVE_NOT_DOWNLOADED if renews_archive else None
            ),
            refresh_archive=renews_archive,
            publication=publication.version,
        )

    def _unchecked_reference(
        self, tp2_name: str, existing: dict | None, source_update: SourceUpdate
    ) -> str | None:
        """Return the reference of the commit an unchecked mod is still downloaded from.

        A pinned mod keeps its recorded commit. A mod served from its default
        branch keeps the reference its stored version shows, unless GitHub
        answered that it is no longer served from it.
        """
        if source_update.source_name in ("pin", "direct") or (existing or {}).get(
            "provided_by"
        ):
            return None

        if recipe := self.github_recipes.get(tp2_name):
            return recipe.version

        check = source_update.check
        if check and check.outcome is ConsultationOutcome.SUCCEEDED:
            return None
        return stored_reference((existing or {}).get("version"))

    def _commit_source_update(
        self, tp2_name: str, source_update: SourceUpdate
    ) -> list[ReviewFinding]:
        """Record a source check once the definition it produced is saved or unchanged.

        Returns:
            The findings of the recorded update calling for a review
        """
        check = source_update.check
        if check and check.outcome is ConsultationOutcome.SUCCEEDED:
            self.source_checks.record(
                tp2_name, check.identity, publication=source_update.publication
            )

        pinned = source_update.pinned
        if not (pinned and pinned.advanced):
            return []

        previous_version = pinned.previous.version
        self.github_recipes.set(tp2_name, pinned.recipe)
        logger.warning(
            f"Pinned GitHub mod {tp2_name} moved to {pinned.recipe.version} "
            f"({pinned.recipe.date:%Y-%m-%d}), previously {previous_version}: review the update"
        )
        return [
            ReviewFinding(
                ReviewKind.PIN_MOVED,
                {"previous": previous_version, "current": pinned.recipe.version},
            )
        ]

    def _process_archives(
        self,
        tp2_name: str,
        files: list,
        previous_files: list,
        refresh: bool,
        progress: ModProgress,
    ) -> ProcessedArchives:
        """Return the files and the archive of the machine platform.

        The archive of an entry newly served (new entry, new link) or to
        refresh is downloaded, which validates its link; the archive of an
        entry without size or hash is described, from its local copy if any.
        Entries of other platforms are returned unchanged, as are entries whose
        archive is missing although described, or cannot be obtained.
        """
        processed_files = []
        machine_archive = None
        unavailable_archive = None
        download_error = None
        for file_entry in files:
            if not isinstance(file_entry, dict) or not self.archive_source.applies_to_platform(
                file_entry
            ):
                processed_files.append(file_entry)
                continue

            filename = file_entry.get("filename")
            renewed = refresh or self._newly_served(file_entry, previous_files)
            try:
                archive = self.archive_source.process(
                    file_entry, refresh=renewed, progress=progress
                )
            except ArchiveDownloadError as e:
                logger.warning(f"Failed to download archive for {tp2_name}: {filename} ({e})")
                download_error = download_error or e
                archive = None

            if archive is None:
                # Without a refresh, a described entry may only lack its local copy
                if renewed or not ArchiveFile.is_described(file_entry):
                    logger.warning(f"Archive of {tp2_name} not obtained: {filename}")
                    unavailable_archive = (
                        unavailable_archive or filename or file_entry.get("download")
                    )
                processed_files.append(file_entry)
                continue

            updated_entry = archive.apply_to(file_entry)
            if updated_entry != file_entry:
                logger.info(f"File info updated for {tp2_name}: {archive.filename}")
            processed_files.append(updated_entry)
            machine_archive = machine_archive or archive

        return ProcessedArchives(
            processed_files, machine_archive, unavailable_archive, download_error
        )

    @staticmethod
    def _newly_served(file_entry: dict, previous_files: list) -> bool:
        """Tell whether an archive was not previously served under this name from this link.

        Name and size do not identify a content: the archive of a new entry,
        or behind a new link, is downloaded so its link is validated and its
        hash computed from what is now served.
        """
        return not any(
            isinstance(previous, dict)
            and previous.get("filename") == file_entry.get("filename")
            and previous.get("download") == file_entry.get("download")
            for previous in previous_files
        )

    def _extraction_readable(
        self, tp2_name: str, machine_archive: ArchiveFile | None, files: list
    ) -> bool:
        """Tell whether the extracted files of a mod may be read.

        The extraction of the current archive is, even once the archive has left
        the machine: the hash the definition stores identifies it. An extraction
        of another archive is never read; a mod without archive nor extraction
        keeps the files placed by hand, if any.
        """
        if machine_archive is not None:
            return True

        mods_dir = self.config.mods_dir
        if self.selective_extractor.read_stamp(mods_dir, tp2_name) is None:
            return True

        if any(
            isinstance(entry, dict)
            and self.archive_source.applies_to_platform(entry)
            and self.selective_extractor.is_extracted(
                mods_dir, tp2_name, str(entry.get("sha256"))
            )
            for entry in files
        ):
            return True

        logger.warning(
            f"No current archive for {tp2_name}: its previous extraction is not read"
        )
        return False

    def _with_copy_rule_findings(
        self, outline: ModSyncResult, existing: dict | None, machine_archive: ArchiveFile
    ) -> ModSyncResult:
        """Add to a result the copy rules of a non-WeiDU mod naming no file of its archive.

        The archive is listed, not extracted. Its definition is written all the
        same: the rules, written by hand, are corrected after the run.
        """
        copy_rules = declared_copy_rules((existing or {}).get("components") or {})
        if not copy_rules:
            return outline

        archive_names = list_archive_files(self.archive_source.archive_path(machine_archive))
        if archive_names is None:
            logger.warning(
                f"{outline.tp2_name}: archive not listed, its copy rules are not checked"
            )
            return outline

        content = strip_wrappers(PurePosixPath(name) for name in archive_names)
        findings = [
            ReviewFinding(
                ReviewKind.COPY_RULE_UNMATCHED, {"component": key, "rule": rule.describe()}
            )
            for key, rules in copy_rules.items()
            for rule in rules
            if not rule.plan(content)
        ]
        for finding in findings:
            logger.warning(f"{outline.tp2_name}: {finding}")
        return replace(outline, review_findings=[*outline.review_findings, *findings])

    def _extract(
        self, tp2_name: str, machine_archive: ArchiveFile, progress: ModProgress
    ) -> bool:
        """Extract the machine archive again if needed; tell whether its extraction is current."""
        progress.step_started(SyncStep.EXTRACT)
        return self.selective_extractor.extract_for_parsing(
            self.archive_source.archive_path(machine_archive),
            self.config.mods_dir,
            tp2_name,
            machine_archive.sha256,
        )

    def _index_definitions(self) -> None:
        """Index existing definition files by lowercase stem.

        LCC identifiers are lowercase while definition files keep the mod's
        own casing; the index keeps lookups working on case-sensitive systems.
        """
        self._definition_paths = {
            path.stem.lower(): path for path in self.config.definitions_dir.glob("*.json")
        }

    def _definition_path(self, tp2_name: str) -> Path:
        """Return the existing definition file for a mod, or the path to create."""
        existing_path = self._definition_paths.get(tp2_name.lower())
        return existing_path or self.config.definitions_dir / f"{tp2_name}.json"

    def _save_definition(self, path: Path, data: dict) -> None:
        """Save definition to JSON file.

        Args:
            path: Target file path
            data: Definition data
        """
        with open(path, "w", encoding="utf-8") as f:
            json_str = CompactJSONEncoder(indent=2, ensure_ascii=False).encode(data)
            f.write(json_str)
            f.write("\n")

        logger.debug(f"Saved definition: {path.name}")
