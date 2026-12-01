"""L8: the LCC source chooses which entry describes each tp2."""

import json
from pathlib import Path

from util.mod_sync.sources.lcc_source import LCCSource


def lcc_entry(mod_id: int, name: str, tp2: str, status: list[str]) -> dict:
    return {"id": mod_id, "name": name, "tp2": tp2, "games": ["BG2EE"], "status": status}


def cached_lcc(cache_dir: Path, entries: list[dict]) -> LCCSource:
    """Return an LCC source reading the given entries from its cache, without network."""
    for filename in set(LCCSource.FILES.values()):
        (cache_dir / filename).write_text(json.dumps(entries), encoding="utf-8")

    source = LCCSource(cache_dir)
    assert source.fetch_all()
    return source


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

    assert set(source.get_all_mods()) == {"hidden_mod", "finished"}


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
