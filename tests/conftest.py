"""Isolated, offline fixtures and helpers shared by the test suite."""

import atexit
from collections.abc import Callable, Iterator
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import tempfile
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
import zipfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
# Read once by `constants` (VAR_DIR_ENVIRONMENT_VARIABLE), hence set before any
# project import: the suite never writes in var/ of the checkout.
os.environ["BWS_NG_VAR_DIR"] = tempfile.mkdtemp(prefix="bws-ng-tests-var-")

from PySide6.QtCore import QCoreApplication, QObject, QThread, Signal
import pytest
from pytestqt.qtbot import QtBot

from core import InstallationExecutor as installation_executor_module
from core.AppServices import AppServices
from core.ArchiveRegistry import ArchiveRegistry
from core.ArchiveService import ArchiveService
from core.ComponentReference import ComponentReference, IndexManager, ReferenceIndexes
from core.ComponentRequirement import RequirementKind
from core.ExtractionManifest import ExtractionManifest
from core.GameManager import GameManager
from core.InstallationConfig import InstallationConfig, SelectionOptions
from core.InstallationExecutor import InstallationExecutor
from core.InstallationJournal import InstallationJournal
from core.Mod import Mod
from core.ModManager import ModManager
from core.RuleManager import RuleManager
from core.Rules import (
    DependencyRule,
    IncompatibilityRule,
    OptionalDependencyRule,
    OrderRule,
    Rule,
)
from core.StateManager import StateManager
from core.TaskRunner import TaskRunner
from core.tp2.Tp2Models import Component, WeiDUTp2
from core.tp2.WeiDUTp2Parser import WeiDUTp2Parser
from core.weidu_types import AttemptEvidence, ComponentStatus, InstallResult

# Match application import order until the parser/engine cycle is removed.
from core.WeiDUInstallerEngine import WeiDUInstallerEngine  # noqa: F401
from ui.pages.DownloadPage import DownloadPage
from ui.pages.InstallationPage import InstallationPage
from util.bench_core import wait_for_cache
from util.mod_sync import orchestrator as orchestrator_module
from util.mod_sync.gui import sync_dialog as sync_dialog_module
from util.mod_sync.models.sync_progress import ListStep, ModEntry, SyncStep
from util.mod_sync.models.sync_result import ModSyncResult
from util.mod_sync.sources import archive_source as archive_source_module
from validation.catalogue import ROOT

atexit.register(shutil.rmtree, os.environ["BWS_NG_VAR_DIR"], ignore_errors=True)

# Read and cached before external processes are forbidden: on Windows, the first
# reading may start `ver` when the WMI query fails, which made random tests fail.
platform.uname()

# Modification date older than any file a test writes afterwards (seconds since the epoch)
OLD_DATE = 100

# Archive content whose size and hash the `archive_mod` definition expects by default
CONTENT_V1 = b"archive version 1"


# ============================================================================
# Isolation
# ============================================================================


@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Prevent network/process IO and confine relative writes and the run journal to tmp."""

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Real network and external processes are forbidden in tests")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.chdir(tmp_path)
    # One run journal and lock per test, never shared through the suite var/ root
    monkeypatch.setattr(
        installation_executor_module,
        "INSTALLATION_JOURNAL_FILE",
        tmp_path / installation_executor_module.INSTALLATION_JOURNAL_FILE.name,
    )
    monkeypatch.setattr(installation_executor_module, "RUN_HISTORY_DIR", tmp_path / "history")
    # Failed downloads are retried at once: their number matters, not their pace
    monkeypatch.setattr(
        archive_source_module,
        "MOD_SYNC_DOWNLOAD_RETRY_DELAYS_SECONDS",
        (0.0,) * len(archive_source_module.MOD_SYNC_DOWNLOAD_RETRY_DELAYS_SECONDS),
    )
    IndexManager.reset()
    yield
    IndexManager.reset()


# ============================================================================
# Files
# ============================================================================


def write_json(path: Path, value: object, mtime: float | None = None) -> Path:
    """Write `value` as JSON, creating the parent folders, dated `mtime` when given."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def tree_snapshot(folder: Path) -> dict[str, bytes]:
    """Content of every file under `folder`, by relative path."""
    return {
        str(item.relative_to(folder)): item.read_bytes()
        for item in folder.rglob("*")
        if item.is_file()
    }


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


# ============================================================================
# In-memory catalogue and rules
# ============================================================================


class ModCatalogue:
    """Small in-memory catalogue implementing the manager read interface."""

    def __init__(self, mods: list[Mod]) -> None:
        self.mods: dict[str, Mod] = {mod.id: mod for mod in mods}
        self.current_language = "en_US"
        self.revision = 0

    # The manager's own listing, which only reads this mapping
    get_authors = ModManager.get_authors

    @property
    def mods_data(self) -> dict[str, Mod]:
        return self.mods

    def get_all_mods(self) -> dict[str, Mod]:
        return self.mods

    def get_mod_by_id(self, mod_id: str) -> Mod | None:
        return self.mods.get(mod_id.lower())


@pytest.fixture
def catalogue() -> ModCatalogue:
    mods = [
        Mod(
            {
                "id": name,
                "name": name,
                "links": {},
                "tp2": name,
                "games": ["eet"],
                "components": {"0": {"type": "std"}},
            }
        )
        for name in ("a", "b")
    ]
    mods.append(
        Mod(
            {
                "id": "demo",
                "name": "Demo",
                "links": {},
                "tp2": "demo",
                "games": ["eet"],
                "components": {
                    "choice_0": {"type": "muc", "components": ["10", "11"]},
                    "1": {
                        "type": "sub",
                        "prompts": {"1": {"options": ["A", "B"], "default": "A"}},
                    },
                    "2": {
                        "type": "sub",
                        "prompts": {"1": {"options": ["A", "B"], "default": "B"}},
                    },
                },
            }
        )
    )
    return ModCatalogue(mods)


@pytest.fixture
def rules(catalogue: ModCatalogue, tmp_path: Path) -> RuleManager:
    return RuleManager(catalogue, rules_dir=tmp_path / "rules")


@pytest.fixture
def no_rules() -> Mock:
    """Rule manager that never blocks a position."""
    rules = Mock()
    rules.blocked_positions.return_value = set()
    return rules


def refs(*values: str) -> list[ComponentReference]:
    return [ComponentReference.from_string(value) for value in values]


def side(references: str | list[str]) -> tuple[ComponentReference, ...]:
    """Components of a side of a rule, written "mod:key" or "mod" for the whole mod."""
    values = [references] if isinstance(references, str) else references
    return tuple(ComponentReference.from_string(value) for value in values)


def dependency_rule(
    source: str | list[str], target: str | list[str], **fields: Any
) -> DependencyRule:
    return DependencyRule(sources=side(source), targets=side(target), **fields)


def optional_dependency_rule(
    source: str | list[str], target: str | list[str], **fields: Any
) -> OptionalDependencyRule:
    return OptionalDependencyRule(sources=side(source), targets=side(target), **fields)


def incompatibility_rule(
    source: str | list[str], target: str | list[str], **fields: Any
) -> IncompatibilityRule:
    return IncompatibilityRule(sources=side(source), targets=side(target), **fields)


def order_rule(source: str | list[str], target: str | list[str], **fields: Any) -> OrderRule:
    return OrderRule(sources=side(source), targets=side(target), **fields)


def use_rules(manager: RuleManager, *rules: Rule) -> None:
    """Replace every rule of `manager` and index them."""
    manager._all_rules = list(rules)
    manager.rebuild_indexes()


# ============================================================================
# Catalogues on disk
# ============================================================================


@dataclass(frozen=True)
class ShippedCatalogue:
    """Mods, rules and games of the shipped catalogue, loaded once for the whole suite."""

    rules: RuleManager
    games: GameManager
    # Catalogue part of the global indexes, which every test starts by clearing
    references: ReferenceIndexes

    def publish_references(self) -> None:
        """Make the catalogue components resolvable again, as after its loading."""
        IndexManager.get_indexes().replace_catalogue(self.references)


@pytest.fixture(scope="session")
def shipped_catalogue(
    qapp: object, tmp_path_factory: pytest.TempPathFactory
) -> ShippedCatalogue:
    cache_dir = tmp_path_factory.mktemp("shipped-cache")
    mod_manager = ModManager(ROOT / "data" / "mods", cache_dir=cache_dir / "mods")
    rule_manager = RuleManager(mod_manager, ROOT / "data" / "rules")
    wait_for_cache(mod_manager)
    assert rule_manager.load_rules(mod_manager.current_language)

    references = ReferenceIndexes()
    references.replace_catalogue(IndexManager.get_indexes())
    games = GameManager(ROOT / "data" / "games")
    games.load_games()
    return ShippedCatalogue(rule_manager, games, references)


@pytest.fixture
def shipped_rules(shipped_catalogue: ShippedCatalogue) -> RuleManager:
    """Rules of the shipped catalogue, indexed against its mods."""
    return shipped_catalogue.rules


@pytest.fixture
def small_catalogue(tmp_path: Path) -> tuple[Path, Path]:
    data, schemas = tmp_path / "data", tmp_path / "schemas"
    shutil.copytree(ROOT / "validation" / "schemas", schemas)
    write_json(
        data / "mods" / "demo.json",
        {
            "name": "Demo",
            "version": "1",
            "tp2": "demo",
            "games": ["eet"],
            "categories": ["npc"],
            "components": {"0": {"type": "std"}},
            "translations": {
                "en_US": {"description": "Synthetic fixture", "components": {"0": "Demo"}}
            },
            "links": {},
            "authors": ["Test"],
            "safe": 2,
        },
    )
    write_json(
        data / "games" / "eet.json",
        {
            "id": "eet",
            "name": "EET",
            "sequences": [{"game": "bg2ee", "order": ["demo:0"]}],
        },
    )
    for name in ("dependencies", "incompatibilities", "order"):
        write_json(data / "rules" / f"{name}.json", {"rules": []})
    return data, schemas


def mod_definition(name: str) -> dict:
    """Smallest mod definition: one standard component."""
    return {"name": name, "tp2": name, "components": {"0": {"type": "std"}}, "links": {}}


def start_cache_build(manager: ModManager) -> bool:
    """Start a background build of the cache of `manager`, stale or not.

    False if a build is already running; once started, the build ends with exactly
    one `cache_ready` or `cache_error`.
    """
    return manager._start_build(manager._current_fingerprint())


def build_cache(manager: ModManager, qtbot: QtBot) -> None:
    """Build the cache of `manager` in the background and wait for its publication."""
    with qtbot.waitSignal(manager.cache_ready, timeout=10_000):
        assert start_cache_build(manager)


# ============================================================================
# mod_sync
# ============================================================================


class OfflineLCCSource:
    """LCC source serving `MODS` without network or cache."""

    MODS: dict[str, dict] = {"demo": {"tp2": "demo", "games": ["bg2ee"]}}

    def __init__(self, overrides: object = None) -> None:
        self.overrides = overrides

    def fetch_all(self, on_file: Callable[[bool, int, int], None] | None = None) -> bool:
        # One file, as read from the cache
        if on_file is not None:
            on_file(False, 0, 1)
        return True

    def get_all_mods(self) -> dict[str, dict]:
        return self.MODS


class SkippedExtraction:
    """Extractor of mod_sync leaving the archives unread: test archives are not real ones.

    The extraction counts as current, with no file to parse.
    """

    def extract_for_parsing(
        self, archive_path: Path, destination: Path, tp2_name: str, archive_sha256: str
    ) -> bool:
        return True

    def read_stamp(self, destination: Path, tp2_name: str) -> None:
        return None


class IdleRead(QObject):
    """Background read of the mod_sync window whose answer the test sends itself."""

    finished = Signal()

    def start(self) -> None:
        pass

    def isRunning(self) -> bool:
        return False

    def wait(self) -> bool:
        return True


class IdleListWorker(IdleRead):
    """Listing of the mods, answered with `listed` or `error`."""

    stepped = Signal(object, int, int)
    listed = Signal(object)
    error = Signal(str)

    def __init__(self, config: object) -> None:
        super().__init__()
        self.config = config


class IdleQuotaWorker(IdleRead):
    """Read of the GitHub quota, answered with `checked` or `failed`; tokens are recorded."""

    checked = Signal(object)
    failed = Signal(bool)
    started_tokens: list[str | None] = []

    def __init__(self, github_token: str | None) -> None:
        super().__init__()
        self.github_token = github_token
        IdleQuotaWorker.started_tokens.append(github_token)


@pytest.fixture
def idle_sync_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """The mod_sync window neither lists the mods nor reads the GitHub quota by itself."""
    monkeypatch.setattr(sync_dialog_module, "ModListWorker", IdleListWorker)
    monkeypatch.setattr(sync_dialog_module, "GitHubQuotaWorker", IdleQuotaWorker)
    IdleQuotaWorker.started_tokens = []


@pytest.fixture
def skipped_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    """mod_sync never extracts the archives it downloads."""
    monkeypatch.setattr(orchestrator_module, "SelectiveExtractor", SkippedExtraction)


@pytest.fixture
def offline_lcc(monkeypatch: pytest.MonkeyPatch) -> type[OfflineLCCSource]:
    """mod_sync reads the LCC catalogue from `OfflineLCCSource.MODS`."""
    monkeypatch.setattr(orchestrator_module, "LCCSource", OfflineLCCSource)
    return OfflineLCCSource


class RecordingSyncObserver:
    """Observer of a mod_sync run keeping its events, in order, as tuples."""

    def __init__(self) -> None:
        self.entries: list[ModEntry] = []
        self.events: list[tuple] = []
        # Readings done before the selection, kept apart from the events of the mods
        self.readings: list[tuple[ListStep, int, int]] = []

    def list_progress(self, step: ListStep, done: int, total: int) -> None:
        self.readings.append((step, done, total))

    def mods_selected(self, entries: list[ModEntry]) -> None:
        self.entries = entries
        self.events.append(("selected", tuple(entry.tp2_name for entry in entries)))

    def mod_started(self, tp2_name: str) -> None:
        self.events.append(("started", tp2_name))

    def step_started(self, tp2_name: str, step: SyncStep) -> None:
        self.events.append(("step", tp2_name, step))

    def step_progress(self, tp2_name: str, done: int, total: int) -> None:
        self.events.append(("progress", tp2_name, done, total))

    def mod_finished(self, result: ModSyncResult) -> None:
        self.events.append(("finished", result.tp2_name, result.status))

    def rules_progress(self, done: int, total: int) -> None:
        self.events.append(("rules", done, total))

    def finished(self) -> list[tuple]:
        """Return the results reported, in order."""
        return [event for event in self.events if event[0] == "finished"]


# ============================================================================
# TP2 parsing
# ============================================================================


def parse_components(tmp_path: Path, components: str) -> WeiDUTp2:
    """Parse the demo TP2 made of `components`, without any language."""
    content = f"BACKUP ~demo/backup~\nAUTHOR ~author~\n\n{components}"
    return WeiDUTp2Parser(tmp_path).parse_string(content, "demo", None, tmp_path)


def requirement_summary(component: Component) -> list[tuple[RequirementKind, list[str]]]:
    """Kind and `tp2(component)` alternatives of each requirement of `component`."""
    return [
        (item.kind, [f"{target.tp2}({target.component})" for target in item.alternatives])
        for item in component.requirements
    ]


# ============================================================================
# Archives and download page
# ============================================================================


def archive_mod(
    sha: str | None = sha256(CONTENT_V1),
    url: str | None = "https://example.invalid/demo.zip",
    size: int = len(CONTENT_V1),
) -> Mod:
    """Demo mod distributed as the single archive demo.zip."""
    return Mod(
        {
            "id": "demo",
            "name": "Demo",
            "links": {},
            "tp2": "demo",
            "games": ["eet"],
            "components": {"0": {"type": "std"}},
            "files": [{"filename": "demo.zip", "size": size, "sha256": sha, "download": url}],
        }
    )


@pytest.fixture
def downloads(tmp_path: Path) -> Path:
    folder = tmp_path / "downloads"
    folder.mkdir()
    return folder


@pytest.fixture
def state_manager(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> StateManager:
    monkeypatch.setattr(StateManager, "STATE_FILE", tmp_path / "state.json")
    return StateManager()


def services_for(
    state: object,
    folder: Path,
    mods: object = None,
    rules: object = None,
    games: object = None,
) -> AppServices:
    """Services of a test, the archive registry in `folder`; managers not given are mocks.

    The application keeps the workers' owner until it quits: a test may end
    while a worker still runs, and its owner must not be destroyed with it.
    """
    tasks = TaskRunner()
    tasks.setParent(QCoreApplication.instance())
    return AppServices(
        state,
        games=games if games is not None else Mock(),
        mods=mods if mods is not None else Mock(),
        rules=rules if rules is not None else Mock(),
        archives=ArchiveService(ArchiveRegistry.load(folder / "archives.json")),
        tasks=tasks,
    )


def make_download_page(
    qtbot: QtBot,
    state_manager: StateManager,
    downloads: Path,
    monkeypatch: pytest.MonkeyPatch,
    mods: list[Mod],
    selection: list[str],
) -> DownloadPage:
    services = services_for(state_manager, downloads.parent, mods=ModCatalogue(mods))
    state_manager.set_selected_components(selection)
    state_manager.set_download_folder(str(downloads))
    page = DownloadPage(state_manager, services)
    qtbot.addWidget(page)
    page.retranslate_ui()
    return page


# ============================================================================
# Installation
# ============================================================================


def prepare_mods(folder: Path, catalogue: ModCatalogue) -> None:
    """Write the extraction manifests proving every mod was prepared."""
    for mod in catalogue.mods.values():
        ExtractionManifest(mod.id, "a" * 64, 0).save(
            ExtractionManifest.path_for(folder, mod.id)
        )


def start_detached(thread: QThread) -> None:
    """Start a worker no page owns; the application keeps it until it has exited.

    Without an owner, dropping the last Python reference to a running thread
    would destroy it while it still runs, which crashes the process.
    """
    thread.setParent(QCoreApplication.instance())
    thread.finished.connect(thread.deleteLater)
    thread.start()


def state_for(
    tmp_path: Path, catalogue: ModCatalogue, rules, orders: dict, selection: list[str]
) -> Mock:
    """Application state installing `orders` in French, with every mod prepared.

    The services built for it are kept as `state.services`.
    """
    state = Mock()
    state.STATE_FILE = tmp_path / "state.json"
    state.config = InstallationConfig(selection=SelectionOptions(selected_languages=["fr_FR"]))
    state.get_selected_game.return_value = "eet"
    state.get_languages_order.return_value = ["fr_FR"]
    state.get_selected_components.return_value = selection
    state.get_install_order.return_value = orders
    state.get_game_folders.return_value = {"game": str(tmp_path)}
    game = Mock(sequence_count=len(orders))
    game.get_sequence.return_value = SimpleNamespace(game="game", name="Game")
    games = Mock()
    games.get.return_value = game
    state.services = services_for(state, tmp_path, mods=catalogue, rules=rules, games=games)
    for mod in catalogue.mods.values():
        mod.languages["fr_FR"] = 0
    prepare_mods(tmp_path, catalogue)
    return state


def result(status: ComponentStatus, in_log: bool = True) -> InstallResult:
    return InstallResult(
        status, 0, "", "", [], [], evidence=AttemptEvidence(0, status, in_log=in_log)
    )


def start_run(state: Mock) -> InstallationJournal:
    """Freeze the plan into a new run, as the Start button does."""
    executor = InstallationExecutor(state, state.services)
    executor.start(batch=True)
    return executor.journal


def open_page(qtbot: QtBot, state: Mock, monkeypatch: pytest.MonkeyPatch) -> InstallationPage:
    """Installation page as shown when the application starts."""
    page = InstallationPage(state, state.services)
    qtbot.addWidget(page)
    page.load_state()
    # On screen, the page follows the shared installation session
    page._follow_sessions(True)
    # As the main window does once the run is closed
    page.workflow_reset_requested.connect(state.reset_workflow)
    page._refresh_controls()
    return page


def history(executor: InstallationExecutor) -> list[Path]:
    """Archives of the closed runs, oldest first."""
    return sorted(executor.history_dir.glob("*.zip"))


def archived_journal(executor: InstallationExecutor) -> InstallationJournal:
    """Journal of the only run archived in the history, rebuilt from its archive."""
    (archive,) = executor.history_dir.glob("*.zip")
    with zipfile.ZipFile(archive) as content:
        document = content.read(executor.journal_path.name)
    copy = executor.history_dir / executor.journal_path.name
    copy.write_bytes(document)
    try:
        return InstallationJournal.load(copy)
    finally:
        copy.unlink()


def disk_full(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every write into a zip archive fails as on a full disk."""

    def write(*args: object, **kwargs: object) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr(zipfile.ZipFile, "writestr", write)
