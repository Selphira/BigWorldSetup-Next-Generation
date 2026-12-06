"""Plan, journal and sequence orchestration of an installation run.

The installation page only presents what this object decides: it never
builds a plan, edits the journal or chooses the next operations itself.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import logging
from pathlib import Path

from PySide6.QtCore import QLockFile

from constants import (
    INSTALLATION_JOURNAL_FILE,
    INSTALLATION_TYPE_PAGE_ID,
    QUICK_MODE_OPTION,
    RUN_HISTORY_DIR,
)
from core.atomic_io import set_aside_files, set_aside_unreadable
from core.ComponentReference import ComponentReference
from core.ExtractionManifest import ExtractionManifest
from core.GameModels import GameDefinition
from core.InstallationDiagnostic import InstallationDiagnostic
from core.InstallationJournal import (
    InstallationJournal,
    JournalError,
    Operation,
    OperationDecision,
    RunClosure,
    RunDivergenceError,
    RunPlan,
    RunSequence,
)
from core.InstallationReconciler import InstallationReconciler, ReconciliationReport
from core.InstallationUninstaller import (
    InstallationUninstaller,
    UninstallPlan,
    UninstallRefused,
    UninstallWorker,
)
from core.Mod import SubComponent
from core.models.PauseEntry import PAUSE_PREFIX, PauseEntry
from core.StateManager import StateManager
from core.TranslationManager import tr
from core.weidu_types import ComponentInfo
from core.WeiDUDebugParser import WeiDUDebugParser
from core.WeiDUInstallerEngine import WeiDUInstallerEngine
from core.WeiDULogParser import WeiDULogParser

logger = logging.getLogger(__name__)


class InstallationError(Exception):
    """A run cannot start or continue; the message is meant for the user."""


@dataclass
class PreparedSequence:
    """Remaining work of one journal sequence, rebuilt from the saved operations.

    Attributes:
        number: Index of the sequence in the journal
        folder: Game folder modified by the sequence
        batches: Remaining batches, each launched by one WeiDU process
    """

    number: int
    folder: Path
    batches: list[list[ComponentInfo]]


@dataclass
class StartReport:
    """What the user must know before the run (re)starts."""

    resumed: bool
    reconciliation: ReconciliationReport = field(default_factory=ReconciliationReport)
    catalogue_changes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DisplayedPlan:
    """Plan shown to the user: frozen by the open run, or the current choices before it.

    Attributes:
        game: Game of the plan, None when the catalogue no longer knows it
        orders: Components of each sequence, in installation order
        folders: Folder of each game of the plan
        journal: Journal of the open run, None before it starts
    """

    game: GameDefinition | None
    orders: dict[int, list[str]]
    folders: dict[str, str]
    journal: InstallationJournal | None

    @property
    def component_count(self) -> int:
        """Components planned over the sequences of the game."""
        return sum(len(self.orders.get(index, [])) for index in range(self.game.sequence_count))


class InstallationExecutor:
    """Own the run plan, its journal, its lock and the order of sequences."""

    def __init__(
        self,
        state_manager: StateManager,
        journal_path: Path | None = None,
        history_dir: Path | None = None,
    ):
        self._state = state_manager
        self._log_parser = WeiDULogParser()
        self._reconciler = InstallationReconciler(self._log_parser)
        self._uninstaller = InstallationUninstaller(self._log_parser)

        self.journal_path = journal_path or INSTALLATION_JOURNAL_FILE
        self.history_dir = history_dir or RUN_HISTORY_DIR
        self._lock = QLockFile(str(self.journal_path) + ".lock")
        self.journal: InstallationJournal | None = None
        self.load_error: str | None = None

    # ------------------------------------------------------------------
    # Journal and lock
    # ------------------------------------------------------------------

    @property
    def is_active(self) -> bool:
        """Whether a run is open: running, interrupted, suspended or played."""
        return bool(self.journal and self.journal.active)

    @property
    def has_current_run(self) -> bool:
        """Whether the current run directory holds a run: open, or with an unreadable journal."""
        return self.is_active or self.load_error is not None

    def load(self) -> None:
        """Read the journal; an unreadable journal is reported through `load_error`."""
        try:
            self.journal = InstallationJournal.load(self.journal_path)
            self.load_error = None
        except JournalError as error:
            logger.error("Unreadable installation journal %s: %s", self.journal_path, error)
            self.journal = None
            self.load_error = str(error)

    def displayed_plan(self) -> DisplayedPlan:
        """Frozen plan of the open run; before it starts, the current game, order and folders."""
        games = self._state.get_game_manager()
        if self.is_active:
            plan = self.journal.plan
            return DisplayedPlan(games.get(plan.game), plan.orders, plan.folders, self.journal)
        return DisplayedPlan(
            games.get(self._state.get_selected_game()),
            self._state.get_install_order(),
            self._state.get_game_folders(),
            None,
        )

    def set_aside_unreadable_journal(self) -> Path:
        """Rename an unreadable journal so that a new run can start.

        Returns:
            New path of the journal, kept for diagnosis
        """
        target = set_aside_unreadable(self.journal_path)
        logger.warning("Installation journal set aside: %s", target)
        self.load_error = None
        return target

    def acquire(self) -> bool:
        """Prevent another instance from executing the same journal."""
        self.journal_path.parent.mkdir(parents=True, exist_ok=True)
        return self._lock.isLocked() or self._lock.tryLock(0)

    def release(self) -> None:
        if self._lock.isLocked():
            self._lock.unlock()

    # ------------------------------------------------------------------
    # Run lifecycle
    # ------------------------------------------------------------------

    def start(self, batch: bool) -> StartReport:
        """Resume the active run, or freeze the current selection into a new one.

        Args:
            batch: Whether consecutive components of a mod share one WeiDU process

        Raises:
            InstallationError: The run cannot start
        """
        self.load()
        if self.load_error:
            raise InstallationError(self.load_error)

        try:
            if self.is_active:
                reconciliation = self._reconciler.reconcile(self.journal)
                for sequence in self.journal.sequences:
                    sequence.verify_preparation()
                return StartReport(
                    resumed=True,
                    reconciliation=reconciliation,
                    catalogue_changes=self._catalogue_changes(self.journal),
                )

            plan = self._plan_from_state(batch)
            sequences = self._capture(plan)
            self._ensure_unmodded(sequences)
            self._freeze_preparations(sequences)
            self.journal = InstallationJournal(self.journal_path, plan, sequences)
            self.journal.save()
        except (RunDivergenceError, OSError) as error:
            raise InstallationError(str(error)) from error

        logger.info("New installation run with %d sequences", len(sequences))
        return StartReport(resumed=False)

    def decide(self, sequence: int, position: int, decision: OperationDecision) -> None:
        """Record the user decision for an operation without a proven result."""
        operation = self.journal.sequences[sequence].operations[position]
        self.journal.decide(sequence, position, decision, self.is_logged(sequence, position))
        logger.info("Decision %s recorded for %s", decision.value, operation.reference)

    def is_logged(self, sequence: int, position: int) -> bool:
        """Whether WeiDU.log currently records the component of an operation."""
        operation = self.journal.sequences[sequence].operations[position]
        folder = Path(self.journal.sequences[sequence].folder)
        return operation.weidu_identity in self._reconciler.logged_identities(folder)

    def next_sequence(self, start: int) -> PreparedSequence | None:
        """First sequence from `start` that still has work, or None when the run is done.

        Raises:
            InstallationError: A saved operation no longer exists in the catalogue
        """
        for number in range(start, len(self.journal.sequences)):
            if any(op.needs_work for op in self.journal.sequences[number].operations):
                return self._prepare_sequence(number)
        return None

    def create_engine(self, prepared: PreparedSequence) -> WeiDUInstallerEngine:
        """WeiDU engine of a sequence folder, with weidu.conf and WeiDU.log in place.

        Raises:
            InstallationError: WeiDU is missing or the folder cannot be prepared
        """
        engine = self._locate_engine(prepared.number, prepared.folder)
        try:
            engine.init_weidu_conf(self.journal.plan.game_language)
            engine.init_weidu_log()
        except OSError as error:
            raise InstallationError(str(error)) from error
        return engine

    def _locate_engine(self, number: int, folder: Path) -> WeiDUInstallerEngine:
        """WeiDU engine of a sequence folder.

        Raises:
            InstallationError: WeiDU is missing from the folder
        """
        engine = WeiDUInstallerEngine(folder, self._log_parser, WeiDUDebugParser())
        if not engine.locate_weidu():
            raise InstallationError(
                tr(
                    "page.installation.error_no_weidu_message",
                    sequence=number + 1,
                    folder=str(folder),
                )
            )
        return engine

    # ------------------------------------------------------------------
    # Uninstallation
    # ------------------------------------------------------------------

    def can_uninstall(self, sequence: int, position: int) -> bool:
        """Whether an installed component of the open run can be uninstalled."""
        return self.is_active and self._uninstaller.can_uninstall(
            self.journal, sequence, position
        )

    def plan_uninstall(self, sequence: int, position: int) -> UninstallPlan:
        """What uninstalling a component removes and reinstalls.

        Raises:
            InstallationError: The component cannot be uninstalled
        """
        try:
            return self._uninstaller.plan(self.journal, sequence, position)
        except UninstallRefused as error:
            raise InstallationError(str(error)) from error

    def can_ignore(self, sequence: int, position: int) -> bool:
        """Whether a pending component of the open run can be left out."""
        return self.is_active and self.journal.can_ignore(sequence, position)

    def can_requeue(self, sequence: int, position: int) -> bool:
        """Whether a component left out of the open run can be installed again, in order."""
        return self.is_active and self.journal.can_requeue(sequence, position)

    def ignore(self, sequence: int, position: int) -> None:
        """Leave a pending component out of the run."""
        self.journal.ignore(sequence, position)
        logger.info(
            "Ignored %s", self.journal.sequences[sequence].operations[position].reference
        )

    def requeue(self, sequence: int, position: int) -> list[str]:
        """Put a component left out of the run back in the queue.

        Returns:
            References of the blocked components released with it
        """
        released = self.journal.requeue(self._state.get_rule_manager(), sequence, position)
        logger.info(
            "Requeued %s (released: %s)",
            self.journal.sequences[sequence].operations[position].reference,
            ", ".join(released) or "none",
        )
        return released

    def create_uninstall_worker(self, plan: UninstallPlan) -> UninstallWorker:
        """Worker executing an uninstall plan in the folder of its sequence.

        Raises:
            InstallationError: WeiDU is missing from the folder
        """
        number = plan.target[0]
        engine = self._locate_engine(number, Path(self.journal.sequences[number].folder))
        return UninstallWorker(engine, plan, self.journal, self._log_parser)

    # ------------------------------------------------------------------
    # Run closure
    # ------------------------------------------------------------------

    def verify_played(self) -> ReconciliationReport:
        """Check the games once every sequence ran; the run stays open until finished.

        Raises:
            InstallationError: A game folder was replaced during the run
        """
        try:
            return self._reconciler.reconcile(self.journal)
        except RunDivergenceError as error:
            raise InstallationError(str(error)) from error

    @property
    def is_played(self) -> bool:
        """Whether the open run has nothing left to install or to decide."""
        return bool(self.journal and self.journal.played)

    def finish(self) -> Path | None:
        """Close a played run, complete or not, at the explicit request of the user.

        Returns:
            History archive of the run, or None when the run is not played

        Raises:
            InstallationError: The archive or the emptying of the current run failed
        """
        if not self.is_played:
            logger.warning("Finish ignored: the run is not played")
            return None
        return self._close(RunClosure.FINISHED)

    def cancel(self) -> Path | None:
        """Abandon the open run.

        Returns:
            History archive of the run, or None when no run is open

        Raises:
            InstallationError: The archive or the emptying of the current run failed
        """
        if not self.is_active:
            logger.warning("Cancel ignored: no run is open")
            return None
        return self._close(RunClosure.CANCELLED)

    def _close(self, closure: RunClosure) -> Path:
        """Archive the closed run in the history, then empty the current run directory.

        The saved journal is never written closed: until the archive exists, the
        run stays open and resumable; once it exists, the archive holds the closure.
        """
        closed = self.journal.closed_copy(closure)
        archive = InstallationDiagnostic.history_path(self.history_dir, closed)
        try:
            InstallationDiagnostic(self.journal_path).export(archive, closed)
        except OSError as error:
            logger.error("Run history archive %s not written: %s", archive, error)
            raise InstallationError(
                tr("page.installation.history_failed", path=str(archive), error=str(error))
            ) from error
        logger.info(
            "Installation run %s closed (%s), archived to %s",
            closed.lifecycle.run_id,
            closure.value,
            archive,
        )

        try:
            self._clear_current_run()
        except OSError as error:
            logger.error("Current run directory not emptied: %s", error)
            raise InstallationError(
                tr(
                    "page.installation.current_run_not_cleared",
                    archive=str(archive),
                    path=str(self.journal_path.parent),
                    error=str(error),
                )
            ) from error
        self.journal = None
        return archive

    def _clear_current_run(self) -> None:
        """Remove the journal last: an interruption before leaves the run open."""
        for set_aside in set_aside_files(self.journal_path):
            set_aside.unlink()
        self.journal_path.unlink(missing_ok=True)

    # ------------------------------------------------------------------
    # Plan resolution
    # ------------------------------------------------------------------

    def resolve_components(
        self, order_list: list[str], selection: list[str], folders: dict[str, str]
    ) -> list[ComponentInfo]:
        """Convert an order into components with their SUB answers and requirements.

        Args:
            order_list: Component references ("mod:comp") of one sequence
            selection: Selected references, SUB options included
            folders: Game folders by game code

        Returns:
            Components in order

        Raises:
            ValueError: A reference is invalid or unknown
        """
        selected = set(ComponentReference.from_string_list(selection))
        options_by_base: dict[ComponentReference, set[ComponentReference]] = {}
        for ref in selected:
            if ref.is_sub_option():
                options_by_base.setdefault(ref.get_base_component_reference(), set()).add(ref)

        return [
            ComponentInfo(comp_id, None, None, PAUSE_PREFIX, idx)
            if PauseEntry.is_pause(comp_id)
            else self._resolve_component(comp_id, idx, selected, options_by_base, folders)
            for idx, comp_id in enumerate(order_list)
        ]

    def _resolve_component(
        self,
        comp_id: str,
        idx: int,
        selected: set[ComponentReference],
        options_by_base: dict[ComponentReference, set[ComponentReference]],
        folders: dict[str, str],
    ) -> ComponentInfo:
        mod_id, separator, comp_key = comp_id.partition(":")
        mod = self._state.get_mod_manager().get_mod_by_id(mod_id) if separator else None
        reference = ComponentReference(mod_id, comp_key)
        component = mod.get_component(comp_key) if mod else None
        if not component or not reference.is_component():
            raise ValueError(comp_id)

        options = options_by_base.get(reference, set())
        answers = []
        if isinstance(component, SubComponent):
            answers = component.ordered_answers({option.comp_key for option in options})
        arguments = []
        if mod_id.lower() == "eet":
            arguments = ["--args-list", "p", f'"{folders.get("sod")}"']

        rules = self._state.get_rule_manager()
        return ComponentInfo(
            tp2_name=mod.tp2,
            comp_id=str(reference),
            mod=mod,
            component=component,
            sequence_idx=idx,
            requirements=tuple(rules.active_requirements(reference, selected, options)),
            subcomponent_answers=answers,
            extra_args=arguments,
        )

    @staticmethod
    def group_batches(
        components: list[ComponentInfo], batch: bool
    ) -> list[list[ComponentInfo]]:
        """Group consecutive components of a mod; SUB, pauses and dependents stay alone."""
        if not batch:
            return [[comp] for comp in components]

        batches: list[list[ComponentInfo]] = []
        current: list[ComponentInfo] = []
        for comp in components:
            stands_alone = (
                comp.subcomponent_answers or comp.component is None or comp.requirements
            )
            if current and (stands_alone or not InstallationExecutor._joins(current[0], comp)):
                batches.append(current)
                current = []
            if stands_alone:
                batches.append([comp])
            else:
                current.append(comp)
        if current:
            batches.append(current)
        return batches

    @staticmethod
    def _joins(first: ComponentInfo, comp: ComponentInfo) -> bool:
        """Whether a component can share the WeiDU process of a batch."""
        return (
            first.mod.id == comp.mod.id and first.component.is_dwn() == comp.component.is_dwn()
        )

    def _plan_from_state(self, batch: bool) -> RunPlan:
        languages = self._state.get_languages_order()
        plan = RunPlan(
            self._state.get_selected_game(),
            {
                key: str(Path(value).resolve())
                for key, value in self._state.get_game_folders().items()
                if value
            },
            self._state.get_install_order(),
            list(self._state.get_selected_components()),
            languages[0],
            self._installation_languages(languages),
            batch,
        )
        try:
            plan.verify_coverage()
        except ValueError as error:
            raise InstallationError(
                tr("page.installation.invalid_plan", reference=str(error))
            ) from error
        return plan

    def _installation_languages(self, languages: list[str]) -> list[str]:
        """Languages offered to the mods, in the user's order of priority.

        The selection page narrows them to the languages it shows; the quick
        installation never visits it and offers them all.
        """
        if self._state.get_page_option(INSTALLATION_TYPE_PAGE_ID, QUICK_MODE_OPTION, False):
            return list(languages)
        selected_languages = self._state.get_page_option(
            "mod_selection", "selected_languages", []
        )
        return [lang for lang in languages if lang in selected_languages]

    def _capture(self, plan: RunPlan) -> list[RunSequence]:
        """Freeze the plan into journal sequences of operations."""
        game = self._state.get_game_manager().get(plan.game)
        if not game or not plan.orders:
            raise InstallationError(tr("page.installation.summary.no_data"))

        sequences = []
        for seq_idx in range(game.sequence_count):
            sequence = game.get_sequence(seq_idx)
            order = plan.orders.get(seq_idx, [])
            if not sequence or not order:
                continue
            folder = plan.folders.get(sequence.game)
            if not folder:
                raise InstallationError(
                    tr("page.installation.error_no_folder_message", sequence=seq_idx + 1)
                )
            try:
                components = self.resolve_components(order, plan.selection, plan.folders)
            except ValueError as error:
                raise InstallationError(
                    tr("page.installation.invalid_plan", reference=str(error))
                ) from error

            folder_path = Path(folder).resolve(strict=True)
            operations = [
                self._capture_operation(comp, number, plan.languages)
                for number, batch in enumerate(self.group_batches(components, plan.batch))
                for comp in batch
            ]
            sequences.append(
                RunSequence(str(folder_path), RunSequence.identify(folder_path), operations)
            )
        return sequences

    @classmethod
    def _capture_operation(
        cls, comp: ComponentInfo, batch: int, languages: list[str]
    ) -> Operation:
        requirements = sorted(
            Operation.requirement_key(
                json.loads(json.dumps(asdict(rule), default=lambda value: value.value))
            )
            for rule in comp.requirements
        )
        return Operation(
            reference=comp.comp_id,
            tp2=comp.tp2_name,
            language=cls._language_index(comp, languages),
            batch=batch,
            answers=comp.subcomponent_answers,
            arguments=comp.extra_args or [],
            requirements=requirements,
            kind=str(comp.component.comp_type) if comp.component else "pause",
            version=comp.mod.version if comp.mod else "",
            archive_owner=(comp.mod.provided_by or comp.mod.id) if comp.mod else None,
        )

    @staticmethod
    def _language_index(comp: ComponentInfo, languages: list[str]) -> int | None:
        """WeiDU index of the first offered language the mod supports.

        A mod supporting none of them is installed in its first language: WeiDU
        cannot be launched without one. Pauses have no mod and no language.
        """
        mod = comp.mod
        if mod is None:
            return None
        index = mod.get_language_index(languages)
        if index is None and mod.languages:
            index = min(mod.languages.values())
            logger.warning(
                "%s supports none of the languages %s: installed in its language %d",
                comp.comp_id,
                languages,
                index,
            )
        return index

    @staticmethod
    def _freeze_preparations(sequences: list[RunSequence]) -> None:
        """Require a proven preparation for every operation and record its archive.

        Raises:
            InstallationError: Components whose files were not prepared from a
                verified archive (extraction missing, failed or outdated)
        """
        unprepared = []
        for sequence in sequences:
            owned = [op for op in sequence.operations if op.archive_owner is not None]
            manifests = ExtractionManifest.load_for_owners(
                Path(sequence.folder), (op.archive_owner for op in owned)
            )
            for op in owned:
                manifest = manifests[op.archive_owner]
                if manifest is None:
                    unprepared.append(op.reference)
                else:
                    op.archive_sha256 = manifest.archive_sha256
        if unprepared:
            raise InstallationError(
                tr("page.installation.unprepared", references=", ".join(unprepared))
            )

    def _ensure_unmodded(self, sequences: list[RunSequence]) -> None:
        for sequence in sequences:
            if self._reconciler.logged_identities(Path(sequence.folder)):
                raise InstallationError(
                    tr(
                        "page.installation.error_already_modded_message",
                        game_folder=sequence.folder,
                    )
                )

    def _catalogue_changes(self, journal: InstallationJournal) -> list[str]:
        """References whose recipe differs in the current catalogue (informative)."""
        try:
            current = self._capture(journal.plan)
        except (InstallationError, OSError) as error:
            return [str(error)]

        saved_recipes = [op.recipe for seq in journal.sequences for op in seq.operations]
        current_recipes = [op.recipe for seq in current for op in seq.operations]
        if len(saved_recipes) != len(current_recipes):
            return [tr("page.installation.catalogue_restructured")]
        return [
            saved[0]
            for saved, now in zip(saved_recipes, current_recipes, strict=True)
            if saved != now
        ]

    def _prepare_sequence(self, number: int) -> PreparedSequence:
        sequence = self.journal.sequences[number]
        batches: dict[int, list[ComponentInfo]] = {}
        for position, op in enumerate(sequence.operations):
            if op.needs_work:
                batches.setdefault(op.batch, []).append(self._component_of(op, position))
        return PreparedSequence(
            number, Path(sequence.folder), [batches[key] for key in sorted(batches)]
        )

    def _component_of(self, op: Operation, position: int) -> ComponentInfo:
        """Component to execute, with the recipe saved in the journal."""
        if op.is_pause:
            return ComponentInfo(op.reference, None, None, PAUSE_PREFIX, position)

        mod_id, _, comp_key = op.reference.partition(":")
        mod = self._state.get_mod_manager().get_mod_by_id(mod_id)
        component = mod.get_component(comp_key) if mod else None
        if component is None:
            raise InstallationError(
                tr("page.installation.missing_component", reference=op.reference)
            )
        return ComponentInfo(
            comp_id=op.reference,
            mod=mod,
            component=component,
            tp2_name=op.tp2,
            sequence_idx=position,
            subcomponent_answers=list(op.answers),
            extra_args=list(op.arguments),
        )
