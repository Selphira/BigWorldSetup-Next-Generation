"""Main orchestrator for mod synchronization."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import timedelta
import json
import logging
from pathlib import Path
from typing import Any, Callable

from core.CompactJSONEncoder import CompactJSONEncoder
from core.mod_definition.CatalogueComponents import CatalogueComponents
from core.mod_definition.DefinitionMerger import DefinitionMerger
from core.mod_definition.IniSource import IniSource
from core.mod_definition.OrderForbids import OrderForbids
from core.mod_definition.Tp2Rules import RuleOmission
from core.mod_definition.Tp2Source import DeferredTp2Rules, TP2Source, labels_language
from util.mod_sync.extractors.selective_extractor import SelectiveExtractor
from util.mod_sync.models.source_check import (
    ConsultationOutcome,
    SourceCheck,
    SourceIdentity,
    SourceProvider,
    UpdateFinding,
)
from util.mod_sync.models.sync_result import (
    ComponentChanges,
    ModSyncResult,
    SyncConfig,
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
    GitHubRecipe,
    GitHubRecipes,
    stored_reference,
)
from util.mod_sync.sources.github_source import GitHubPinError, GitHubPinnedUpdate, GitHubSource
from util.mod_sync.sources.lcc_source import LCCSource
from util.mod_sync.sources.source_check_log import SourceCheckLog
from util.mod_sync.sources.weasel_source import WeaselSource, WeaselUnavailableError

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SourceUpdate:
    """What the check of a mod's source brings to its definition.

    Only a check the provider answered is recorded, and a pinned commit only
    moves once the definition using it is saved.

    Attributes:
        check: Check of the source; None when the mod has no source to check
        source_name: Merger source of ``data`` ("github", "pin", "weasel")
        data: Version and files the source brings
        pinned: Commit a pinned mod is now downloaded from
        required_archive: Publication whose files may only be saved once its
            archive is downloaded and described (size and hash)
        refresh_archive: The local archive may be outdated even under the
            same name and link: download it again
        publication: Publication applied, recorded with the check
    """

    check: SourceCheck | None = None
    source_name: str = "github"
    data: dict[str, Any] | None = None
    pinned: GitHubPinnedUpdate | None = None
    required_archive: str | None = None
    refresh_archive: bool = False
    publication: str | None = None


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
        self._pending_rules: dict[str, DeferredTp2Rules] = {}
        # Rules are resolved only after all successful component updates.
        self.catalogue = CatalogueComponents()

        # Initialize sources
        self.lcc_source = LCCSource(force_refresh=config.force_lcc_refresh)
        self.tp2_source = (
            TP2Source(
                config.mods_dir,
                self.catalogue,
                OrderForbids.load(config.order_forbids_file),
                defer_rules=True,
            )
            if config.mods_dir
            else None
        )
        self.ini_source = IniSource(config.mods_dir) if config.mods_dir else None
        self.archive_source = ArchiveSource(config.archives_dir)
        self.github_processor = GitHubProcessor(config.github_token)
        self.github_source = GitHubSource(self.github_processor)
        self.weasel_source = WeaselSource()
        self.source_checks = SourceCheckLog(
            config.source_checks_file,
            {
                SourceProvider.GITHUB: timedelta(hours=config.github_check_interval_hours),
                SourceProvider.WEASEL: timedelta(hours=config.weasel_check_interval_hours),
            },
        )
        self.github_recipes = GitHubRecipes(config.github_recipes_file)
        self.selective_extractor = (
            SelectiveExtractor() if config.extract_archives and config.mods_dir else None
        )

        # Ensure definitions directory exists
        self.config.definitions_dir.mkdir(parents=True, exist_ok=True)

    def run(
        self, progress_callback: Callable[[int, int, str], None] | None = None
    ) -> SyncStats:
        """Run full synchronization.

        Args:
            progress_callback: Optional callback(current, total, mod_name)

        Returns:
            Synchronization statistics
        """
        logger.info("Starting mod synchronization...")
        self.stats = SyncStats()
        self._pending_rules.clear()
        self._index_definitions()
        self.catalogue.load(self.config.definitions_dir)

        # 1. Fetch LCC data
        if not self.lcc_source.fetch_all():
            raise RuntimeError("Failed to fetch LCC data")

        lcc_mods = self.lcc_source.get_all_mods()
        self.stats.total_lcc_mods = len(lcc_mods)
        logger.info(f"Processing {self.stats.total_lcc_mods} LCC mods")

        # 2. Update components first, keeping parsed requirements for the second pass.
        results: list[ModSyncResult] = []
        for i, (tp2_name, lcc_data) in enumerate(lcc_mods.items(), 1):
            if progress_callback:
                progress_callback(i, self.stats.total_lcc_mods, tp2_name)

            try:
                result = self._process_mod(tp2_name, lcc_data)
                logger.debug(str(result))
            except Exception as e:
                logger.error(f"Error processing {tp2_name}: {e}", exc_info=True)
                result = ModSyncResult(
                    tp2_name=tp2_name, status=SyncStatus.ERROR, message=str(e)
                )
            results.append(result)

        # 3. Resolve requirements against saved components, regardless of LCC iteration order.
        self._finalize_rules(results)
        for result in results:
            self.stats.add_result(result)

        logger.info("Synchronization complete")
        logger.info(self.stats.get_summary())

        return self.stats

    def _finalize_rules(self, results: list[ModSyncResult]) -> None:
        """Replace TP2 rules of successful mods and report discarded references.

        Failed and unselected mods keep their stored components and rules. A
        second-pass save failure is reported without counting the mod twice.
        """
        omissions: list[RuleOmission] = []
        for result in results:
            pending = self._pending_rules.pop(result.tp2_name, None)
            if pending is None or result.status in (SyncStatus.ERROR, SyncStatus.SKIPPED):
                continue
            try:
                rules = pending.build()
                path = self._definition_path(result.tp2_name)
                existing = json.loads(path.read_text(encoding="utf-8"))
                merger = DefinitionMerger(result.tp2_name.lower())
                merger.add_source("tp2", {"requirement_rules": rules})
                merged = merger.merge(existing)
                if merger.has_changes(existing, merged):
                    self._save_definition(path, merged)
                    if result.status == SyncStatus.UNCHANGED:
                        result.status = SyncStatus.UPDATED
                omissions.extend(rules.omissions)
            except Exception as e:
                logger.error(
                    f"Error generating TP2 rules for {result.tp2_name}: {e}", exc_info=True
                )
                result.status = SyncStatus.ERROR
                result.message = f"TP2 rules failed after component synchronization: {e}"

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

    def pin(self, tp2_name: str, ref: str) -> GitHubRecipe:
        """Download a mod from a GitHub commit rather than from its latest release.

        Args:
            tp2_name: Mod to pin, which must have a definition
            ref: Branch, SHA or branch@SHA, optionally prefixed with a GitHub repository URL#.
                Without a URL, keep the repository override of an existing pin.

        Returns:
            The recorded recipe; the mod is checked again at the next run

        Raises:
            GitHubPinError: No GitHub repository, or unknown reference
            GitHubUnavailableError: GitHub did not answer
        """
        definition = self._read_definition_to_pin(tp2_name)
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
        """Download a mod from its latest release again; tell whether it was pinned."""
        if not self.github_recipes.remove(tp2_name):
            return False
        self.source_checks.forget(tp2_name)
        logger.info(f"Unpinned {tp2_name}: its latest release is used again")
        return True

    def _read_definition_to_pin(self, tp2_name: str) -> dict:
        self._index_definitions()
        definition_path = self._definition_paths.get(tp2_name.lower())
        if definition_path is None:
            raise GitHubPinError(f"No definition for {tp2_name}")
        try:
            return json.loads(definition_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise GitHubPinError(f"Unreadable definition {definition_path.name}: {e}") from e

    def _process_mod(self, tp2_name: str, lcc_data: dict) -> ModSyncResult:
        """Process a single mod.

        Args:
            tp2_name: TP2 filename
            lcc_data: Data from LCC

        Returns:
            Sync result for this mod
        """
        definition_path = self._definition_path(tp2_name)

        # Load existing definition
        existing = None
        read_error = None
        is_new = not definition_path.exists()

        if not is_new:
            try:
                with open(definition_path, "r", encoding="utf-8") as f:
                    existing = json.load(f)
            except Exception as e:
                read_error = str(e)
            else:
                if not isinstance(existing, dict):
                    read_error = "definition is not a JSON object"
                    existing = None

        # Stored games include those derived by the merger (sod, eet) that LCC omits.
        mod_games = {*(lcc_data.get("games") or []), *((existing or {}).get("games") or [])}
        if skip_reason := self.config.mod_filter.skip_reason(tp2_name, mod_games):
            return ModSyncResult(
                tp2_name=tp2_name,
                status=SyncStatus.SKIPPED,
                message=skip_reason,
            )

        # An unreadable definition is never replaced: it may hold manual work.
        if read_error:
            logger.error(f"Error reading existing definition {tp2_name}: {read_error}")
            return ModSyncResult(
                tp2_name=tp2_name,
                status=SyncStatus.ERROR,
                message=f"Unreadable definition: {read_error}",
            )

        # Check if we should process this mod
        if is_new and not self.config.create_new:
            return ModSyncResult(
                tp2_name=tp2_name,
                status=SyncStatus.SKIPPED,
                message="create_new disabled",
            )

        if not is_new and not self.config.update_existing:
            return ModSyncResult(
                tp2_name=tp2_name,
                status=SyncStatus.SKIPPED,
                message="update_existing disabled",
            )

        # Gather data from all sources, the release first: it decides the files
        merger = DefinitionMerger(tp2_name.lower())
        sources_used = ["lcc"]
        merger.add_source("lcc", lcc_data)

        stored_files = (existing or {}).get("files")
        files = files_before_update = stored_files if isinstance(stored_files, list) else []

        # A new mod requiring files can only get them from its source: it is always checked
        requires_files = is_new and self.config.skip_new_without_files
        source_update = SourceUpdate()
        if self.config.check_sources or requires_files:
            source_update = self._check_source(tp2_name, existing, lcc_data)
            if source_update.data:
                merger.add_source(source_update.source_name, source_update.data)
                sources_used.append(source_update.source_name)
                files = source_update.data.get("files") or files

        if requires_files and not files:
            return self._leave_uncreated(tp2_name, source_update.check)

        # Unchecked mod downloaded from a commit (GitHub disabled, deferred, unavailable):
        # its stored files still come from that commit, whose reference the version keeps
        if kept_reference := self._unchecked_reference(tp2_name, existing, source_update):
            merger.add_source("pin", {"version": kept_reference})

        # Archive of the machine: downloaded when newly served, described when it is not
        processed = ProcessedArchives(files)
        if files:
            processed = self._process_archives(
                tp2_name, files, files_before_update, source_update.refresh_archive
            )
            merger.add_source("archive", {"files": processed.files})
            sources_used.append(
                "archive" if processed.files != stored_files else "archive (validated)"
            )
        files, machine_archive = processed.files, processed.machine_archive

        # A new archive is only described once downloaded: nothing is saved otherwise
        if processed.unavailable_archive or (
            source_update.required_archive
            and not all(isinstance(entry, dict) and "size" in entry for entry in files)
        ):
            return self._leave_unchanged(tp2_name, is_new, source_update, processed)

        # Extracted files are read only when they come from the current archive
        if self._refresh_extraction(tp2_name, machine_archive):
            self._add_parsed_sources(merger, sources_used, tp2_name, existing)

        # Merge; a new definition has no stored components to compare with
        merged = merger.merge(existing)
        component_changes = merger.component_changes if existing else ComponentChanges()

        # Check if anything changed
        if existing and not merger.has_changes(existing, merged):
            self._commit_source_update(tp2_name, source_update)
            return ModSyncResult(
                tp2_name=tp2_name,
                status=SyncStatus.UNCHANGED,
                sources_used=sources_used,
                component_changes=component_changes,
            )

        # Save definition
        try:
            self._save_definition(definition_path, merged)
        except Exception as e:
            logger.error(f"Error saving definition {tp2_name}: {e}")
            return ModSyncResult(
                tp2_name=tp2_name,
                status=SyncStatus.ERROR,
                message=f"Save failed: {e}",
            )
        self.catalogue.update(tp2_name, merged)

        # The saved definition no longer refers to the archives it replaced
        if machine_archive:
            self.archive_source.retire_unlisted(files_before_update, merged["files"])
        self._commit_source_update(tp2_name, source_update)

        status = SyncStatus.CREATED if is_new else SyncStatus.UPDATED
        return ModSyncResult(
            tp2_name=tp2_name,
            status=status,
            sources_used=sources_used,
            component_changes=component_changes,
        )

    def _leave_uncreated(self, tp2_name: str, check: SourceCheck | None) -> ModSyncResult:
        """Report a new mod no source provides files for: its definition is not created.

        Nothing is recorded, the source check included: the mod is checked
        again at the next run, whatever the check interval.
        """
        if check and check.outcome is ConsultationOutcome.FAILED:
            status, message = SyncStatus.ERROR, f"Source check failed: {check.explanation}"
        elif check and check.outcome is ConsultationOutcome.DEFERRED:
            status, message = SyncStatus.DEFERRED, f"Source check deferred: {check.explanation}"
        else:
            status, message = SyncStatus.SKIPPED, "No source provides files"

        logger.info(f"{tp2_name}: {message}, definition not created")
        if status is not SyncStatus.ERROR:
            self.stats.new_mods_not_created.append((tp2_name, message))
        return ModSyncResult(tp2_name=tp2_name, status=status, message=message)

    def _leave_unchanged(
        self,
        tp2_name: str,
        is_new: bool,
        source_update: SourceUpdate,
        processed: ProcessedArchives,
    ) -> ModSyncResult:
        """Report a mod whose archive could not be obtained: its definition is not written.

        A new mod is not created, an existing definition stays as it is. The
        source check is not recorded either: the mod is checked again at the next run.
        """
        if source_update.required_archive:
            message = f"Archive of {source_update.required_archive} not downloaded"
        else:
            message = f"Archive {processed.unavailable_archive} not obtained"
        if processed.download_error:
            message = f"{message}: {processed.download_error}"

        outcome = "definition not created" if is_new else "definition left unchanged"
        logger.warning(f"{tp2_name}: {message}, {outcome}")
        if source_update.check:
            self.stats.pending_updates.append((tp2_name, source_update.check, message))
        return ModSyncResult(tp2_name=tp2_name, status=SyncStatus.ERROR, message=message)

    def _add_parsed_sources(
        self,
        merger: DefinitionMerger,
        sources_used: list[str],
        tp2_name: str,
        existing: dict | None,
    ) -> None:
        """Add the data parsed from the extracted TP2 and INI files of a mod."""
        if self.config.extract_tp2 and self.tp2_source:
            stored_games = (existing or {}).get("games")
            supported_games = set(stored_games) if stored_games else None

            stored_languages = (existing or {}).get("languages")
            tp2_data = self.tp2_source.extract(
                tp2_name,
                supported_games,
                labels_language(
                    stored_languages if isinstance(stored_languages, dict) else None
                ),
            )
            if tp2_data:
                pending = tp2_data.pop("deferred_rules", None)
                if isinstance(pending, DeferredTp2Rules):
                    self._pending_rules[tp2_name] = pending
                merger.add_source("tp2", tp2_data)
                sources_used.append("tp2")

        if self.config.extract_ini and self.ini_source:
            ini_data = self.ini_source.extract(tp2_name)
            if ini_data:
                merger.add_source("ini", ini_data)
                sources_used.append("ini")

    def _check_source(
        self, tp2_name: str, existing: dict | None, lcc_data: dict
    ) -> SourceUpdate:
        """Check the source of a mod: its GitHub repository, or else its Weasel Mods page.

        A mod provided by another one has no publication of its own: a source
        found for it (an LCC entry shared with a fork, for instance) would
        replace the files of its provider. Every other mod having a source is
        counted, checked or not.
        """
        if provider := (existing or {}).get("provided_by"):
            logger.debug(f"Source check of {tp2_name} skipped: provided by {provider}")
            return SourceUpdate()

        update = self._check_github(tp2_name, existing, lcc_data) or self._check_weasel(
            tp2_name, existing
        )
        if update is None:
            return SourceUpdate()

        self.stats.add_check(tp2_name, update.check)
        return update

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

        current_version = str((existing or {}).get("version") or "")
        if self.github_processor.compare_versions(current_version, update.tag_name):
            self.stats.github_outdated.append((tp2_name, current_version, update.tag_name))
            logger.info(f"Outdated: {tp2_name} {current_version} → {update.tag_name}")

        return SourceUpdate(
            check=update.describe(identity, existing),
            data={"version": update.version, "files": update.files},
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

        previous_reference = stored_reference((existing or {}).get("version"))
        self.stats.github_branch_heads.append((tp2_name, previous_reference, update.version))
        logger.info(
            f"No GitHub release for {tp2_name}: using its default branch {update.version}"
        )

        return SourceUpdate(
            check=update.describe(identity, existing),
            source_name="pin",
            data={"version": update.version, "files": update.files},
            required_archive=f"default branch commit {update.version}",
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

        if release := update.newer_release:
            published = f"{release.published_date:%Y-%m-%d}"
            self.stats.github_releases_after_pin.append(
                (tp2_name, release.tag_name, published, update.recipe.version)
            )
            logger.warning(
                f"Pinned GitHub mod {tp2_name}: release {release.tag_name} published on {published}, "
                f"after {update.recipe.version} ({update.recipe.date:%Y-%m-%d}); consider unpinning it"
            )

        return SourceUpdate(
            check=update.describe(identity, existing),
            source_name="pin",
            data={"version": update.recipe.version, "files": update.files},
            pinned=update,
            required_archive=f"pinned commit {update.recipe.version}",
        )

    def _check_weasel(self, tp2_name: str, existing: dict | None) -> SourceUpdate | None:
        """Check the package page of a mod on Weasel Mods; None when it has none.

        The version the page announces is the one of the definition: a TP2
        read from an earlier extraction never replaces it. While the page is
        not consulted, the version last applied from it is kept.
        """
        page_url = WeaselSource.find_page(existing)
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
            return SourceUpdate(check, "weasel", kept_version)

        try:
            publication = self.weasel_source.fetch(page_url)
        except WeaselUnavailableError as e:
            logger.warning(f"Weasel Mods check of {tp2_name} failed: {e}")
            check = WeaselSource.unanswered(identity, ConsultationOutcome.FAILED, str(e))
            return SourceUpdate(check, "weasel", kept_version)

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
            source_name="weasel",
            data=data,
            required_archive=(
                f"Weasel Mods publication {publication.version}" if renews_archive else None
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
        if source_update.source_name == "pin" or (existing or {}).get("provided_by"):
            return None

        if recipe := self.github_recipes.get(tp2_name):
            return recipe.version

        check = source_update.check
        if check and check.outcome is ConsultationOutcome.SUCCEEDED:
            return None
        return stored_reference((existing or {}).get("version"))

    def _commit_source_update(self, tp2_name: str, source_update: SourceUpdate) -> None:
        """Record a source check once the definition it produced is saved or unchanged."""
        check = source_update.check
        if check and check.outcome is ConsultationOutcome.SUCCEEDED:
            self.source_checks.record(
                tp2_name, check.identity, publication=source_update.publication
            )

        pinned = source_update.pinned
        if pinned and pinned.advanced:
            previous_version = pinned.previous.version
            self.github_recipes.set(tp2_name, pinned.recipe)
            self.stats.github_pins_advanced.append(
                (tp2_name, previous_version, pinned.recipe.version)
            )
            logger.warning(
                f"Pinned GitHub mod {tp2_name} moved to {pinned.recipe.version} "
                f"({pinned.recipe.date:%Y-%m-%d}), previously {previous_version}: review the update"
            )

    def _process_archives(
        self, tp2_name: str, files: list, previous_files: list, refresh: bool = False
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
                archive = self.archive_source.process(file_entry, refresh=renewed)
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

    def _refresh_extraction(self, tp2_name: str, machine_archive: ArchiveFile | None) -> bool:
        """Extract the machine archive again if needed; tell whether extracted files may be read.

        Without archive extraction, the extracted mods directory is maintained
        by hand and always read. Otherwise an extraction that cannot be checked
        against the current archive is never read.
        """
        if not self.selective_extractor:
            return True

        if machine_archive is None:
            if self.selective_extractor.read_stamp(self.config.mods_dir, tp2_name):
                logger.warning(
                    f"No current archive for {tp2_name}: its previous extraction is not read"
                )
                return False
            return True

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
