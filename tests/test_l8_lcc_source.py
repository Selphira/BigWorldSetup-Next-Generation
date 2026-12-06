"""L8: the LCC source chooses which entry describes each tp2."""

from datetime import datetime, timedelta
import json
import os
from pathlib import Path

import pytest

from util.mod_sync.sources.lcc_source import LCCSource
from util.mod_sync.sources.sync_overrides import LccOverrides


def lcc_entry(mod_id: int, name: str, tp2: str, status: list[str]) -> dict:
    return {"id": mod_id, "name": name, "tp2": tp2, "games": ["BG2EE"], "status": status}


def cached_lcc(
    cache_dir: Path, entries: list[dict], overrides: LccOverrides | None = None
) -> LCCSource:
    """Return an LCC source reading the given entries from its cache, without network."""
    for filename in set(LCCSource.FILES.values()):
        (cache_dir / filename).write_text(json.dumps(entries), encoding="utf-8")

    source = LCCSource(cache_dir, overrides=overrides)
    assert source.fetch_all()
    return source


IE_SNIPPETS = lcc_entry(
    1525, "IE Snippets", "bubb_revert_pathfinding;bubb_fix_crash", ["stable"]
)


def test_obsolete_entry_never_replaces_the_maintained_one_sharing_its_tp2(
    tmp_path: Path,
) -> None:
    source = cached_lcc(
        tmp_path,
        [
            lcc_entry(959, "Six's Kitpack", "kitpack", ["stable"]),
            lcc_entry(129, "BG:EE Kitpack", "kitpack", ["obsolete"]),
        ],
    )

    assert source.get_all_mods()["kitpack"]["name"] == "Six's Kitpack"


def test_embedded_entry_never_replaces_the_maintained_one_sharing_its_tp2(
    tmp_path: Path,
) -> None:
    source = cached_lcc(
        tmp_path,
        [
            lcc_entry(2232, "Revised Enhanced Kits", "improvekit", ["stable"]),
            lcc_entry(2212, "Enhanced Kit MOD", "improvekit", ["embed"]),
        ],
    )

    assert source.get_all_mods()["improvekit"]["name"] == "Revised Enhanced Kits"


def test_ignored_entry_never_replaces_the_one_describing_its_mod(tmp_path: Path) -> None:
    source = cached_lcc(
        tmp_path,
        [
            lcc_entry(372, "Enhanced Edition Trilogy", "EET;EET_end", ["stable"]),
            lcc_entry(1609, "Enhanced Edition Trilogy Android", "EET;EET_end", ["stable"]),
        ],
        LccOverrides(ignored_entry_ids=frozenset({1609})),
    )
    mods = source.get_all_mods()

    assert mods["eet"]["name"] == mods["eet_end"]["name"] == "Enhanced Edition Trilogy"


def test_forced_name_replaces_the_lcc_name_and_its_translations(tmp_path: Path) -> None:
    snippets = {**IE_SNIPPETS, "local_name": "Extraits IE"}
    source = cached_lcc(
        tmp_path,
        [snippets],
        LccOverrides(names={"bubb_fix_crash": "Fix BG2 ToT Crash"}),
    )
    mods = source.get_all_mods()

    assert (mods["bubb_fix_crash"]["name"], mods["bubb_fix_crash"]["local_names"]) == (
        "Fix BG2 ToT Crash",
        {},
    )
    assert mods["bubb_revert_pathfinding"]["name"] == "IE Snippets"


def test_entry_without_enhanced_edition_game_never_replaces_one_sharing_its_tp2(
    tmp_path: Path,
) -> None:
    ardenor = {**lcc_entry(1891, "Ardenor's True Power", "atp", ["stable"]), "games": ["Tutu"]}
    source = cached_lcc(
        tmp_path, [lcc_entry(54, "Anomaly Tweak Pack", "atp", ["stable"]), ardenor]
    )

    assert source.get_all_mods()["atp"]["name"] == "Anomaly Tweak Pack"


def test_entry_without_enhanced_edition_game_never_names_a_mod_of_a_collection(
    tmp_path: Path,
) -> None:
    classic = {
        **lcc_entry(7, "Classic snippet", "bubb_fix_crash", ["stable"]),
        "games": ["BG2"],
    }
    source = cached_lcc(tmp_path, [classic, IE_SNIPPETS])

    assert source.get_all_mods()["bubb_fix_crash"]["name"] == "IE Snippets"


def test_mod_without_usable_entry_is_not_listed(tmp_path: Path) -> None:
    source = cached_lcc(
        tmp_path,
        [
            lcc_entry(1, "Old mod", "old", ["obsolete"]),
            lcc_entry(3, "Absorbed mod", "absorbed", ["stable", "embed"]),
            lcc_entry(4, "Abandoned mod", "abandoned", ["archived"]),
            lcc_entry(5, "Finished mod", "finished", ["archived", "stable"]),
            lcc_entry(2, "Hidden mod", "hidden_mod", ["stable", "hidden"]),
        ],
    )

    assert set(source.get_all_mods()) == {"finished"}


def test_mod_of_a_collection_takes_the_name_of_its_embedded_entry(tmp_path: Path) -> None:
    source = cached_lcc(
        tmp_path,
        [
            lcc_entry(1373, "Revert EE Pathfinding", "bubb_revert_pathfinding", ["embed"]),
            IE_SNIPPETS,
        ],
    )
    mods = source.get_all_mods()

    assert mods["bubb_revert_pathfinding"]["name"] == "Revert EE Pathfinding"
    assert mods["bubb_fix_crash"]["name"] == "IE Snippets"


def test_maintained_entry_names_a_mod_of_a_collection_rather_than_an_embedded_one(
    tmp_path: Path,
) -> None:
    source = cached_lcc(
        tmp_path,
        [
            lcc_entry(1, "Old pathfinding", "bubb_revert_pathfinding", ["embed"]),
            IE_SNIPPETS,
            lcc_entry(2, "Revert EE Pathfinding", "bubb_revert_pathfinding", ["stable"]),
        ],
    )

    assert source.get_all_mods()["bubb_revert_pathfinding"]["name"] == "Revert EE Pathfinding"


def test_mod_of_a_collection_takes_the_local_names_of_its_embedded_entry(
    tmp_path: Path,
) -> None:
    pathfinding = lcc_entry(1373, "Revert EE Pathfinding", "bubb_revert_pathfinding", ["embed"])
    language_files = {
        "mods.json": [pathfinding, IE_SNIPPETS],
        "mods_fr.json": [
            {"id": 1373, "local_name": "Recherche de chemin d'origine"},
            {"id": 1525, "local_name": "Extraits IE"},
        ],
        "mods_en.json": [],
        "mods_cn.json": [],
    }
    for filename, entries in language_files.items():
        (tmp_path / filename).write_text(json.dumps(entries), encoding="utf-8")
    source = LCCSource(tmp_path)
    assert source.fetch_all()

    assert source.get_all_mods()["bubb_revert_pathfinding"]["local_names"] == {
        "fr_FR": "Recherche de chemin d'origine"
    }


# ========================================
# LOCAL NAMES
# ========================================


def test_local_names_come_from_the_language_files(tmp_path: Path) -> None:
    stalker = {**lcc_entry(1939, "Stealth Walker", "stalker", ["stable"]), "description": "FR"}
    language_files = {
        "mods.json": [stalker],
        "mods_fr.json": [{"id": 1939, "local_name": "Le Rôdeur"}],
        "mods_en.json": [{"id": 1939, "description": "EN"}],
        "mods_cn.json": [{"id": 1939, "description": "CN", "local_name": "潜行者"}],
    }
    for filename, entries in language_files.items():
        (tmp_path / filename).write_text(json.dumps(entries), encoding="utf-8")
    source = LCCSource(tmp_path)
    assert source.fetch_all()

    mod = source.get_all_mods()["stalker"]

    assert mod["name"] == "Stealth Walker"
    assert mod["local_names"] == {"fr_FR": "Le Rôdeur", "zh_CN": "潜行者"}
    # French descriptions stay in the default file, not repeated in mods_fr.json
    assert mod["descriptions"] == {"fr_FR": "FR", "en_US": "EN", "zh_CN": "CN"}


def test_languages_are_listed_as_definition_codes_unknown_ones_ignored(
    tmp_path: Path,
) -> None:
    ina = {**lcc_entry(546, "Ina", "Ina", ["stable"]), "languages": ["en", "ru", "kr", "xx"]}
    source = cached_lcc(tmp_path, [ina])

    assert source.find_by_tp2("ina")["languages"] == ["en_US", "ru_RU", "ko_KR"]


def test_mod_reference_shows_the_local_name_of_the_description_language(
    tmp_path: Path,
) -> None:
    kits = lcc_entry(1987, "Kits Rework", "kits", ["stable"])
    walker = {
        **lcc_entry(1939, "Stealth Walker", "stalker", ["stable"]),
        "description": "Needs [[1987]]",
    }
    language_files = {
        "mods.json": [kits, walker],
        "mods_fr.json": [],
        "mods_en.json": [{"id": 1939, "description": "Needs [[1987]]"}],
        "mods_cn.json": [
            {"id": 1939, "description": "需要 [[1987]]"},
            {"id": 1987, "local_name": "QC宗派集合"},
        ],
    }
    for filename, entries in language_files.items():
        (tmp_path / filename).write_text(json.dumps(entries), encoding="utf-8")
    source = LCCSource(tmp_path)
    assert source.fetch_all()

    descriptions = source.get_all_mods()["stalker"]["descriptions"]

    assert descriptions["zh_CN"] == "需要 QC宗派集合"
    assert descriptions["en_US"] == "Needs Kits Rework"


# ========================================
# NON-WEIDU MODS
# ========================================


def test_entry_without_tp2_is_a_non_weidu_mod(tmp_path: Path) -> None:
    source = cached_lcc(tmp_path, [lcc_entry(113, "BG1 Voices", "non-weidu", ["stable"])])

    mod = source.get_all_mods()["bws-nwd-113"]

    assert (mod["tp2"], mod["weidu"]) == ("", False)


# ----------------------------------------------------------------------
# Refresh of the cache
# ----------------------------------------------------------------------


class RecordingDownloads:
    """Answers the downloads of an LCC source with fixed entries, or with a failure."""

    def __init__(self, entries: list[dict] | None) -> None:
        self.entries = entries
        self.urls: list[str] = []

    def __call__(self, url: str) -> list[dict] | None:
        self.urls.append(url)
        return self.entries


def write_cache(cache_dir: Path, entries: list[dict], age: timedelta) -> None:
    """Write every LCC file in the cache, as written `age` ago."""
    written_at = (datetime.now() - age).timestamp()
    for filename in set(LCCSource.FILES.values()):
        path = cache_dir / filename
        path.write_text(json.dumps(entries), encoding="utf-8")
        os.utime(path, (written_at, written_at))


CACHED = [lcc_entry(1, "Cached", "cached", ["stable"])]
DOWNLOADED = [lcc_entry(1, "Downloaded", "downloaded", ["stable"])]


def test_cache_younger_than_the_interval_is_read_without_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_cache(tmp_path, CACHED, timedelta(hours=1))
    downloads = RecordingDownloads(DOWNLOADED)
    source = LCCSource(tmp_path, refresh_interval=timedelta(hours=24))
    monkeypatch.setattr(source, "_download_json", downloads)

    assert source.fetch_all()

    assert downloads.urls == []
    assert set(source.get_all_mods()) == {"cached"}


def test_stale_cache_is_downloaded_again_and_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_cache(tmp_path, CACHED, timedelta(hours=25))
    source = LCCSource(tmp_path, refresh_interval=timedelta(hours=24))
    monkeypatch.setattr(source, "_download_json", RecordingDownloads(DOWNLOADED))

    assert source.fetch_all()

    assert set(source.get_all_mods()) == {"downloaded"}
    cached = json.loads((tmp_path / LCCSource.FILES["default"]).read_text(encoding="utf-8"))
    assert cached == DOWNLOADED


def test_stale_cache_still_serves_when_the_download_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_cache(tmp_path, CACHED, timedelta(hours=25))
    source = LCCSource(tmp_path, refresh_interval=timedelta(hours=24))
    monkeypatch.setattr(source, "_download_json", RecordingDownloads(None))

    assert source.fetch_all()

    assert set(source.get_all_mods()) == {"cached"}


def test_failed_download_without_cache_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = LCCSource(tmp_path)
    monkeypatch.setattr(source, "_download_json", RecordingDownloads(None))

    assert not source.fetch_all()


def test_each_file_is_announced_as_downloaded_or_read_from_the_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_cache(tmp_path, CACHED, timedelta(hours=1))
    stale_file = tmp_path / LCCSource.FILES["fr"]
    stale_time = (datetime.now() - timedelta(hours=25)).timestamp()
    os.utime(stale_file, (stale_time, stale_time))
    source = LCCSource(tmp_path, refresh_interval=timedelta(hours=24))
    monkeypatch.setattr(source, "_download_json", RecordingDownloads(DOWNLOADED))
    announced: list[tuple[bool, int, int]] = []

    assert source.fetch_all(lambda *file: announced.append(file))

    total = len(LCCSource.FILES)
    assert announced == [
        (lang == "fr", index, total) for index, lang in enumerate(LCCSource.FILES)
    ]
