"""L8: a mod_sync run reports its selected mods, then the steps and the result of each one."""

import json
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from tests.conftest import OfflineLCCSource, RecordingSyncObserver
from util.mod_sync.__main__ import ConsoleObserver
from util.mod_sync.gui.sync_worker import SyncWorker
from util.mod_sync.models.sync_progress import ModEntry, SyncStep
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
    # These LCC mods have no source: they are created from LCC alone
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
        )
    ]
    assert (stats.total_lcc_mods, stats.selected_mods) == (2, 1)
    assert "Selected mods: 1" in stats.get_summary()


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
        ("step", "c#brage", SyncStep.MERGE),
        ("step", "c#brage", SyncStep.SAVE),
        ("finished", "c#brage", SyncStatus.CREATED),
        ("started", "ascension"),
        ("step", "ascension", SyncStep.MERGE),
        ("step", "ascension", SyncStep.SAVE),
        ("finished", "ascension", SyncStatus.CREATED),
    ]


def test_console_numbers_mods_among_the_selected_ones(
    definitions_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = sync_config(definitions_dir, ModFilter(tp2_names=frozenset({"ascension"})))

    ModSyncOrchestrator(config).run(ConsoleObserver())

    assert capsys.readouterr().out.splitlines() == ["[1/1] Processing: ascension"]


def test_dialog_worker_relays_a_download_once_per_percent(
    qtbot: QtBot, definitions_dir: Path
) -> None:
    worker = SyncWorker(sync_config(definitions_dir))
    percents: list[int] = []
    worker.step_percent.connect(lambda tp2_name, percent: percents.append(percent))

    worker.step_started("c#brage", SyncStep.DOWNLOAD)
    for done in range(0, 10_001, 10):
        worker.step_progress("c#brage", done, 10_000)
    # A new step starts counting again
    worker.step_started("c#brage", SyncStep.HASH)
    worker.step_progress("c#brage", 0, 10)

    assert percents == [*range(101), 0]
