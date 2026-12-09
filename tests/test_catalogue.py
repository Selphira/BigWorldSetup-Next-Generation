"""Publication gate scenarios using a disposable catalogue."""

import json
from pathlib import Path
import sys

import pytest

from tests.conftest import write_json
from validation.catalogue import ROOT, main, validate_catalogue


def test_valid_catalogue(small_catalogue: tuple[Path, Path]) -> None:
    report = validate_catalogue(*small_catalogue)
    assert report.valid, report.diagnostics
    assert report.counts == {"mods": 1, "games": 1, "rules": 3}


@pytest.mark.parametrize(
    "version",
    [
        "1.5",
        "v1.5 beta-2",
        "master@9099555",
        "commit@9099555",
        "1.5 (master@9099555)",
        "1.5 (commit@9099555)",
        "1.5 (feature/portrait-updates@9099555)",
        f"1.5 (master@{'a' * 40})",
    ],
)
def test_github_versions_pass_catalogue_validation(
    small_catalogue: tuple[Path, Path],
    version: str,
) -> None:
    path = small_catalogue[0] / "mods" / "demo.json"
    definition = json.loads(path.read_text(encoding="utf-8"))
    write_json(path, {**definition, "version": version})

    report = validate_catalogue(*small_catalogue)

    assert report.valid, report.diagnostics


@pytest.mark.parametrize(
    "version",
    [
        "",
        "1.5 (master@9099555",
        "1.5 master@9099555)",
        "1.5 (@9099555)",
        "1.5 (master@xyz1234)",
        "master@123456",
        f"master@{'a' * 41}",
        "1.5 (feature branch@9099555)",
    ],
)
def test_malformed_github_versions_block_publication(
    small_catalogue: tuple[Path, Path],
    version: str,
) -> None:
    path = small_catalogue[0] / "mods" / "demo.json"
    definition = json.loads(path.read_text(encoding="utf-8"))
    write_json(path, {**definition, "version": version})

    report = validate_catalogue(*small_catalogue)

    assert any(
        item.code == "schema" and item.location == "version" for item in report.diagnostics
    )


def test_added_invalid_file_blocks_publication(small_catalogue: tuple[Path, Path]) -> None:
    data, _ = small_catalogue
    write_json(data / "mods" / "added.json", {"name": "Incomplete"})
    report = validate_catalogue(*small_catalogue)
    assert not report.valid
    assert any(
        item.file == "mods/added.json" and item.code == "schema" for item in report.diagnostics
    )


@pytest.mark.parametrize(
    "rule,code",
    [
        ("demo(0):demo(99)", "missing_component"),
        ("demo(0):demo(0)&absent(0)|demo(-)", "rule"),
    ],
    ids=["component missing from a known mod", "malformed rule"],
)
def test_broken_rule_blocks_publication(
    small_catalogue: tuple[Path, Path],
    rule: str,
    code: str,
) -> None:
    data, _ = small_catalogue
    write_json(data / "rules" / "dependencies.json", {"rules": [{"rule": rule}]})
    assert any(item.code == code for item in validate_catalogue(*small_catalogue).diagnostics)


def test_rule_waiting_for_an_uncatalogued_mod_is_a_dormant_notice(
    small_catalogue: tuple[Path, Path],
) -> None:
    data, _ = small_catalogue
    write_json(data / "rules" / "dependencies.json", {"rules": [{"rule": "demo(0):absent(0)"}]})

    report = validate_catalogue(*small_catalogue)

    assert report.valid, report.diagnostics
    assert ("rules/dependencies.json", "rules/0", "dormant_rule", "absent:0") in [
        (item.file, item.location, item.code, item.message) for item in report.notices
    ]


def test_dormant_rule_still_checks_components_of_known_mods(
    small_catalogue: tuple[Path, Path],
) -> None:
    data, _ = small_catalogue
    write_json(
        data / "rules" / "dependencies.json", {"rules": [{"rule": "absent(0):demo(99)"}]}
    )

    report = validate_catalogue(*small_catalogue)

    assert [item.code for item in report.diagnostics] == ["missing_component"]


def test_deleted_mod_invalidates_existing_order(small_catalogue: tuple[Path, Path]) -> None:
    data, _ = small_catalogue
    (data / "mods" / "demo.json").unlink()
    assert any(
        item.code == "missing_mod" for item in validate_catalogue(*small_catalogue).diagnostics
    )


def test_schema_change_revalidates_unchanged_files(small_catalogue: tuple[Path, Path]) -> None:
    _, schemas = small_catalogue
    path = schemas / "mod-definition.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    schema["required"].append("new_required_field")
    write_json(path, schema)
    assert any(
        item.code == "schema" for item in validate_catalogue(*small_catalogue).diagnostics
    )


def test_empty_catalogue_fails(tmp_path: Path) -> None:
    assert not validate_catalogue(tmp_path, ROOT / "validation" / "schemas").valid


def test_missing_rule_file_fails(small_catalogue: tuple[Path, Path]) -> None:
    data, _ = small_catalogue
    (data / "rules" / "order.json").unlink()
    assert any(
        item.code == "missing" for item in validate_catalogue(*small_catalogue).diagnostics
    )


def test_duplicate_order_fails(small_catalogue: tuple[Path, Path]) -> None:
    data, _ = small_catalogue
    path = data / "games" / "eet.json"
    game = json.loads(path.read_text(encoding="utf-8"))
    game["sequences"][0]["order"].append("demo:0")
    write_json(path, game)
    assert any(
        item.code == "duplicate_order"
        for item in validate_catalogue(*small_catalogue).diagnostics
    )


def test_malformed_json_fails(small_catalogue: tuple[Path, Path]) -> None:
    data, _ = small_catalogue
    (data / "mods" / "demo.json").write_text("{", encoding="utf-8")
    assert any(item.code == "load" for item in validate_catalogue(*small_catalogue).diagnostics)


def test_report_is_deterministic(small_catalogue: tuple[Path, Path]) -> None:
    assert (
        validate_catalogue(*small_catalogue).to_dict()
        == validate_catalogue(*small_catalogue).to_dict()
    )


@pytest.mark.parametrize("valid", [True, False])
def test_cli_exit_code_and_report(
    small_catalogue: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    valid: bool,
) -> None:
    data, schemas = small_catalogue
    if not valid:
        write_json(data / "mods" / "invalid.json", {})
    output = data.parent / "report.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "catalogue",
            "--data-dir",
            str(data),
            "--schemas-dir",
            str(schemas),
            "--report",
            str(output),
        ],
    )
    assert main() == (0 if valid else 1)
    assert json.loads(output.read_text(encoding="utf-8"))["valid"] is valid


def mod_document(**fields: object) -> dict[str, object]:
    return {
        "name": "Bundled",
        "version": "1",
        "tp2": "bundled",
        "games": ["eet"],
        "categories": ["npc"],
        "components": {"0": {"type": "std"}},
        "translations": {"en_US": {"description": "Fixture", "components": {"0": "B"}}},
        "links": {},
        "authors": ["Test"],
        "safe": 2,
        **fields,
    }


PACK_FILES = [{"filename": "pack.zip", "size": 1, "download": "https://example.invalid/p.zip"}]


@pytest.mark.parametrize(
    "bundled,pack,code",
    [
        ({"provided_by": "absent"}, None, "missing_mod"),
        ({"provided_by": "pack"}, {}, "provider_without_archive"),
        ({"provided_by": "pack"}, {"provided_by": "demo"}, "provider_without_archive"),
        ({"provided_by": "pack", "files": PACK_FILES}, {"files": PACK_FILES}, "schema"),
    ],
)
def test_invalid_archive_provider_blocks_publication(
    small_catalogue: tuple[Path, Path],
    bundled: dict[str, object],
    pack: dict[str, object] | None,
    code: str,
) -> None:
    data, _ = small_catalogue
    write_json(data / "mods" / "bundled.json", mod_document(**bundled))
    if pack is not None:
        write_json(data / "mods" / "pack.json", mod_document(tp2="pack", **pack))

    report = validate_catalogue(*small_catalogue)

    assert any(
        item.file == "mods/bundled.json" and item.code == code for item in report.diagnostics
    ), report.diagnostics


SPACED_TP2 = "discard armor & book casting"


@pytest.mark.parametrize(
    "rule,valid",
    [
        (f'"{SPACED_TP2}"(0):demo(0)', True),
        (f"{SPACED_TP2}(0):demo(0)", False),
    ],
    ids=["quoted name", "unquoted ampersand"],
)
def test_tp2_with_spaces_and_symbols_passes_catalogue_validation(
    small_catalogue: tuple[Path, Path], rule: str, valid: bool
) -> None:
    data, _ = small_catalogue
    write_json(data / "mods" / f"{SPACED_TP2}.json", mod_document(tp2=SPACED_TP2))
    game = json.loads((data / "games" / "eet.json").read_text(encoding="utf-8"))
    game["sequences"][0]["order"].append(f"{SPACED_TP2}:0")
    write_json(data / "games" / "eet.json", game)
    write_json(data / "rules" / "order.json", {"rules": [{"rule": rule, "direction": "after"}]})

    report = validate_catalogue(*small_catalogue)

    assert report.valid is valid, report.diagnostics


@pytest.mark.parametrize(
    "components,empty_categories",
    [
        ({"0": {"type": "std", "category": "portrait"}}, ["npc", "quest"]),
        (
            {
                "0": {"type": "std", "category": "portrait"},
                "1": {"type": "std", "category": "npc"},
            },
            ["quest"],
        ),
        ({"0": {"type": "std", "category": "portrait"}, "1": {"type": "std"}}, []),
    ],
    ids=[
        "every component moved elsewhere",
        "one declared category left empty",
        "component inheriting the mod categories",
    ],
)
def test_declared_category_without_component_is_a_notice(
    small_catalogue: tuple[Path, Path],
    components: dict[str, object],
    empty_categories: list[str],
) -> None:
    data, _ = small_catalogue
    translations = {
        "en_US": {"description": "Fixture", "components": dict.fromkeys(components, "B")}
    }
    write_json(
        data / "mods" / "bundled.json",
        mod_document(
            categories=["npc", "quest"],
            components=components,
            translations=translations,
            files=PACK_FILES,
        ),
    )

    report = validate_catalogue(*small_catalogue)

    assert report.valid, report.diagnostics
    assert [
        item.message
        for item in report.notices
        if item.file == "mods/bundled.json" and item.code == "empty_category"
    ] == empty_categories


def test_provided_and_manual_archives_are_valid(small_catalogue: tuple[Path, Path]) -> None:
    data, _ = small_catalogue
    write_json(data / "mods" / "pack.json", mod_document(tp2="pack", files=PACK_FILES))
    write_json(data / "mods" / "bundled.json", mod_document(provided_by="Pack"))

    report = validate_catalogue(*small_catalogue)

    assert report.valid, report.diagnostics
    assert [(item.file, item.code) for item in report.notices] == [
        ("mods/demo.json", "manual_archive")
    ]


@pytest.mark.parametrize(
    "language,local_name,code",
    [
        ("zh_CN", "名字", None),
        ("xx_XX", "Name", "unsupported_language"),
        ("fr_FR", "Bundled", "redundant_local_name"),
    ],
)
def test_local_name_is_checked_against_language_and_mod_name(
    small_catalogue: tuple[Path, Path], language: str, local_name: str, code: str | None
) -> None:
    data, _ = small_catalogue
    translations = {
        "en_US": {"description": "Fixture", "components": {"0": "B"}},
        language: {"name": local_name},
    }
    write_json(
        data / "mods" / "bundled.json",
        mod_document(translations=translations, files=PACK_FILES),
    )

    report = validate_catalogue(*small_catalogue)

    assert [item.code for item in report.diagnostics] == ([code] if code else [])


@pytest.mark.parametrize("tp2,valid", [("", True), ("bundled", False)])
def test_non_weidu_mod_declares_no_tp2(
    small_catalogue: tuple[Path, Path], tp2: str, valid: bool
) -> None:
    data, _ = small_catalogue
    write_json(
        data / "mods" / "bundled.json", mod_document(tp2=tp2, weidu=False, files=PACK_FILES)
    )

    report = validate_catalogue(*small_catalogue)

    assert report.valid is valid, report.diagnostics


GEAR_RULES = [{"from": "Gear/override", "to": "override"}]


@pytest.mark.parametrize(
    "fields,codes",
    [
        ({"tp2": "", "weidu": False}, []),
        ({}, ["copy_on_weidu_mod"]),
        ({"tp2": "", "weidu": False, "to": "../game"}, ["schema"]),
        ({"tp2": "", "weidu": False, "to": "lang/en_US"}, []),
        ({"tp2": "", "weidu": False, "to": "lang"}, []),
        ({"tp2": "", "weidu": False, "to": "language"}, ["schema"]),
        ({"tp2": "", "weidu": False, "to": "lang/../game"}, ["schema"]),
        ({"tp2": "", "weidu": False, "to": ""}, []),
        ({"tp2": "", "weidu": False, "to": "lang/{language}/sounds"}, []),
        ({"tp2": "", "weidu": False, "other": {"type": "std"}}, ["missing_copy_rules"]),
    ],
)
def test_copy_rules_place_the_archive_of_each_component_of_a_non_weidu_mod(
    small_catalogue: tuple[Path, Path], fields: dict[str, object], codes: list[str]
) -> None:
    data, _ = small_catalogue
    rule = {**GEAR_RULES[0], **({"to": fields.pop("to")} if "to" in fields else {})}
    components: dict[str, object] = {"0": {"type": "std", "copy": [rule]}}
    if "other" in fields:
        components["1"] = fields.pop("other")
    write_json(
        data / "mods" / "bundled.json",
        mod_document(components=components, files=PACK_FILES, **fields),
    )

    report = validate_catalogue(*small_catalogue)

    assert [item.code for item in report.diagnostics] == codes


def test_copy_rules_of_a_muc_name_its_choices(small_catalogue: tuple[Path, Path]) -> None:
    data, _ = small_catalogue
    components = {
        "choice_0": {
            "type": "muc",
            "components": ["0", "1"],
            "copy": {"0": GEAR_RULES, "1": GEAR_RULES, "7": GEAR_RULES},
        }
    }
    write_json(
        data / "mods" / "bundled.json",
        mod_document(tp2="", weidu=False, components=components, files=PACK_FILES),
    )

    report = validate_catalogue(*small_catalogue)

    assert [(item.code, item.message) for item in report.diagnostics] == [
        ("missing_component", "bundled:7")
    ]
