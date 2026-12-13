"""L8: a mod_sync run reports its selected mods, then the steps and the result of each one."""

import json
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from tests.conftest import OfflineLCCSource, RecordingSyncObserver
from util.mod_sync.__main__ import ConsoleObserver
from util.mod_sync.gui import sync_worker as sync_worker_module
from util.mod_sync.gui.sync_worker import MOD_SYNC_PROGRESS_INTERVAL_SECONDS, SyncWorker
from util.mod_sync.models.sync_progress import (
    MOD_SYNC_STEP_WEIGHTS,
    ListStep,
    ModEntry,
    SyncStep,
)
from util.mod_sync.models.sync_result import ModFilter, SyncConfig, SyncStatus
from util.mod_sync.orchestrator import ModSyncOrchestrator

EVERY_MOD = ModFilter()

LCC_MODS = {
    "c#brage": {
        "name": "Brage",
        "local_names": {"fr_FR": "Brage le Fier"},
        "tp2": "c#brage",
        "games": ["bg2ee", "eet"],
        "links": {"homepage": "https://github.com/author/brage", "forums": []},
    },
    "ascension": {"name": "Ascension", "tp2": "ascension", "games": ["bg2ee"]},
}


@pytest.fixture
def definitions_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, offline_lcc: type[OfflineLCCSource]
) -> Path:
    monkeypatch.setattr(offline_lcc, "MODS", LCC_MODS)
    directory = tmp_path / "mods"
    directory.mkdir()
    return directory


def sync_config(definitions_dir: Path, mod_filter: ModFilter = EVERY_MOD) -> SyncConfig:
    # No source provides files for these LCC mods: they are created from LCC alone
    return SyncConfig(
        definitions_dir=definitions_dir,
        archives_dir=definitions_dir.parent / "archives",
        skip_new_without_files=False,
        mod_filter=mod_filter,
    )


def test_selection_is_reported_filtered_before_any_mod_is_processed(
    definitions_dir: Path,
) -> None:
    (definitions_dir / "c#brage.json").write_text(
        json.dumps({"tp2": "c#brage", "version": "2.0", "games": ["bg2ee", "eet"]}),
        encoding="utf-8",
    )
    observer = RecordingSyncObserver()

    stats = ModSyncOrchestrator(
        sync_config(definitions_dir, ModFilter(games=frozenset({"eet"})))
    ).run(observer)

    assert observer.events[0] == ("selected", ("c#brage",))
    assert observer.entries == [
        ModEntry(
            tp2_name="c#brage",
            name="Brage",
            local_names={"fr_FR": "Brage le Fier"},
            version="2.0",
            homepage="https://github.com/author/brage",
            games=frozenset({"bg2ee", "eet"}),
            definition_path=definitions_dir / "c#brage.json",
        )
    ]
    assert (stats.total_lcc_mods, stats.selected_mods) == (2, 1)
    assert "Selected mods: 1" in stats.get_summary()


def test_listing_describes_every_lcc_mod_without_writing_any_definition(
    definitions_dir: Path,
) -> None:
    (definitions_dir / "c#brage.json").write_text(
        json.dumps({"tp2": "c#brage", "version": "2.0"}), encoding="utf-8"
    )

    entries = ModSyncOrchestrator(sync_config(definitions_dir)).list_mods()

    assert [(entry.tp2_name, entry.version) for entry in entries] == [
        ("c#brage", "2.0"),
        ("ascension", None),
    ]
    assert entries[1].definition_path == definitions_dir / "ascension.json"
    assert sorted(path.name for path in definitions_dir.iterdir()) == ["c#brage.json"]


def test_mod_entry_name_falls_back_to_english() -> None:
    entry = ModEntry("c#brage", "Brage", {"fr_FR": "Brage le Fier"})

    assert (entry.name_in("fr_FR"), entry.name_in("de_DE")) == ("Brage le Fier", "Brage")


def test_each_mod_reports_its_steps_between_its_start_and_its_result(
    definitions_dir: Path,
) -> None:
    observer = RecordingSyncObserver()

    ModSyncOrchestrator(sync_config(definitions_dir)).run(observer)

    assert observer.events == [
        ("selected", ("c#brage", "ascension")),
        ("started", "c#brage"),
        ("step", "c#brage", SyncStep.SOURCE_CHECK),
        ("step", "c#brage", SyncStep.PARSE),
        ("step", "c#brage", SyncStep.MERGE),
        ("step", "c#brage", SyncStep.SAVE),
        ("finished", "c#brage", SyncStatus.CREATED),
        ("started", "ascension"),
        ("step", "ascension", SyncStep.SOURCE_CHECK),
        ("step", "ascension", SyncStep.PARSE),
        ("step", "ascension", SyncStep.MERGE),
        ("step", "ascension", SyncStep.SAVE),
        ("finished", "ascension", SyncStatus.CREATED),
    ]


def test_console_numbers_mods_among_the_selected_ones(
    definitions_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = sync_config(definitions_dir, ModFilter(tp2_names=frozenset({"ascension"})))

    ModSyncOrchestrator(config).run(ConsoleObserver())

    # The LCC cache is read silently; a download would be printed
    assert capsys.readouterr().out.splitlines() == [
        "Indexing the catalogued components",
        "Reading the definitions of 2 LCC mods",
        "[1/1] Processing: ascension",
    ]


class FakeClock:
    """Monotonic clock of the worker, moved forward by the test."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_dialog_worker_relays_a_download_at_most_once_per_interval(
    qtbot: QtBot, definitions_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    monkeypatch.setattr(sync_worker_module.time, "monotonic", clock)
    worker = SyncWorker(sync_config(definitions_dir))
    percents: list[int] = []
    worker.step_percent.connect(lambda tp2_name, percent: percents.append(percent))

    worker.step_started("c#brage", SyncStep.DOWNLOAD)
    worker.step_progress("c#brage", 10, 100)
    # Blocks received within the interval are not relayed
    worker.step_progress("c#brage", 20, 100)
    clock.now += MOD_SYNC_PROGRESS_INTERVAL_SECONDS
    worker.step_progress("c#brage", 30, 100)
    # A new step shows its first progress at once
    worker.step_started("c#brage", SyncStep.HASH)
    worker.step_progress("c#brage", 5, 10)

    assert percents == [10, 30, 50]


def test_mod_percent_counts_the_steps_before_as_done_and_weighs_the_current_one() -> None:
    weights = MOD_SYNC_STEP_WEIGHTS
    total_weight = sum(weights.values())

    assert SyncStep.SOURCE_CHECK.mod_percent() == 0
    assert SyncStep.DOWNLOAD.mod_percent(50) == (
        (weights["source_check"] + weights["download"] / 2) * 100 // total_weight
    )
    # Steps skipped before the current one count as done
    assert SyncStep.MERGE.mod_percent() == (
        (total_weight - weights["merge"] - weights["save"]) * 100 // total_weight
    )
    assert SyncStep.SAVE.mod_percent(100) == 100


def test_listing_reports_lcc_then_each_definition_read(definitions_dir: Path) -> None:
    observer = RecordingSyncObserver()

    ModSyncOrchestrator(sync_config(definitions_dir)).list_mods(observer)

    assert observer.readings == [
        (ListStep.LCC_CACHE, 0, 1),
        (ListStep.DEFINITIONS, 0, 2),
        (ListStep.DEFINITIONS, 1, 2),
        (ListStep.DEFINITIONS, 2, 2),
    ]


def test_run_reports_its_readings_before_selecting_the_mods(definitions_dir: Path) -> None:
    observer = RecordingSyncObserver()

    ModSyncOrchestrator(sync_config(definitions_dir)).run(observer)

    assert observer.readings[:2] == [(ListStep.CATALOGUE, 0, 0), (ListStep.LCC_CACHE, 0, 1)]
    assert observer.readings[-1] == (ListStep.DEFINITIONS, 2, 2)
