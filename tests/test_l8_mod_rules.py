"""L8 (B31): rules declared in mod definitions and the INI rules maintained by mod_sync."""

import json
from pathlib import Path

import pytest

from constants import INI_RULE_ORIGIN, ORDER_RULES, RULE_SECTIONS, TP2_RULE_ORIGIN
from core.ComponentReference import ComponentReference
from core.Mod import Mod
from core.mod_definition.DefinitionMerger import DefinitionMerger
from core.mod_definition.IniSource import IniData, IniSource
from core.RuleManager import RuleManager
from core.Rules import OrderDirection, Rule
from core.TranslationManager import UI_LANGUAGES
from tests.conftest import ModCatalogue, write_json
from validation.catalogue import validate_catalogue

MANUAL_RULE = {"rule": "demo(-):other(-)", "direction": "after"}
GUIDE_RULE = {
    "rule": "demo(0):demo(-)",
    "translations": {"en_US": "Guide text"},
    "origin": "infinity_insanity",
}


def _ini_rule(target: str, direction: str = "before") -> dict:
    return IniData(**{direction: [target]}).order_rules("demo")[0]


def _load_rules(tmp_path: Path, *definitions: dict, language: str = "en_US") -> RuleManager:
    """Rules of the rule files in tmp_path and of the mods the definitions describe."""
    catalogue = ModCatalogue([Mod({"links": {}, **definition}) for definition in definitions])
    rules = RuleManager(catalogue, tmp_path / "rules")
    assert rules.load_rules(language)
    return rules


def _sides(rules: list[Rule]) -> list[tuple[list[str], list[str]]]:
    return [
        ([str(ref) for ref in rule.sources], [str(ref) for ref in rule.targets])
        for rule in rules
    ]


# ========================================
# APPLICATION
# ========================================


def test_rules_of_mod_definitions_join_those_of_rule_files(tmp_path: Path) -> None:
    write_json(
        tmp_path / "rules" / "order.json",
        {"rules": [{"rule": "file(-):other(-)", "direction": "before"}]},
    )

    rules = _load_rules(
        tmp_path,
        {"id": "demo", "rules": {"order": [MANUAL_RULE]}},
        {"id": "plain", "name": "No rules"},
    )

    assert _sides(rules._order_rules) == [(["file:*"], ["other:*"]), (["demo:*"], ["other:*"])]
    assert [rule.order_direction for rule in rules._order_rules] == [
        OrderDirection.BEFORE,
        OrderDirection.AFTER,
    ]


def test_dependencies_and_incompatibilities_of_mod_definitions_are_loaded(
    tmp_path: Path,
) -> None:
    rules_section = {
        "dependencies": [{"rule": "demo(0):other(-)"}],
        "incompatibilities": [{"rule": "demo(1):other(2)"}],
    }

    rules = _load_rules(tmp_path, {"id": "demo", "rules": rules_section})

    assert _sides(rules._dependency_rules) == [(["demo:0"], ["other:*"])]
    assert _sides(rules._incompatibility_rules) == [
        (["demo:1"], ["other:2"]),
        (["other:2"], ["demo:1"]),
    ]


def test_component_testing_itself_loses_its_own_optional_dependency(tmp_path: Path) -> None:
    rules_section = {
        "dependencies": [
            {"rule": "demo(100):demo(100)", "optional": True},
            {"rule": "demo(0,3,114):demo(114)", "optional": True},
        ]
    }

    rules = _load_rules(tmp_path, {"id": "demo", "rules": rules_section})

    assert _sides(rules._dependency_rules) == [(["demo:0", "demo:3"], ["demo:114"])]


def test_dependency_naming_its_source_among_alternatives_is_met_by_it(tmp_path: Path) -> None:
    rules_section = {"dependencies": [{"rule": "demo(1,2):demo(1,10)"}]}

    rules = _load_rules(tmp_path, {"id": "demo", "rules": rules_section})

    assert _sides(rules._dependency_rules) == [(["demo:2"], ["demo:1", "demo:10"])]


def test_dependency_on_all_targets_keeps_the_others_for_its_source(tmp_path: Path) -> None:
    rules_section = {"dependencies": [{"rule": "demo(1):demo(1,2)", "mode": "all"}]}

    rules = _load_rules(tmp_path, {"id": "demo", "rules": rules_section})

    assert _sides(rules._dependency_rules) == [(["demo:1"], ["demo:2"])]


def test_component_is_never_incompatible_with_itself(tmp_path: Path) -> None:
    rules_section = {"incompatibilities": [{"rule": "demo(0,3):demo(0,5)"}]}
    first, third, fifth = (ComponentReference.from_string(f"demo:{key}") for key in (0, 3, 5))

    rules = _load_rules(tmp_path, {"id": "demo", "rules": rules_section})

    assert _sides(rules._incompatibility_rules) == [
        (["demo:3"], ["demo:0", "demo:5"]),
        (["demo:0"], ["demo:5"]),
        (["demo:5"], ["demo:0", "demo:3"]),
        (["demo:0"], ["demo:3"]),
    ]
    assert not rules.selection_violations({first})
    assert rules.selection_violations({first, fifth})
    assert rules.selection_violations({first, third})


# ========================================
# CATALOGUE
# ========================================


def _set_mod_rules(data_dir: Path, section: object) -> None:
    path = data_dir / "mods" / "demo.json"
    definition = json.loads(path.read_text(encoding="utf-8"))
    definition["rules"] = section
    write_json(path, definition)


def test_valid_rules_section_passes(small_catalogue: tuple[Path, Path]) -> None:
    _set_mod_rules(
        small_catalogue[0],
        {
            "dependencies": [{"rule": "demo(0):demo(-)", "mode": "all"}],
            "incompatibilities": [{"rule": "demo(0):demo(-):demo(0)"}],
            "order": [{"rule": "demo(0):demo(-)", "origin": INI_RULE_ORIGIN}],
        },
    )

    report = validate_catalogue(*small_catalogue)

    assert report.valid, report.diagnostics


@pytest.mark.parametrize("rule_type", RULE_SECTIONS)
def test_rule_of_the_guide_passes(small_catalogue: tuple[Path, Path], rule_type: str) -> None:
    _set_mod_rules(small_catalogue[0], {rule_type: [GUIDE_RULE]})

    report = validate_catalogue(*small_catalogue)

    assert report.valid, report.diagnostics


def test_tp2_rules_with_mod_texts_pass(small_catalogue: tuple[Path, Path]) -> None:
    mod_text = {"fr_FR": "Texte du mod"}
    _set_mod_rules(
        small_catalogue[0],
        {
            "dependencies": [
                {
                    "rule": "demo(0):demo(-)",
                    "origin": TP2_RULE_ORIGIN,
                    "translations": mod_text,
                },
                {"rule": "demo(0):demo(-)", "origin": TP2_RULE_ORIGIN, "optional": True},
            ],
            "incompatibilities": [{"rule": "demo(0):demo(0)", "origin": TP2_RULE_ORIGIN}],
            "order": [
                {
                    "rule": "demo(0):demo(-)",
                    "direction": "before",
                    "origin": TP2_RULE_ORIGIN,
                    "translations": mod_text,
                }
            ],
        },
    )

    report = validate_catalogue(*small_catalogue)

    assert report.valid, report.diagnostics


@pytest.mark.parametrize("rule_type", RULE_SECTIONS)
def test_rule_of_an_origin_unknown_to_the_application_passes(
    small_catalogue: tuple[Path, Path], rule_type: str
) -> None:
    rule = {"rule": "demo(0):demo(-)", "origin": "future_guide"}
    if rule_type == ORDER_RULES:
        rule["direction"] = "before"
    _set_mod_rules(small_catalogue[0], {rule_type: [rule]})

    report = validate_catalogue(*small_catalogue)

    assert report.valid, report.diagnostics


@pytest.mark.parametrize(
    ("rule_type", "rule"),
    [
        ("dependencies", {"rule": "demo(0):absent(-)"}),
        ("incompatibilities", {"rule": "demo(0):absent(-)"}),
        ("order", _ini_rule("absent")),
    ],
)
def test_rule_of_a_definition_referring_to_a_missing_mod_stays_dormant(
    small_catalogue: tuple[Path, Path], rule_type: str, rule: dict
) -> None:
    _set_mod_rules(small_catalogue[0], {rule_type: [rule]})

    report = validate_catalogue(*small_catalogue)

    assert report.valid, report.diagnostics
    assert ("mods/demo.json", f"rules/{rule_type}/0", "dormant_rule") in [
        (item.file, item.location, item.code) for item in report.notices
    ]


@pytest.mark.parametrize(
    "section",
    [
        {"order": [{**_ini_rule("demo"), "translations": {"en_US": "Stored text"}}]},
        {"dependencies": [{"rule": "demo(0):other(-):third(-)"}]},
        {"unknown": []},
    ],
    ids=[
        "generated rule with translations",
        "dependency with three sides",
        "unknown rule type",
    ],
)
def test_malformed_rules_section_fails_schema(
    small_catalogue: tuple[Path, Path], section: dict
) -> None:
    _set_mod_rules(small_catalogue[0], section)

    assert any(
        item.file == "mods/demo.json" and item.code == "schema"
        for item in validate_catalogue(*small_catalogue).diagnostics
    )


# ========================================
# MOD_SYNC
# ========================================


def _merge(existing: dict, ini: dict | None) -> dict:
    merger = DefinitionMerger("demo")
    merger.add_source("lcc", {"name": "Demo"})
    if ini is not None:
        merger.add_source("ini", ini)
    return merger.merge(existing)


def test_ini_rules_are_replaced_and_manual_rules_kept() -> None:
    existing = {"rules": {"order": [MANUAL_RULE, _ini_rule("old")]}}

    merged = _merge(existing, {"order_rules": [_ini_rule("new", "after")]})

    assert merged["rules"]["order"] == [MANUAL_RULE, _ini_rule("new", "after")]


def test_rules_of_the_guide_are_kept_by_a_parsed_ini_file() -> None:
    existing = {"rules": {"order": [GUIDE_RULE, _ini_rule("old")]}}

    merged = _merge(existing, {"order_rules": [_ini_rule("new")]})

    assert merged["rules"]["order"] == [GUIDE_RULE, _ini_rule("new")]


def test_ini_rules_are_kept_without_a_parsed_ini_file() -> None:
    existing = {"rules": {"order": [MANUAL_RULE, _ini_rule("old")]}}

    assert _merge(existing, None)["rules"] == existing["rules"]


def test_ini_without_declarations_removes_its_rules_and_empty_section() -> None:
    merged = _merge({"rules": {"order": [_ini_rule("old")]}}, {"order_rules": []})

    assert "rules" not in merged


def test_definition_without_rules_gets_no_empty_section() -> None:
    assert "rules" not in _merge({}, {"order_rules": []})


def test_ini_declarations_become_marked_order_rules(tmp_path: Path) -> None:
    ini_file = tmp_path / "demo" / "demo.ini"
    ini_file.parent.mkdir()
    ini_file.write_text("[Metadata]\nBefore = first, second\nAfter = third\n", encoding="utf-8")

    order_rules = IniSource(tmp_path).extract("demo")["order_rules"]

    assert [(rule["rule"], rule["direction"], rule["origin"]) for rule in order_rules] == [
        ("demo(-):first(-)|second(-)", "before", INI_RULE_ORIGIN),
        ("demo(-):third(-)", "after", INI_RULE_ORIGIN),
    ]


def test_ini_entries_that_are_not_mod_identifiers_are_ignored(tmp_path: Path) -> None:
    ini_file = tmp_path / "demo" / "demo.ini"
    ini_file.parent.mkdir()
    ini_file.write_text(
        "[Metadata]\n"
        "Before = The Improved Volcano! Pack\n"
        "After = bg2fixpack, EET, BG1_NPC_in_SoA&ToB, Coran in BG2\n",
        encoding="utf-8",
    )

    order_rules = IniSource(tmp_path).extract("demo")["order_rules"]

    assert [(rule["rule"], rule["direction"]) for rule in order_rules] == [
        ("demo(-):bg2fixpack(-)|EET(-)", "after"),
    ]


def test_ini_file_in_windows_encoding_is_read(tmp_path: Path) -> None:
    ini_file = tmp_path / "demo" / "demo.ini"
    ini_file.parent.mkdir()
    ini_file.write_text("[Metadata]\nName = Demo’s mod\nAfter = third\n", encoding="cp1252")

    ini_data = IniSource(tmp_path).extract("demo")

    assert ini_data is not None
    assert [rule["rule"] for rule in ini_data["order_rules"]] == ["demo(-):third(-)"]


def test_indented_ini_key_does_not_extend_the_previous_value(tmp_path: Path) -> None:
    ini_file = tmp_path / "demo" / "demo.ini"
    ini_file.parent.mkdir()
    ini_file.write_text(
        "[Metadata]\r\n"
        "Readme = https://example.org/readme.html\r\n"
        "\r\n"
        "Forum = https://example.org/forum/\r\n"
        "\r\n"
        "# Homepage comment\r\n"
        " Homepage = https://example.org/mod/\r\n"
        "\r\n"
        "Download = https://github.com/owner/demo\r\n",
        encoding="utf-8",
    )

    ini_data = IniSource(tmp_path).extract("demo")

    assert ini_data is not None
    assert ini_data["links"] == {
        "readme": "https://example.org/readme.html",
        "homepage": "https://example.org/mod/",
        "forums": ["https://example.org/forum/"],
    }


def test_undecodable_ini_file_is_no_source(tmp_path: Path) -> None:
    ini_file = tmp_path / "demo" / "demo.json"
    ini_file.parent.mkdir()
    ini_file.write_text("{ not json", encoding="utf-8")

    assert IniSource(tmp_path).extract("demo") is None


def test_ini_rules_carry_no_text() -> None:
    rule = _ini_rule("other")

    assert "translations" not in rule


@pytest.mark.parametrize(
    ("definition", "mod_name"),
    [({"name": "Demo Mod"}, "Demo Mod"), ({}, "demo")],
    ids=["definition name", "mod identifier without definition name"],
)
def test_ini_rule_description_is_generated_at_loading_in_every_language(
    tmp_path: Path, definition: dict, mod_name: str
) -> None:
    demo = {"id": "demo", **definition, "rules": {"order": [_ini_rule("other"), MANUAL_RULE]}}

    for code in UI_LANGUAGES:
        ini_rule, manual_rule = _load_rules(tmp_path, demo, language=code)._order_rules
        assert mod_name in ini_rule.description
        assert manual_rule.description == ""

    (ini_rule, _) = _load_rules(tmp_path, demo, language="fr_FR")._order_rules
    assert ini_rule.description == f"Ordre d'installation défini dans l'ini de {mod_name}"


def test_ini_rule_on_several_mods_is_loaded_with_its_description(tmp_path: Path) -> None:
    ini_rule = {"rule": "demo(0)&other(1):third(-)", "origin": INI_RULE_ORIGIN}

    rules = _load_rules(tmp_path, {"id": "demo", "rules": {"order": [ini_rule]}})

    assert _sides(rules._order_rules) == [(["demo:0", "other:1"], ["third:*"])]
    assert rules._order_rules[0].description


# ========================================
# TP2 RULE DESCRIPTIONS
# ========================================


def _tp2_rule(rule: str, **fields: object) -> dict:
    return {"rule": rule, "origin": TP2_RULE_ORIGIN, **fields}


def _demo_rules(tmp_path: Path, section: dict, language: str) -> list[Rule]:
    """Rules of a mod named Demo Mod, described in a language."""
    demo = {"id": "demo", "name": "Demo Mod", "rules": section}
    return _load_rules(tmp_path, demo, language=language)._all_rules


@pytest.mark.parametrize(
    ("rule_type", "rule", "description"),
    [
        (
            "dependencies",
            _tp2_rule("demo(0):other(-)"),
            "Règle définie dans le TP2 de Demo Mod",
        ),
        (
            "incompatibilities",
            _tp2_rule("demo(0):other(1)"),
            "Règle définie dans le TP2 de Demo Mod",
        ),
        (
            "dependencies",
            _tp2_rule("demo(0):other(-)", optional=True, severity="warning"),
            "Ce composant s'adapte à la présence de ce mod ou composant : "
            "installez-le avant pour en profiter.",
        ),
        (
            "order",
            _tp2_rule("demo(0):other(-)", direction="before"),
            "Règle définie dans le TP2 de Demo Mod",
        ),
    ],
    ids=["dependency", "incompatibility", "optional dependency", "order"],
)
def test_tp2_rule_without_mod_text_gets_the_generic_description(
    tmp_path: Path, rule_type: str, rule: dict, description: str
) -> None:
    loaded_rule = _demo_rules(tmp_path, {rule_type: [rule]}, "fr_FR")[0]

    assert loaded_rule.description == description


@pytest.mark.parametrize(
    ("translations", "language", "description"),
    [
        (
            {"en_US": "Install Other", "fr_FR": "Installez Other"},
            "fr_FR",
            "TP2 de Demo Mod : « Installez Other »",
        ),
        (
            {"ru_RU": "Установите Other", "en_US": "Install Other"},
            "fr_FR",
            "TP2 de Demo Mod : « Install Other »",
        ),
        ({"cs_CZ": "Nainstalujte Other"}, "en_US", "Demo Mod TP2: “Nainstalujte Other”"),
        (
            {"en_US": "Install Other", "de_DE": "Installiere Other"},
            "de_DE",
            "Demo Mod TP2: “Installiere Other”",
        ),
        ({"en_US": "Needs {other}"}, "en_US", "Demo Mod TP2: “Needs {other}”"),
    ],
    ids=[
        "own language",
        "English fallback",
        "other language fallback",
        "untranslated interface",
        "braces in the text",
    ],
)
def test_tp2_rule_quotes_its_mod_text_after_its_origin(
    tmp_path: Path, translations: dict[str, str], language: str, description: str
) -> None:
    rule = _tp2_rule("demo(0):other(-)", translations=translations)

    (loaded_rule,) = _demo_rules(tmp_path, {"dependencies": [rule]}, language)

    assert loaded_rule.description == description


def test_manual_rule_keeps_its_texts_alone(tmp_path: Path) -> None:
    manual_rule = {"rule": "demo(0):other(-)", "translations": {"fr_FR": "Texte manuel"}}

    # Without an English text, the French one is the fallback, not a generic description
    (loaded_rule,) = _demo_rules(tmp_path, {"dependencies": [manual_rule]}, "en_US")

    assert loaded_rule.description == "Texte manuel"
