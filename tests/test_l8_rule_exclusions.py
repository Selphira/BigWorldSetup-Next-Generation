"""L8: installation orders the maintainer keeps out of the generated rules."""

import json
from pathlib import Path

import pytest

from core.mod_definition.CatalogueComponents import CatalogueComponents
from core.mod_definition.RuleExclusions import RuleExclusions
from core.mod_definition.Tp2Source import TP2Source
from core.RuleExpression import RuleExpression
from util.mod_sync.constants import MOD_SYNC_RULE_EXCLUSIONS_FILE

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def catalogue() -> CatalogueComponents:
    components = CatalogueComponents()
    for mod in ("demo", "Other", "third"):
        components.update(mod, {"components": {str(i): {"type": "std"} for i in (0, 2, 10)}})
    return components


def exclusions_of(tmp_path: Path, *entries: object) -> RuleExclusions:
    path = tmp_path / "rule_exclusions.json"
    path.write_text(json.dumps({"excluded_rules": entries}), encoding="utf-8")
    return RuleExclusions.load(path)


def exclusion(origin: str, source: str, target: str) -> dict[str, str]:
    return {"origin": origin, "source": source, "target": target, "reason": "Contradictory"}


def ini_rule(rule: str) -> dict[str, str]:
    return {"rule": rule, "direction": "after", "severity": "warning", "origin": "ini"}


# ========================================
# INI ORDERS
# ========================================


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        (exclusion("ini", "demo", "other"), ["demo(-):third(-)"]),
        (exclusion("ini", "demo", "other(2)"), ["demo(-):Other(0,10)|third(-)"]),
        (exclusion("ini", "demo", "other(0,2,10,99)"), ["demo(-):Other(-)|third(-)"]),
        (exclusion("ini", "third", "other"), ["demo(-):Other(-)|third(-)"]),
        # The opposite order the TP2 may ask for is another rule
        (exclusion("tp2", "demo", "other"), ["demo(-):Other(-)|third(-)"]),
    ],
)
def test_ini_order_loses_only_the_excluded_components(
    tmp_path: Path, catalogue: CatalogueComponents, entry: dict[str, str], expected: list[str]
) -> None:
    exclusions = exclusions_of(tmp_path, entry)

    rules = exclusions.filter_order_rules(
        "Demo", [ini_rule("demo(-):Other(-)|third(-)")], catalogue
    )

    assert rules == [ini_rule(rule) for rule in expected]


def test_ini_order_left_without_target_is_not_generated(
    tmp_path: Path, catalogue: CatalogueComponents
) -> None:
    exclusions = exclusions_of(tmp_path, exclusion("ini", "demo", "other"))

    assert (
        exclusions.filter_order_rules("demo", [ini_rule("demo(-):Other(-)")], catalogue) == []
    )


# ========================================
# TP2 DEPENDENCIES
# ========================================


def test_only_the_optional_dependency_of_a_tp2_is_excluded(
    tmp_path: Path, catalogue: CatalogueComponents, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo" / "demo.tp2").write_text(
        "BACKUP ~demo/backup~\nAUTHOR ~author~\n"
        "BEGIN ~Main~ DESIGNATED 0\n"
        "ACTION_IF MOD_IS_INSTALLED ~other.tp2~ ~2~ THEN BEGIN\n  PRINT ~adapted~\nEND\n"
        "ACTION_IF MOD_IS_INSTALLED ~other.tp2~ ~10~ THEN BEGIN\n  PRINT ~adapted~\nEND\n"
        "BEGIN ~Needs it~ DESIGNATED 2 REQUIRE_COMPONENT ~other.tp2~ ~2~ ~Needed~\n",
        encoding="utf-8",
    )
    exclusions = exclusions_of(
        tmp_path, exclusion("tp2", "demo", "other(2)"), exclusion("ini", "demo", "other(10)")
    )

    extracted = TP2Source(tmp_path, catalogue, exclusions=exclusions).extract("demo")

    assert extracted is not None
    dependencies = extracted["requirement_rules"].sections()["dependencies"]
    assert [rule["rule"] for rule in dependencies] == ["demo(0):other(10)", "demo(2):other(2)"]
    assert "demo:0: rule_ignored: other(2), excluded_by_maintainer" in caplog.text


# ========================================
# MAINTAINER FILE
# ========================================


def test_incomplete_or_invalid_entry_is_skipped(
    tmp_path: Path, catalogue: CatalogueComponents, caplog: pytest.LogCaptureFixture
) -> None:
    exclusions = exclusions_of(
        tmp_path,
        {"origin": "ini", "source": "demo", "target": "other"},
        {"origin": "ini", "target": "other", "reason": "No source"},
        exclusion("manual", "demo", "other"),
        # The INI speaks for the whole mod: it cannot be excluded for one component
        exclusion("ini", "demo(0)", "other"),
        "demo",
    )

    rule = ini_rule("demo(-):Other(-)")
    assert exclusions.filter_order_rules("demo", [rule], catalogue) == [rule]
    assert caplog.text.count("skipped, malformed") == 5


def test_shipped_exclusions_name_catalogued_components() -> None:
    catalogue = CatalogueComponents()
    catalogue.load(ROOT / "data" / "mods")
    entries = RuleExclusions.load(MOD_SYNC_RULE_EXCLUSIONS_FILE)._entries
    stored = json.loads(MOD_SYNC_RULE_EXCLUSIONS_FILE.read_text(encoding="utf-8"))

    assert len(entries) == len(stored["excluded_rules"])
    for side in (side for entry in entries for side in (entry.source, entry.target)):
        assert catalogue.has_mod(side.mod), side
        assert all(catalogue.has_component(side.mod, number) for number in side.components)


@pytest.mark.parametrize("notation", ["a(-):b(1,2)|c(-)", '"a & b"(0):b(1)&c(2,3)'])
def test_rule_notation_is_written_as_it_is_parsed(notation: str) -> None:
    assert RuleExpression.parse(notation).to_notation() == notation
