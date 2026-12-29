"""L8: field contract of the mod_sync definition merger."""

import json

import pytest

from constants import BASE_CATALOGUE_DIR
from core.mod_definition.DefinitionMerger import (
    BG1_SIDE_MODS,
    PRE_EET_MODS,
    DefinitionMerger,
)


def merge(existing: dict | None, tp2_name: str = "demo", **sources: dict) -> dict:
    merger = DefinitionMerger(tp2_name)
    for name, data in sources.items():
        merger.add_source(name, data)
    return merger.merge(existing)


STORED = {
    "name": "Stored name",
    "safe": 2,
    "games": ["bg2ee"],
    "categories": ["quest"],
    "authors": ["Stored author"],
    "links": {"homepage": "https://example.org/stored"},
    "translations": {"en_US": {"description": "Stored text", "components": {"0": "Main"}}},
}


@pytest.mark.parametrize("value", [0, False])
def test_zero_and_false_are_applied(value: int | bool) -> None:
    assert merge(STORED, lcc={"safe": value})["safe"] is value


@pytest.mark.parametrize(
    ("field", "empty_value"),
    [
        ("name", None),
        ("name", ""),
        ("safe", None),
        ("games", []),
        ("categories", []),
        ("authors", []),
    ],
)
def test_null_or_empty_source_value_keeps_stored_value(field: str, empty_value: object) -> None:
    assert merge(STORED, lcc={field: empty_value})[field] == STORED[field]


def test_lcc_changes_replace_stored_metadata() -> None:
    lcc = {
        "name": "New name",
        "safe": 1,
        "games": ["bg2ee", "eet"],
        "categories": ["npc"],
        "authors": ["New author"],
        "descriptions": {"en_US": "New text", "fr_FR": "Nouveau texte"},
    }

    merged = merge(STORED, lcc=lcc)

    assert {
        field: merged[field] for field in ("name", "safe", "games", "categories", "authors")
    } == {
        "name": "New name",
        "safe": 1,
        "games": ["bg2ee", "eet"],
        "categories": ["npc"],
        "authors": ["New author"],
    }
    assert merged["translations"] == {
        "en_US": {"description": "New text", "components": {"0": "Main"}},
        "fr_FR": {"description": "Nouveau texte"},
    }


def test_empty_lcc_description_keeps_stored_text() -> None:
    merged = merge(STORED, lcc={"name": "Demo", "descriptions": {"en_US": ""}})

    assert merged["translations"]["en_US"]["description"] == "Stored text"


def test_empty_source_links_do_not_overwrite_stored_links() -> None:
    merged = merge({**STORED, "links": {}}, lcc={"links": {"forums": [], "homepage": ""}})

    assert merged["links"] == {}


def test_stored_links_without_homepage_gain_the_lcc_one_out_of_their_forums() -> None:
    nexus = "https://www.nexusmods.com/baldursgate2ee/mods/47"
    forum = "https://forums.beamdog.com/discussion/32192/"
    stored = {**STORED, "links": {"forums": [forum, f"{nexus}/"]}}

    merged = merge(stored, lcc={"links": {"homepage": nexus, "forums": [forum]}})

    assert merged["links"] == {"homepage": nexus, "forums": [forum]}


def test_stored_forums_emptied_by_the_homepage_are_dropped() -> None:
    nexus = "https://www.nexusmods.com/baldursgate2ee/mods/47"

    merged = merge({**STORED, "links": {"forums": [nexus]}}, lcc={"links": {"homepage": nexus}})

    assert merged["links"] == {"homepage": nexus}


def test_stored_homepage_and_forums_are_never_replaced() -> None:
    stored = {
        **STORED,
        "links": {
            "homepage": "https://example.org/stored",
            "forums": ["https://example.org/f"],
        },
    }

    merged = merge(
        stored,
        lcc={
            "links": {
                "homepage": "https://example.org/lcc",
                "forums": ["https://example.org/g"],
            }
        },
    )

    assert merged["links"] == stored["links"]


def test_merge_leaves_sources_and_existing_definition_intact() -> None:
    lcc = {"games": ["bg2ee", "bgee"], "authors": ["Author"]}
    tp2 = {"components": {"0": {"type": "std", "games": ["bgee"]}}}
    existing = {"games": ["bgee"], "components": {"0": {"type": "std"}}}

    merged = merge(existing, lcc=lcc, tp2=tp2)
    merged["authors"].append("Other")

    assert merged["games"] == ["bg2ee", "bgee", "sod"]
    assert merged["components"]["0"]["games"] == ["bgee", "sod"]
    assert lcc == {"games": ["bg2ee", "bgee"], "authors": ["Author"]}
    assert tp2 == {"components": {"0": {"type": "std", "games": ["bgee"]}}}
    assert existing == {"games": ["bgee"], "components": {"0": {"type": "std"}}}


def test_component_games_matching_the_mod_games_are_not_written() -> None:
    tp2 = {
        "components": {
            "0": {"type": "std", "games": ["bgee", "bg2ee"]},
            "1": {"type": "std", "games": ["bg2ee"]},
            "2": {"type": "std", "games": ["bg2ee", "eet", "bgee", "sod"]},
        }
    }
    existing = {
        "games": ["bg2ee", "bgee", "eet", "sod"],
        "components": {"0": {"type": "std"}, "1": {"type": "std"}},
    }

    merged = merge(existing, tp2=tp2)

    assert merged["components"] == {
        "0": {"type": "std", "games": ["bg2ee", "bgee", "sod"]},
        "1": {"type": "std", "games": ["bg2ee"]},
        "2": {"type": "std"},
    }


@pytest.mark.parametrize(
    ("tp2_name", "eet"),
    [("demo", []), ("eefixpack", ["eet"])],
    ids=["installed on EET", "installed before EET"],
)
def test_components_get_eet_only_when_installed_before_it(
    tp2_name: str, eet: list[str]
) -> None:
    tp2 = {
        "components": {
            "0": {"type": "std", "games": ["bg2ee"]},
            "1": {"type": "std", "games": ["bgee"]},
        }
    }

    merged = merge({"games": ["bg2ee", "bgee", "eet"], "components": {}}, tp2_name, tp2=tp2)

    assert merged["components"] == {
        "0": {"type": "std", "games": ["bg2ee", *eet]},
        "1": {"type": "std", "games": ["bgee", *eet, "sod"]},
    }


@pytest.mark.parametrize(
    ("tp2_name", "eet"),
    [("bg1ub", []), ("garrick-tt", ["eet"]), ("demo", ["eet"])],
    ids=["installed on BGEE only", "installed before or on EET", "installed on EET"],
)
def test_component_refusing_bgee_supports_eet_unless_only_installed_on_the_bg1_side(
    tp2_name: str, eet: list[str]
) -> None:
    tp2 = {
        "components": {
            "0": {"type": "std", "games": ["bg", "bgt", "eet", "tutu"]},
            "1": {"type": "std", "games": ["bgee", "eet"]},
        }
    }
    mod_games = ["bg", "bgee", "bgt", "eet", "sod", "tutu"]

    merged = merge({"games": mod_games, "components": {}}, tp2_name, tp2=tp2)

    assert merged["components"] == {
        "0": {"type": "std", "games": ["bg", "bgt", *eet, "tutu"]},
        "1": {"type": "std", "games": ["bgee", "eet", "sod"]},
    }


def test_bg1_side_mods_are_those_blocked_once_eet_is_installed() -> None:
    game = json.loads((BASE_CATALOGUE_DIR / "games" / "eet.json").read_text(encoding="utf-8"))
    bg2ee_sequence = next(
        sequence for sequence in game["sequences"] if sequence["game"] == "bg2ee"
    )

    assert {mod.lower() for mod in bg2ee_sequence["blocked_mods"]} == BG1_SIDE_MODS
    assert BG1_SIDE_MODS <= PRE_EET_MODS


def test_redundant_or_empty_games_of_stored_components_are_removed_without_tp2() -> None:
    existing = {
        "games": ["bg2ee"],
        "components": {
            "0": {"type": "std", "games": ["bg2ee"]},
            "sub": {"type": "sub", "games": []},
            "1": {"type": "std", "games": ["bgee"]},
        },
    }

    merged = merge(existing, lcc={"name": "Demo"})

    assert merged["components"] == {
        "0": {"type": "std"},
        "sub": {"type": "sub"},
        "1": {"type": "std", "games": ["bgee"]},
    }


def test_incomplete_definition_is_completed_without_losing_stored_values() -> None:
    existing = {
        "name": "Stored name",
        "safe": 0,
        "games": None,
        "translations": {"en_US": None},
        "components": {"5": None},
    }
    tp2 = {
        "version": "2",
        "components": {"0": {"type": "std", "games": None}, "5": {"type": "std"}},
        "component_translations": {"en_US": {"0": "Main", "5": "Extra"}},
    }

    merged = merge(existing, lcc={"games": ["bg2ee"]}, tp2=tp2)

    assert merged["name"] == "Stored name"
    assert merged["safe"] == 0
    assert merged["version"] == "2"
    assert merged["games"] == ["bg2ee"]
    assert merged["components"] == {"0": {"type": "std"}, "5": {"type": "std"}}
    assert merged["translations"] == {"en_US": {"components": {"0": "Main", "5": "Extra"}}}
    assert merged["links"] == {}
    assert merged["files"] == []


def component_merge(existing: dict, tp2: dict) -> tuple[dict, DefinitionMerger]:
    merger = DefinitionMerger("demo")
    merger.add_source("tp2", tp2)
    return merger.merge(existing), merger


MUC_DEFINITION = {
    "components": {
        "0": {"type": "std"},
        "choice_0": {"type": "muc", "components": ["1", "2"]},
    },
    "translations": {
        "en_US": {
            "components": {
                "0": "Old main",
                "choice_0": "Pick a portrait style",
                "1": "Old A",
                "2": "B",
            }
        }
    },
}


def test_muc_group_label_is_kept_while_other_labels_follow_tp2() -> None:
    tp2 = {
        "components": {
            "0": {"type": "std"},
            "choice_0": {"type": "muc", "components": ["1", "2"]},
        },
        "component_translations": {
            "en_US": {"0": "New main", "choice_0": "Portraits", "1": "New A", "2": "B"}
        },
    }

    merged, merger = component_merge(MUC_DEFINITION, tp2)

    assert merged["translations"]["en_US"]["components"] == {
        "0": "New main",
        "choice_0": "Pick a portrait style",
        "1": "New A",
        "2": "B",
    }
    assert not merger.component_changes


def test_new_muc_group_takes_its_tp2_label() -> None:
    tp2 = {
        "components": {"choice_0": {"type": "muc", "components": ["1"]}},
        "component_translations": {"en_US": {"choice_0": "Portraits", "1": "A"}},
    }

    merged, _ = component_merge({"components": {}}, tp2)

    assert merged["translations"]["en_US"]["components"] == {"choice_0": "Portraits", "1": "A"}


def test_sub_prompt_labels_survive_tp2_labels() -> None:
    existing = {
        "components": {
            "0": {"type": "sub", "prompts": {"1": {"options": ["0", "1"]}}},
            "5": {"type": "std"},
        },
        "translations": {
            "fr_FR": {
                "components": {
                    "0": "Ancien",
                    "0.1": "Question",
                    "0.1.0": "Non",
                    "0.1.1": "Oui",
                    "5": "Autre",
                }
            }
        },
    }
    tp2 = {
        "components": {"0": {"type": "std"}, "5": {"type": "std"}},
        "component_translations": {"fr_FR": {"0": "Nouveau", "5": "Autre"}},
    }

    merged, merger = component_merge(existing, tp2)

    assert merged["components"]["0"]["type"] == "sub"
    assert list(merged["translations"]["fr_FR"]["components"].items()) == [
        ("0", "Nouveau"),
        ("0.1", "Question"),
        ("0.1.0", "Non"),
        ("0.1.1", "Oui"),
        ("5", "Autre"),
    ]
    assert not merger.component_changes


def test_added_removed_components_and_kept_subs_are_reported() -> None:
    existing = {
        "components": {
            "0": {"type": "std"},
            "3": {"type": "std"},
            "9": {"type": "sub", "prompts": {}},
            "choice_0": {"type": "muc", "components": ["10", "11"]},
        },
        "translations": {
            "en_US": {"components": {"3": "Removed", "9": "Manual SUB", "9.1": "Prompt"}}
        },
    }
    tp2 = {
        "components": {
            "choice_0": {"type": "muc", "components": ["4"]},
            "0": {"type": "std"},
            "choice_1": {"type": "muc", "components": ["10", "11"]},
        },
        "component_translations": {"en_US": {"choice_0": "New group", "4": "New", "0": "Main"}},
    }

    merged, merger = component_merge(existing, tp2)

    assert merger.component_changes.added == ("4",)
    assert merger.component_changes.removed == ("3",)
    assert merger.component_changes.kept_subs == ("9",)
    assert "9" in merged["components"]
    assert merged["translations"]["en_US"]["components"] == {
        "choice_0": "New group",
        "4": "New",
        "0": "Main",
        "9": "Manual SUB",
        "9.1": "Prompt",
    }


STORED_FILES = [
    {
        "filename": "lin-demo-v1.zip",
        "size": 1,
        "sha256": "lin-hash",
        "download": "https://x/v1/lin.zip",
        "platforms": ["linux"],
    },
    {
        "filename": "win-demo-v1.zip",
        "size": 1,
        "sha256": "win-hash",
        "download": "https://x/v1/win.zip",
        "platforms": ["windows"],
    },
]


def test_archive_files_replace_stored_files() -> None:
    archive_files = [STORED_FILES[0], {**STORED_FILES[1], "size": 2, "sha256": "new-win-hash"}]

    assert (
        merge({"files": STORED_FILES}, archive={"files": archive_files})["files"]
        == archive_files
    )


def test_stored_files_are_kept_without_archive_source() -> None:
    assert merge({"files": STORED_FILES}, lcc={"name": "Demo"})["files"] == STORED_FILES


def test_provided_mod_gets_no_files() -> None:
    assert "files" not in merge({"provided_by": "pack"}, lcc={"name": "Demo"})


# ========================================
# ARCHIVE FINGERPRINT VERSION
# ========================================

ARCHIVE_FILES = [
    {
        "filename": "demo.rar",
        "size": 1,
        "sha256": "98E637FF06032BF9",
        "download": "https://x/demo.rar",
    }
]


def test_unversioned_mod_is_versioned_by_its_archive_fingerprint() -> None:
    assert (
        merge({"version": None}, archive={"files": ARCHIVE_FILES})["version"] == "sha-98e637f"
    )


def test_source_version_prevails_over_the_archive_fingerprint() -> None:
    merged = merge(
        {"version": "sha-0000000"}, archive={"files": ARCHIVE_FILES}, tp2={"version": "v2"}
    )

    assert merged["version"] == "v2"


def test_hand_written_version_is_kept_when_no_source_versions_the_mod() -> None:
    assert merge({"version": "1.4"}, archive={"files": ARCHIVE_FILES})["version"] == "1.4"


def test_stored_fingerprint_follows_a_republished_archive() -> None:
    assert (
        merge({"version": "sha-0000000"}, archive={"files": ARCHIVE_FILES})["version"]
        == "sha-98e637f"
    )


def test_mod_without_hashed_archive_stays_unversioned() -> None:
    assert merge({"provided_by": "pack"}, lcc={"name": "Demo"}).get("version") is None


# ========================================
# LOCAL NAMES
# ========================================


def test_lcc_local_names_are_written_unless_equal_to_the_mod_name() -> None:
    merged = merge(
        STORED,
        lcc={"name": "Stored name", "local_names": {"zh_CN": "名字", "fr_FR": "Stored name"}},
    )

    assert merged["translations"]["zh_CN"] == {"name": "名字"}
    assert "fr_FR" not in merged["translations"]


def test_local_name_lcc_no_longer_provides_is_removed_with_its_empty_entry() -> None:
    stored = {
        **STORED,
        "translations": {
            "en_US": {"name": "Old name", "description": "Stored text"},
            "zh_CN": {"name": "旧名字"},
        },
    }

    merged = merge(stored, lcc={"name": "Demo", "local_names": {}})

    assert merged["translations"] == {"en_US": {"description": "Stored text"}}


def test_changed_local_name_keeps_its_place_in_the_definition() -> None:
    stored = {
        **STORED,
        "translations": {"zh_CN": {"name": "旧名字", "description": "描述"}},
    }

    merged = merge(stored, lcc={"name": "Demo", "local_names": {"zh_CN": "新名字"}})

    assert list(merged["translations"]["zh_CN"].items()) == [
        ("name", "新名字"),
        ("description", "描述"),
    ]


def test_local_names_are_kept_without_lcc_source() -> None:
    stored = {**STORED, "translations": {"zh_CN": {"name": "名字"}}}

    assert merge(stored, tp2={})["translations"] == {"zh_CN": {"name": "名字"}}


def test_non_weidu_mod_gets_the_component_and_language_of_its_generated_tp2() -> None:
    merged = merge(None, lcc={"name": "BG1 Voices", "tp2": "", "weidu": False})

    assert merged["weidu"] is False
    assert merged["components"] == {"0": {"type": "std"}}
    assert merged["languages"] == {"all": 0}
    assert merged["translations"]["en_US"]["components"] == {"0": "BG1 Voices"}


def test_non_weidu_component_label_follows_the_mod_name() -> None:
    stored = merge(None, lcc={"name": "Old name", "weidu": False})

    merged = merge(stored, lcc={"name": "New name", "weidu": False})

    assert merged["translations"]["en_US"]["components"] == {"0": "New name"}


def test_non_weidu_components_declared_by_hand_keep_their_labels() -> None:
    stored = merge(None, lcc={"name": "Pack", "weidu": False})
    stored["components"] = {
        "0": {"type": "std", "copy": [{"from": "override", "to": "override"}]},
        "1": {"type": "std", "copy": [{"from": "HD", "to": "portraits"}]},
    }
    stored["translations"]["en_US"]["components"] = {"0": "Items", "1": "HD portraits"}

    merged = merge(stored, lcc={"name": "Renamed pack", "weidu": False})

    assert merged["components"] == stored["components"]
    assert merged["translations"]["en_US"]["components"] == {"0": "Items", "1": "HD portraits"}


def test_weidu_mod_is_not_marked() -> None:
    assert "weidu" not in merge(STORED, lcc={"name": "Mod"})


def test_tp2_without_language_is_offered_in_the_languages_lcc_lists() -> None:
    stored = {**STORED, "languages": {"all": 0}}

    merged = merge(stored, lcc={"languages": ["en_US", "ru_RU"]}, tp2={"languages": {"all": 0}})

    assert merged["languages"] == {"en_US": 0, "ru_RU": 0}


def test_tp2_without_language_nor_lcc_language_is_offered_in_any_language() -> None:
    merged = merge(None, lcc={"languages": []}, tp2={"languages": {"all": 0}})

    assert merged["languages"] == {"all": 0}


def test_tp2_languages_prevail_over_lcc_ones_and_keep_the_manual_all() -> None:
    stored = {**STORED, "languages": {"en_US": 0, "all": 0}}

    merged = merge(
        stored, lcc={"languages": ["ru_RU"]}, tp2={"languages": {"en_US": 0, "fr_FR": 1}}
    )

    assert merged["languages"] == {"en_US": 0, "fr_FR": 1, "all": 0}


def test_lcc_languages_alone_leave_the_stored_languages_intact() -> None:
    stored = {**STORED, "languages": {"all": 0}}

    assert merge(stored, lcc={"languages": ["en_US"]})["languages"] == {"all": 0}
