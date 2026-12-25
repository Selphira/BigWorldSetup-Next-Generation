"""L8: the conditions of a function or macro count for the components launching it."""

import logging
from pathlib import Path

import pytest

from core.ComponentRequirement import RequirementKind
from core.tp2.Tp2Models import Component
from core.tp2.WeiDUTp2Parser import WeiDUTp2Parser
from tests.conftest import requirement_summary

OPTIONAL = RequirementKind.OPTIONAL

TP2_HEADER = "BACKUP ~demo/backup~\nAUTHOR ~author~\n"
INCLUDE_LIBRARY = "INCLUDE ~%MOD_FOLDER%/lib.tph~\n"


def condition_on(tp2: str, number: int = 0) -> str:
    return f"ACTION_IF MOD_IS_INSTALLED ~setup-{tp2}.tp2~ ~{number}~ BEGIN PRINT ~x~ END\n"


def function(name: str, body: str) -> str:
    return f"DEFINE_ACTION_FUNCTION {name} INT_VAR level = 1 RET done BEGIN\n{body}END\n"


@pytest.fixture
def mod_dir(tmp_path: Path) -> Path:
    path = tmp_path / "game" / "demo"
    path.mkdir(parents=True)
    return path


def parse(
    mod_dir: Path, components: str, library: str = "", prelude: str = ""
) -> list[Component]:
    (mod_dir / "lib.tph").write_text(library, encoding="utf-8")
    tp2_path = mod_dir / "setup-demo.tp2"
    tp2_path.write_text(f"{TP2_HEADER}{prelude}\n{components}", encoding="utf-8")
    return WeiDUTp2Parser(mod_dir).parse_file(tp2_path).components


def targets(component: Component) -> list[str]:
    summary = requirement_summary(component)
    assert all(kind == OPTIONAL for kind, _ in summary)
    return [target for _, alternatives in summary for target in alternatives]


def test_each_component_gets_only_the_conditions_of_the_functions_it_launches(
    mod_dir: Path,
) -> None:
    """One library of encounters, a function of which each component launches: Big Picture."""
    library = function("vampires", condition_on("a")) + function("slavers", condition_on("b"))

    components = parse(
        mod_dir,
        f"BEGIN @1 DESIGNATED 10\n{INCLUDE_LIBRARY}LAF vampires END\n"
        f"BEGIN @2 DESIGNATED 20\n{INCLUDE_LIBRARY}LAF slavers INT_VAR level = 2 END\n"
        f"BEGIN @3 DESIGNATED 30\n{INCLUDE_LIBRARY}",
        library,
    )

    assert [targets(component) for component in components] == [["a(0)"], ["b(0)"], []]


@pytest.mark.parametrize(
    ("definition", "launch"),
    [
        ("DEFINE_ACTION_FUNCTION f", "LAF f END"),
        ("DEFINE_ACTION_FUNCTION ~f~", "LAUNCH_ACTION_FUNCTION ~f~ END"),
        ("DEFINE_ACTION_FUNCTION F", "LAF f END"),
        ("DEFINE_ACTION_FUNCTION f", "OUTER_SPRINT name ~f~\nLAF ~%name%~ END"),
        ("DEFINE_ACTION_FUNCTION f", "OUTER_SPRINT name ~f~\nLAF EVAL ~%name%~ END"),
        ("DEFINE_ACTION_MACRO f", "LAM f"),
        ("DEFINE_ACTION_MACRO f", "LAUNCH_ACTION_MACRO ~f~"),
        ("DEFINE_PATCH_FUNCTION f", "COPY_EXISTING ~a.itm~ ~override~ LPF f END"),
        ("DEFINE_PATCH_FUNCTION f", "COPY ~a~ ~b~ LAUNCH_PATCH_FUNCTION f END"),
        ("DEFINE_PATCH_MACRO f", "COPY ~a~ ~b~ LPM f"),
        ("DEFINE_PATCH_MACRO f", "COPY ~a~ ~b~ LAUNCH_PATCH_MACRO f"),
        ("DEFINE_DIMORPHIC_FUNCTION f", "LAF f END"),
    ],
)
def test_every_way_to_define_and_launch_a_routine_is_followed(
    mod_dir: Path, definition: str, launch: str
) -> None:
    routine = f"{definition} BEGIN\n{condition_on('other')}END\n"

    launched, defined = parse(
        mod_dir,
        f"BEGIN @1 DESIGNATED 10\n{routine}{launch}\nBEGIN @2 DESIGNATED 20\n{routine}",
    )

    assert targets(launched) == ["other(0)"]
    assert targets(defined) == []


def test_routine_launched_by_another_one_is_followed(mod_dir: Path) -> None:
    library = (
        function("inner", condition_on("b"))
        + function("outer", condition_on("a") + "LAF inner END\n")
        + function("unused", condition_on("c") + "LAF inner END\n")
    )

    components = parse(
        mod_dir, f"BEGIN @1 DESIGNATED 10\n{INCLUDE_LIBRARY}LAF outer END\n", library
    )

    assert targets(components[0]) == ["a(0)", "b(0)"]


def test_file_included_by_a_function_is_read_only_when_launched(mod_dir: Path) -> None:
    (mod_dir / "adapt.tpa").write_text(condition_on("other"), encoding="utf-8")
    library = function("adapt", "INCLUDE ~%MOD_FOLDER%/adapt.tpa~\n")

    components = parse(
        mod_dir,
        f"BEGIN @1 DESIGNATED 10\n{INCLUDE_LIBRARY}LAF adapt END\n"
        f"BEGIN @2 DESIGNATED 20\n{INCLUDE_LIBRARY}",
        library,
    )

    assert [targets(component) for component in components] == [["other(0)"], []]


def test_function_defined_in_always_counts_for_the_component_launching_it(
    mod_dir: Path,
) -> None:
    components = parse(
        mod_dir,
        "BEGIN @1 DESIGNATED 10\nLAF adapt END\nBEGIN @2 DESIGNATED 20\nPRINT ~x~\n",
        function("adapt", condition_on("other")),
        prelude=f"ALWAYS\n{INCLUDE_LIBRARY}END\n",
    )

    assert [targets(component) for component in components] == [["other(0)"], []]


def test_blocks_inside_a_function_do_not_end_it(mod_dir: Path) -> None:
    """The END of a launch, a MATCH or a TRY closes no BEGIN."""
    nested = (
        "LAF builtin STR_VAR a = ~x~ END\n"
        "ACTION_MATCH 1 WITH\n 1 2 BEGIN PRINT ~x~ END\n DEFAULT PRINT ~y~\nEND\n"
        "ACTION_TRY FAIL ~x~ WITH\n ~a~ BEGIN PRINT ~x~ END\n DEFAULT PRINT ~y~\nEND\n"
        "COPY ~a~ ~b~ PATCH_MATCH 1 WITH 1 BEGIN PATCH_PRINT ~x~ END DEFAULT END\n"
    )

    components = parse(
        mod_dir,
        "BEGIN @1 DESIGNATED 10\n"
        + function("unused", nested + condition_on("hidden"))
        + condition_on("kept"),
    )

    assert targets(components[0]) == ["kept(0)"]


def test_unclosed_function_is_read_where_it_stands(mod_dir: Path) -> None:
    components = parse(
        mod_dir,
        "BEGIN @1 DESIGNATED 10\nDEFINE_ACTION_FUNCTION broken BEGIN\n" + condition_on("kept"),
    )

    assert targets(components[0]) == ["kept(0)"]


def test_recursive_function_is_scanned_once(mod_dir: Path) -> None:
    components = parse(
        mod_dir,
        "BEGIN @1 DESIGNATED 10\n"
        + function("again", condition_on("other") + "LAF again END\n")
        + "LAF again END\n",
    )

    assert targets(components[0]) == ["other(0)"]


@pytest.mark.parametrize(
    ("definition", "launch", "expected"),
    [
        ("DEFINE_ACTION_MACRO f", "LAM f", ["other(0)"]),
        ("DEFINE_ACTION_FUNCTION f", "LAF f END", []),
    ],
    ids=["macro shares its variables", "function keeps them"],
)
def test_variables_set_by_a_routine(
    mod_dir: Path, definition: str, launch: str, expected: list[str]
) -> None:
    components = parse(
        mod_dir,
        f"BEGIN @1 DESIGNATED 10\n{definition} BEGIN OUTER_SPRINT target ~other~ END\n"
        f"{launch}\n{condition_on('%target%')}",
    )

    assert targets(components[0]) == expected


def test_launch_of_an_unknown_name_is_logged(
    mod_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        components = parse(
            mod_dir,
            f"BEGIN @1 DESIGNATED 10\nLAF ~%unknown%~ END\nLAF builtin END\n{condition_on('kept')}",
        )

    assert targets(components[0]) == ["kept(0)"]
    assert "setup-demo:10: Skipping unresolved LAF: ~%unknown%~" in caplog.text
    assert "builtin" not in caplog.text
