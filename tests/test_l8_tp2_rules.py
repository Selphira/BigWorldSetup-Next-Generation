"""L8: mod_sync turns the requirements of a TP2 into the rules of the mod definition."""

import json
import logging
from pathlib import Path

import pytest

from constants import INI_RULE_ORIGIN, TP2_RULE_ORIGIN
from core.ComponentRequirement import ComponentTarget
from core.mod_definition.CatalogueComponents import CatalogueComponents
from core.mod_definition.DefinitionMerger import DefinitionMerger
from core.mod_definition.OrderForbids import OrderForbids
from core.mod_definition.Tp2Rules import GeneratedRule, Tp2Rules
from core.mod_definition.Tp2Source import TP2Source
from core.RuleExpression import RuleExpression
from core.Rules import OrderDirection, RuleSeverity
from validation.catalogue import validate_catalogue

DEMO_HEADER = "BACKUP ~demo/backup~\nAUTHOR ~author~\n"

LANGUAGES = (
    "LANGUAGE ~English~ ~english~ ~demo/english/setup.tra~\n"
    "LANGUAGE ~Francais~ ~french~ ~demo/french/setup.tra~\n"
)

MESSAGES = {
    "english": {
        "1": "Needs the main component",
        "2": "Needs it differently",
        "3": "Not with it",
    },
    "french": {"1": "Requiert le composant principal", "3": "Pas avec lui"},
}

MANUAL_DEPENDENCY = {"rule": "demo(1):other(-)", "severity": "warning"}


def write_mod(base_dir: Path, components: str, languages: str = LANGUAGES) -> None:
    mod_dir = base_dir / "demo"
    mod_dir.mkdir()
    (mod_dir / "demo.tp2").write_text(DEMO_HEADER + languages + components, encoding="utf-8")
    for folder, entries in MESSAGES.items():
        (mod_dir / folder).mkdir()
        content = "\n".join(f"@{ref} = ~{text}~" for ref, text in entries.items())
        (mod_dir / folder / "setup.tra").write_text(content, encoding="utf-8")


def tp2_rules(
    base_dir: Path,
    catalogue: CatalogueComponents | None = None,
    labels_language: str = "en_US",
    order_forbids: OrderForbids | None = None,
) -> dict[str, list[dict]]:
    if catalogue is None:
        catalogue = catalogue_of(
            {
                mod: {"components": {str(i): {"type": "std"} for i in range(6)}}
                for mod in ("a", "b", "c", "other", "third", "eet_end")
            }
        )
    source = TP2Source(base_dir, catalogue, order_forbids)
    extracted = source.extract("demo", labels_language=labels_language)
    assert extracted is not None
    return extracted["requirement_rules"].sections()


def catalogue_of(definitions: dict[str, dict]) -> CatalogueComponents:
    catalogue = CatalogueComponents()
    for mod_name, definition in definitions.items():
        catalogue.update(mod_name, definition)
    return catalogue


def tp2_rule(rule: str, **fields: object) -> dict:
    return {"rule": rule, "severity": "error", **fields, "origin": TP2_RULE_ORIGIN}


# ========================================
# GENERATION
# ========================================


def test_components_with_the_same_requirement_share_a_rule(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\n"
        "BEGIN ~First~ DESIGNATED 1 REQUIRE_COMPONENT ~demo.tp2~ ~0~ @1\n"
        "BEGIN ~Second~ DESIGNATED 2 REQUIRE_COMPONENT ~setup-demo.tp2~ ~0~ @1\n",
    )

    assert tp2_rules(tmp_path)["dependencies"] == [
        tp2_rule(
            "demo(1,2):demo(0)",
            translations={
                "en_US": "Needs the main component",
                "fr_FR": "Requiert le composant principal",
            },
        )
    ]


def test_components_with_different_messages_get_their_own_rule(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\n"
        "BEGIN ~First~ DESIGNATED 1 REQUIRE_COMPONENT ~demo.tp2~ ~0~ @1\n"
        "BEGIN ~Second~ DESIGNATED 2 REQUIRE_COMPONENT ~demo.tp2~ ~0~ @2\n",
    )

    assert [rule["rule"] for rule in tp2_rules(tmp_path)["dependencies"]] == [
        "demo(1):demo(0)",
        "demo(2):demo(0)",
    ]


def test_requirements_alike_of_a_component_need_all_their_targets(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\nBEGIN ~Other~ DESIGNATED 1\n"
        "BEGIN ~Both~ DESIGNATED 2\n"
        "REQUIRE_PREDICATE MOD_IS_INSTALLED ~demo.tp2~ ~0~ AND MOD_IS_INSTALLED ~demo.tp2~ ~1~ @1\n",
    )

    (rule,) = tp2_rules(tmp_path)["dependencies"]

    assert (rule["rule"], rule["mode"]) == ("demo(2):demo(0,1)", "all")


def test_requirements_of_several_mods_are_joined_by_and(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\n"
        "REQUIRE_COMPONENT ~other.tp2~ ~1~ @1\n"
        "REQUIRE_COMPONENT ~third.tp2~ ~2~ @1\n"
        "REQUIRE_COMPONENT ~other.tp2~ ~3~ @1\n",
    )

    (rule,) = tp2_rules(tmp_path)["dependencies"]

    assert (rule["rule"], rule["mode"]) == ("demo(0):other(1,3)&third(2)", "all")


def test_requirements_with_different_messages_keep_their_rule(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\n"
        "REQUIRE_COMPONENT ~other.tp2~ ~1~ @1\n"
        "REQUIRE_COMPONENT ~other.tp2~ ~2~ @2\n",
    )

    rules = tp2_rules(tmp_path)["dependencies"]

    assert [rule["rule"] for rule in rules] == ["demo(0):other(1)", "demo(0):other(2)"]
    assert all("mode" not in rule for rule in rules)


def test_dependency_on_alternatives_is_not_merged(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\n"
        "REQUIRE_PREDICATE MOD_IS_INSTALLED ~a.tp2~ ~1~ OR MOD_IS_INSTALLED ~b.tp2~ ~2~ @1\n"
        "REQUIRE_COMPONENT ~c.tp2~ ~3~ @1\n",
    )

    assert [rule["rule"] for rule in tp2_rules(tmp_path)["dependencies"]] == [
        "demo(0):a(1)|b(2)",
        "demo(0):c(3)",
    ]


def test_optional_dependencies_of_a_component_share_a_rule(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\n"
        "ACTION_IF MOD_IS_INSTALLED ~other.tp2~ ~2~ THEN BEGIN END\n"
        "ACTION_IF MOD_IS_INSTALLED ~third.tp2~ ~0~ OR MOD_IS_INSTALLED ~other.tp2~ ~4~ THEN BEGIN\n"
        "END\n",
    )

    assert tp2_rules(tmp_path)["dependencies"] == [
        {
            "rule": "demo(0):other(2,4)&third(0)",
            "severity": "warning",
            "mode": "all",
            "optional": True,
            "origin": TP2_RULE_ORIGIN,
        }
    ]


def test_forbidden_components_of_a_component_share_a_rule(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\n"
        "FORBID_COMPONENT ~other.tp2~ ~1~ @3\n"
        "FORBID_COMPONENT ~third.tp2~ ~0~ @3\n"
        "FORBID_COMPONENT ~other.tp2~ ~2~ @3\n",
    )

    (rule,) = tp2_rules(tmp_path)["incompatibilities"]

    assert rule["rule"] == "demo(0):other(1,2)|third(0)"
    assert "mode" not in rule


def test_alternatives_are_grouped_by_mod(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\n"
        "REQUIRE_PREDICATE MOD_IS_INSTALLED ~setup-a.tp2~ ~1~ OR MOD_IS_INSTALLED ~b.tp2~ ~3~"
        " OR MOD_IS_INSTALLED ~A/setup-A.tp2~ ~2~ @1\n",
    )

    assert [rule["rule"] for rule in tp2_rules(tmp_path)["dependencies"]] == [
        "demo(0):a(1,2)|b(3)"
    ]


def test_requirements_on_tp2_with_spaces_and_symbols_keep_their_mod(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\n"
        "REQUIRE_COMPONENT ~Card Kit/Setup-Card Kit.tp2~ ~1~ @1\n"
        "FORBID_COMPONENT ~discard armor & book casting.tp2~ ~0~ @3\n",
    )
    catalogue = catalogue_of(
        {
            mod: {"components": {"0": {"type": "std"}, "1": {"type": "std"}}}
            for mod in ("card kit", "discard armor & book casting")
        }
    )

    rules = tp2_rules(tmp_path, catalogue)

    assert [rule["rule"] for rule in rules["dependencies"]] == ["demo(0):card kit(1)"]
    (incompatibility,) = rules["incompatibilities"]
    assert incompatibility["rule"] == 'demo(0):"discard armor & book casting"(0)'
    target = RuleExpression.parse(incompatibility["rule"]).sides[1]
    assert [str(ref) for ref in target.get_all_references()] == [
        "discard armor & book casting:0"
    ]


def test_forbidden_component_is_an_incompatibility(tmp_path: Path) -> None:
    write_mod(tmp_path, "BEGIN ~Main~ DESIGNATED 0 FORBID_COMPONENT ~other.tp2~ ~5~ @3\n")

    rules = tp2_rules(tmp_path)

    assert rules["dependencies"] == []
    assert rules["incompatibilities"] == [
        tp2_rule(
            "demo(0):other(5)", translations={"en_US": "Not with it", "fr_FR": "Pas avec lui"}
        )
    ]


def order_forbids_of(tmp_path: Path, entries: list[object]) -> OrderForbids:
    path = tmp_path / "order_forbids.json"
    path.write_text(json.dumps({"forbid_as_order": entries}), encoding="utf-8")
    return OrderForbids.load(path)


def test_forbidden_component_listed_as_an_order_is_an_order_rule(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0 FORBID_COMPONENT ~EET_end.tp2~ ~0~ @3\n"
        "FORBID_COMPONENT ~EET_end.tp2~ ~1~ @3\n",
    )
    forbids = order_forbids_of(tmp_path, [{"target": "EET_end"}])

    rules = tp2_rules(tmp_path, order_forbids=forbids)

    assert rules["incompatibilities"] == []
    assert rules["order"] == [
        tp2_rule(
            "demo(0):eet_end(0,1)",
            direction="before",
            translations={"en_US": "Not with it", "fr_FR": "Pas avec lui"},
        )
    ]


def test_order_entry_covers_only_its_components(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0 FORBID_COMPONENT ~other.tp2~ ~0~ @3\n"
        "BEGIN ~Second~ DESIGNATED 1 FORBID_COMPONENT ~other.tp2~ ~0~ @3\n"
        "FORBID_COMPONENT ~other.tp2~ ~2~ @3\n",
    )
    forbids = order_forbids_of(tmp_path, [{"source": "demo(0,1)", "target": "other(0)"}])

    rules = tp2_rules(tmp_path, order_forbids=forbids)

    assert [rule["rule"] for rule in rules["order"]] == ["demo(0,1):other(0)"]
    assert [rule["rule"] for rule in rules["incompatibilities"]] == ["demo(1):other(2)"]


def test_order_entry_of_another_source_leaves_the_incompatibility(tmp_path: Path) -> None:
    write_mod(tmp_path, "BEGIN ~Main~ DESIGNATED 0 FORBID_COMPONENT ~other.tp2~ ~5~ @3\n")
    forbids = order_forbids_of(tmp_path, [{"source": "third", "target": "other"}])

    rules = tp2_rules(tmp_path, order_forbids=forbids)

    assert rules["order"] == []
    assert [rule["rule"] for rule in rules["incompatibilities"]] == ["demo(0):other(5)"]


def test_malformed_order_entries_are_skipped(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    entries = [{"source": "demo"}, {"target": "other(x)"}, "eet_end", {"target": "eet_end"}]

    with caplog.at_level(logging.WARNING):
        forbids = order_forbids_of(tmp_path, entries)

    assert sum("Entry" in record.message for record in caplog.records) == 3
    assert forbids.means_order("demo", "0", ComponentTarget(tp2="eet_end", component="1"))


def test_order_entry_names_tp2_with_spaces_and_symbols(tmp_path: Path) -> None:
    forbids = order_forbids_of(
        tmp_path, [{"source": "Card Kit", "target": '"Discard Armor & Book Casting"(0)'}]
    )

    target = ComponentTarget(tp2="discard armor & book casting", component="0")
    assert forbids.means_order("card kit", "1", target)


def test_missing_order_list_lists_nothing(tmp_path: Path) -> None:
    forbids = OrderForbids.load(tmp_path / "absent.json")

    assert not forbids.means_order("demo", "0", ComponentTarget(tp2="eet_end", component="0"))


def test_metadata_orders_are_order_rules_on_whole_mods(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0 METADATA ~AFTER = A, setup-b.tp2; BEFORE = c~\n"
        "BEGIN ~First~ DESIGNATED 1 METADATA ~after = a, b~\n",
    )

    rules = tp2_rules(tmp_path)

    assert rules["order"] == [
        tp2_rule("demo(0,1):a(-)|b(-)", severity="warning", direction="after"),
        tp2_rule("demo(0):c(-)", severity="warning", direction="before"),
    ]


def test_metadata_order_on_mods_not_catalogued_only_loses_those_mods(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0 METADATA ~AFTER = absent, Blackhearts EET, %folder%, demo, a~\n"
        "BEGIN ~First~ DESIGNATED 1 METADATA ~BEFORE = absent~\n",
    )

    with caplog.at_level(logging.WARNING):
        rules = tp2_rules(tmp_path)

    assert [rule["rule"] for rule in rules["order"]] == ["demo(0):a(-)"]
    assert "demo:0: reference_removed: absent(-), mod_not_catalogued" in caplog.text
    assert "demo:0: reference_removed: blackhearts eet(-), mod_not_catalogued" in caplog.text
    assert "demo:0: reference_removed: %folder%(-), invalid_reference" in caplog.text
    assert "demo:1: rule_ignored: absent(-), mod_not_catalogued" in caplog.text


def test_body_condition_is_an_optional_warning_without_text(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\n"
        "ACTION_IF MOD_IS_INSTALLED ~other.tp2~ ~2~ THEN BEGIN\n  PRINT ~adapted~\nEND\n",
    )

    assert tp2_rules(tmp_path)["dependencies"] == [
        {
            "rule": "demo(0):other(2)",
            "severity": "warning",
            "optional": True,
            "origin": TP2_RULE_ORIGIN,
        }
    ]


def adapts_to(*components: int) -> str:
    return "".join(
        f"ACTION_IF MOD_IS_INSTALLED ~demo.tp2~ ~{component}~ THEN BEGIN\n"
        "  PRINT ~adapted~\nEND\n"
        for component in components
    )


def test_components_adapting_to_each_other_do_not_depend_on_each_other(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~All~ DESIGNATED 0\n" + adapts_to(1, 2) + "BEGIN ~First~ DESIGNATED 1\n"
        "ACTION_IF MOD_IS_INSTALLED ~other.tp2~ ~2~ THEN BEGIN\n  PRINT ~adapted~\nEND\n"
        + adapts_to(1, 2)
        + "BEGIN ~Second~ DESIGNATED 2\n"
        + adapts_to(1),
    )

    # The component nothing depends on keeps its targets, and so does the other mod
    dependencies = tp2_rules(tmp_path)["dependencies"]
    assert [rule["rule"] for rule in dependencies] == ["demo(0):demo(1,2)", "demo(1):other(2)"]
    assert "demo:2: rule_ignored: demo(1), internal_cycle" in caplog.text


def test_required_dependency_of_a_cycle_is_kept(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\n" + adapts_to(2) + "BEGIN ~Middle~ DESIGNATED 1 "
        "REQUIRE_COMPONENT ~demo.tp2~ ~0~ @1\n"
        "BEGIN ~Last~ DESIGNATED 2 REQUIRE_COMPONENT ~demo.tp2~ ~1~ @1\n",
    )

    dependencies = tp2_rules(tmp_path)["dependencies"]
    assert [rule["rule"] for rule in dependencies] == ["demo(1):demo(0)", "demo(2):demo(1)"]


def test_choices_of_a_muc_are_rule_sources(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\n"
        "BEGIN ~Choice~ DESIGNATED 10 SUBCOMPONENT ~Group~ REQUIRE_COMPONENT ~demo.tp2~ ~0~ @1\n"
        "BEGIN ~Choice~ DESIGNATED 11 SUBCOMPONENT ~Group~ REQUIRE_COMPONENT ~demo.tp2~ ~0~ @1\n",
    )

    assert [rule["rule"] for rule in tp2_rules(tmp_path)["dependencies"]] == [
        "demo(10,11):demo(0)"
    ]


def test_literal_message_without_language_takes_the_labels_language(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Principal~ DESIGNATED 0\n"
        "BEGIN ~Autre~ DESIGNATED 1 REQUIRE_COMPONENT ~demo.tp2~ ~0~ ~Il faut le principal~\n",
        languages="",
    )

    rules = tp2_rules(tmp_path, labels_language="fr_FR")

    assert rules["dependencies"][0]["translations"] == {"fr_FR": "Il faut le principal"}


def test_messages_of_languages_a_definition_cannot_hold_are_left_out(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\nBEGIN ~Other~ DESIGNATED 1 REQUIRE_COMPONENT ~demo.tp2~ ~0~ @1\n",
        languages=LANGUAGES + "LANGUAGE ~Klingon~ ~klingon~ ~demo/english/setup.tra~\n",
    )

    translations = tp2_rules(tmp_path)["dependencies"][0]["translations"]

    assert sorted(translations) == ["en_US", "fr_FR"]


def test_label_of_another_mod_is_resolved_by_the_catalogue(tmp_path: Path) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\n"
        "REQUIRE_PREDICATE MOD_IS_INSTALLED ~tnt.tp2~ (ID_OF_LABEL ~tnt.tp2~ ~tnt-core~) @1\n"
        "ACTION_IF MOD_IS_INSTALLED ~ua.tp2~ (ID_OF_LABEL ~ua.tp2~ ~ua-choice~) THEN BEGIN END\n",
    )
    catalogue = catalogue_of(
        {
            "tnt": {"tp2": "TnT", "components": {"4": {"type": "std", "label": "tnt-core"}}},
            "ua": {
                "components": {
                    "choice_0": {
                        "type": "muc",
                        "components": ["7", "8"],
                        "labels": {"8": "ua-choice"},
                    }
                }
            },
        }
    )

    rules = tp2_rules(tmp_path, catalogue)["dependencies"]

    assert [rule["rule"] for rule in rules] == ["demo(0):tnt(4)", "demo(0):ua(8)"]


@pytest.mark.parametrize(
    "catalogue,expected,reason",
    [
        (CatalogueComponents(), ["demo(0):tnt(-)|other(1)"], "kept_dormant"),
        (
            catalogue_of({"tnt": {"components": {"4": {"type": "std"}}}}),
            ["demo(0):other(1)"],
            "label_not_catalogued",
        ),
    ],
    ids=["mod not catalogued", "label not catalogued"],
)
def test_required_label_of_a_mod_not_catalogued_requires_the_whole_mod(
    tmp_path: Path,
    catalogue: CatalogueComponents,
    expected: list[str],
    reason: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\n"
        "REQUIRE_PREDICATE MOD_IS_INSTALLED ~tnt.tp2~ (ID_OF_LABEL ~tnt.tp2~ ~tnt-core~)"
        " OR MOD_IS_INSTALLED ~other.tp2~ ~1~ @1\n",
    )

    with caplog.at_level(logging.INFO):
        rules = tp2_rules(tmp_path, catalogue)

    assert [rule["rule"] for rule in rules["dependencies"]] == expected
    assert reason in caplog.text


def test_targets_missing_from_the_catalogue_are_reported_and_removed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\n"
        "REQUIRE_COMPONENT ~demo.tp2~ ~9~ @1\n"
        "REQUIRE_COMPONENT ~absent.tp2~ ~0~ @1\n"
        "REQUIRE_COMPONENT ~known.tp2~ ~3~ @1\n",
    )
    catalogue = catalogue_of({"known": {"components": {"0": {"type": "std"}}}})

    with caplog.at_level(logging.WARNING):
        rules = tp2_rules(tmp_path, catalogue)["dependencies"]

    # A mod BWS-NG does not support keeps blocking the component that requires it
    assert [rule["rule"] for rule in rules] == ["demo(0):absent(0)"]
    assert "kept_dormant: absent(0), mod_not_catalogued" in caplog.text
    assert "rule_ignored: demo(9), component_not_catalogued" in caplog.text
    assert "rule_ignored: known(3), component_not_catalogued" in caplog.text


@pytest.mark.parametrize(
    "directive",
    [
        "FORBID_COMPONENT ~absent.tp2~ ~0~ @1",
        "ACTION_IF MOD_IS_INSTALLED ~absent.tp2~ ~0~ THEN BEGIN PRINT ~adapted~ END",
    ],
    ids=["incompatibility", "optional"],
)
def test_constraints_on_a_mod_not_catalogued_only_lose_that_mod(
    tmp_path: Path, directive: str
) -> None:
    write_mod(
        tmp_path,
        f"BEGIN ~Main~ DESIGNATED 0\nFORBID_COMPONENT ~known.tp2~ ~0~ @1\n{directive}\n",
    )
    catalogue = catalogue_of({"known": {"components": {"0": {"type": "std"}}}})

    rules = tp2_rules(tmp_path, catalogue)

    assert rules["dependencies"] == []
    assert [rule["rule"] for rule in rules["incompatibilities"]] == ["demo(0):known(0)"]


# ========================================
# CATALOGUE
# ========================================


def test_catalogue_indexes_definitions_by_normalized_tp2(tmp_path: Path) -> None:
    (tmp_path / "TnT.json").write_text(
        json.dumps({"tp2": "Setup-TnT", "components": {"4": {"type": "std", "label": "core"}}}),
        encoding="utf-8",
    )
    (tmp_path / "Plain.json").write_text(json.dumps({"components": {}}), encoding="utf-8")
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    catalogue = CatalogueComponents()

    catalogue.load(tmp_path)

    assert catalogue.component_of_label("tnt", "core") == "4"
    assert catalogue.has_component("tnt", "4")
    assert catalogue.has_mod("plain")
    assert not catalogue.has_mod("broken")


def test_catalogue_follows_a_saved_definition() -> None:
    catalogue = catalogue_of({"tnt": {"components": {"4": {"type": "std"}}}})

    catalogue.update("tnt", {"components": {"4": {"type": "std", "label": "core"}}})

    assert catalogue.component_of_label("tnt", "core") == "4"


# ========================================
# MERGE
# ========================================


def _merge(existing: dict, tp2: dict | None, ini: dict | None = None) -> dict:
    merger = DefinitionMerger("demo")
    merger.add_source("lcc", {"name": "Demo"})
    if tp2 is not None:
        merger.add_source("tp2", tp2)
    if ini is not None:
        merger.add_source("ini", ini)
    return merger.merge(existing)


def _tp2_source(tmp_path: Path, components: str) -> dict:
    write_mod(tmp_path, components)
    extracted = TP2Source(tmp_path).extract("demo")
    assert extracted is not None
    return extracted


def test_tp2_rules_are_replaced_and_manual_rules_kept(tmp_path: Path) -> None:
    stale = tp2_rule("demo(1):demo(5)")
    existing = {
        "rules": {
            "dependencies": [MANUAL_DEPENDENCY, stale],
            "incompatibilities": [tp2_rule("demo(0):old(0)")],
        }
    }
    tp2 = _tp2_source(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\nBEGIN ~Other~ DESIGNATED 1 REQUIRE_COMPONENT ~demo.tp2~ ~0~ @3\n",
    )

    merged = _merge(existing, tp2)

    assert merged["rules"]["dependencies"] == [
        MANUAL_DEPENDENCY,
        tp2_rule(
            "demo(1):demo(0)", translations={"en_US": "Not with it", "fr_FR": "Pas avec lui"}
        ),
    ]
    assert "incompatibilities" not in merged["rules"]


def test_tp2_rules_are_kept_without_a_parsed_tp2() -> None:
    existing = {"rules": {"dependencies": [MANUAL_DEPENDENCY, tp2_rule("demo(1):demo(0)")]}}

    assert _merge(existing, None)["rules"] == existing["rules"]


def test_tp2_without_requirements_removes_its_rules_and_empty_section() -> None:
    existing = {"rules": {"incompatibilities": [tp2_rule("demo(0):old(0)")]}}

    assert "rules" not in _merge(existing, {"requirement_rules": Tp2Rules()})


def test_tp2_and_ini_rules_are_merged_together() -> None:
    ini_rule = {"rule": "demo(-):other(-)", "direction": "after", "origin": INI_RULE_ORIGIN}
    tp2_rules_found = Tp2Rules()
    existing = {"rules": {"order": [{**ini_rule, "rule": "demo(-):old(-)"}]}}

    merged = _merge(
        existing, {"requirement_rules": tp2_rules_found}, {"order_rules": [ini_rule]}
    )

    assert merged["rules"] == {"order": [ini_rule]}


def test_ini_and_tp2_order_rules_are_replaced_side_by_side() -> None:
    manual_rule = {"rule": "demo(-):manual(-)", "direction": "after"}
    ini_rule = {"rule": "demo(-):other(-)", "direction": "after", "origin": INI_RULE_ORIGIN}
    tp2_order = tp2_rule("demo(0):eet_end(0)", direction="before")
    existing = {
        "rules": {
            "order": [
                manual_rule,
                {**ini_rule, "rule": "demo(-):old(-)"},
                tp2_rule("demo(0):old(0)", direction="before"),
            ]
        }
    }
    tp2_rules_found = Tp2Rules(
        order=(
            GeneratedRule(
                "demo(0):eet_end(0)", RuleSeverity.ERROR, direction=OrderDirection.BEFORE
            ),
        )
    )

    merged = _merge(
        existing, {"requirement_rules": tp2_rules_found}, {"order_rules": [ini_rule]}
    )

    assert merged["rules"] == {"order": [manual_rule, ini_rule, tp2_order]}


def test_tp2_order_rules_are_kept_without_a_parsed_tp2() -> None:
    ini_rule = {"rule": "demo(-):other(-)", "direction": "after", "origin": INI_RULE_ORIGIN}
    tp2_order = tp2_rule("demo(0):eet_end(0)", direction="before")
    existing = {"rules": {"order": [{**ini_rule, "rule": "demo(-):old(-)"}, tp2_order]}}

    merged = _merge(existing, None, {"order_rules": [ini_rule]})

    # INI rules come before TP2 rules, whatever source was parsed
    assert merged["rules"] == {"order": [ini_rule, tp2_order]}


@pytest.mark.parametrize("parsed", ["ini", "tp2"])
def test_rules_keep_one_order_whichever_source_is_parsed(parsed: str) -> None:
    manual = {"rule": "demo(-):manual(-)", "direction": "after"}
    ini_rule = {"rule": "demo(-):other(-)", "direction": "after", "origin": INI_RULE_ORIGIN}
    tp2_order = tp2_rule("demo(0):eet_end(0)", direction="before")
    # Order left by a first pass of the previous behaviour: TP2 before INI, manual between
    existing = {"rules": {"order": [tp2_order, manual, ini_rule]}}

    if parsed == "ini":
        merged = _merge(existing, None, {"order_rules": [ini_rule]})
    else:
        generated = GeneratedRule(
            "demo(0):eet_end(0)", RuleSeverity.ERROR, direction=OrderDirection.BEFORE
        )
        merged = _merge(existing, {"requirement_rules": Tp2Rules(order=(generated,))})

    assert merged["rules"] == {"order": [manual, ini_rule, tp2_order]}


def test_generated_rules_pass_the_catalogue_validation(
    tmp_path: Path, small_catalogue: tuple[Path, Path]
) -> None:
    data_dir = small_catalogue[0]
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\n"
        "REQUIRE_PREDICATE MOD_IS_INSTALLED ~demo.tp2~ ~0~ OR MOD_IS_INSTALLED ~other.tp2~ ~1~ @1\n"
        "FORBID_COMPONENT ~other.tp2~ ~2~ @3\n"
        "FORBID_COMPONENT ~other.tp2~ ~4~ @3\n"
        "ACTION_IF MOD_IS_INSTALLED ~other.tp2~ ~3~ THEN BEGIN END\n"
        "BEGIN ~First~ DESIGNATED 1 METADATA ~AFTER = other~\n",
    )
    forbids = order_forbids_of(tmp_path, [{"target": "other(4)"}])
    definition_path = data_dir / "mods" / "demo.json"
    definition = json.loads(definition_path.read_text(encoding="utf-8"))
    (data_dir / "mods" / "other.json").write_text(
        json.dumps(
            {
                **definition,
                "tp2": "other",
                "components": {str(i): {"type": "std"} for i in range(5)},
            }
        ),
        encoding="utf-8",
    )
    catalogue = CatalogueComponents()
    catalogue.load(data_dir / "mods")
    extracted = TP2Source(tmp_path, catalogue, order_forbids=forbids).extract("demo")
    merged = _merge(definition, extracted)
    definition_path.write_text(json.dumps(merged), encoding="utf-8")

    assert [rule["rule"] for rule in merged["rules"]["order"]] == [
        "demo(0):other(4)",
        "demo(1):other(-)",
    ]

    report = validate_catalogue(*small_catalogue)

    assert report.valid, report.diagnostics


@pytest.mark.parametrize(
    "missing_target,expected",
    [
        ("~known.tp2~ ~9~", ["demo(0):known(1)"]),
        ("~known.tp2~ (ID_OF_LABEL ~known.tp2~ ~removed~)", ["demo(0):known(1)"]),
        ("~absent.tp2~ ~9~", ["demo(0):absent(9)|known(1)"]),
    ],
)
def test_invalid_alternatives_are_filtered_without_losing_valid_components(
    tmp_path: Path,
    missing_target: str,
    expected: list[str],
) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\n"
        f"REQUIRE_PREDICATE MOD_IS_INSTALLED {missing_target} "
        "OR MOD_IS_INSTALLED ~known.tp2~ ~1~ @1\n",
    )
    catalogue = catalogue_of({"known": {"components": {"1": {"type": "std"}}}})

    rules = tp2_rules(tmp_path, catalogue)

    assert [rule["rule"] for rule in rules["dependencies"]] == expected


@pytest.mark.parametrize(
    "directive,section",
    [
        ("REQUIRE_COMPONENT", "dependencies"),
        ("FORBID_COMPONENT", "incompatibilities"),
    ],
)
def test_missing_number_is_removed_from_grouped_requirements(
    tmp_path: Path,
    directive: str,
    section: str,
) -> None:
    write_mod(
        tmp_path,
        "BEGIN ~Main~ DESIGNATED 0\n"
        f"{directive} ~known.tp2~ ~9~ @1\n"
        f"{directive} ~known.tp2~ ~1~ @1\n",
    )
    catalogue = catalogue_of({"known": {"components": {"1": {"type": "std"}}}})

    assert [rule["rule"] for rule in tp2_rules(tmp_path, catalogue)[section]] == [
        "demo(0):known(1)"
    ]
