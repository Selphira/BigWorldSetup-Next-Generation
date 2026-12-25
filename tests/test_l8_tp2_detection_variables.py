"""L8: a condition that only sets variables counts when something reads them."""

from pathlib import Path

import pytest

from core.tp2.WeiDUTp2Parser import WeiDUTp2Parser
from tests.conftest import requirement_summary

TP2_HEADER = "BACKUP ~demo/backup~\nAUTHOR ~author~\n"
INSTALLED = "MOD_IS_INSTALLED ~setup-other.tp2~ ~0~"
DETECTION = (
    f"ACTION_IF {INSTALLED} BEGIN\n  OUTER_SET comp_other=1  END ELSE BEGIN\n"
    "  OUTER_SET comp_other=0  END\n"
)
INCLUDE_LIBRARY = "INCLUDE ~%MOD_FOLDER%/lib.tpa~\n"


@pytest.fixture
def mod_dir(tmp_path: Path) -> Path:
    path = tmp_path / "game" / "demo"
    path.mkdir(parents=True)
    return path


def is_optional(mod_dir: Path, body: str) -> bool:
    """Whether a component of this body gets the optional requirement on the other mod."""
    tp2_path = mod_dir / "setup-demo.tp2"
    tp2_path.write_text(f"{TP2_HEADER}BEGIN @1 DESIGNATED 10\n{body}\n", encoding="utf-8")
    component = WeiDUTp2Parser(mod_dir).parse_file(tp2_path).components[0]
    targets = [target for _, targets in requirement_summary(component) for target in targets]
    assert targets in ([], ["other(0)"])
    return bool(targets)


def test_detection_library_counts_only_for_the_variables_read(mod_dir: Path) -> None:
    (mod_dir / "lib.tpa").write_text(DETECTION, encoding="utf-8")

    assert not is_optional(mod_dir, INCLUDE_LIBRARY + "COPY ~a~ ~b~")
    assert is_optional(mod_dir, INCLUDE_LIBRARY + "ACTION_IF comp_other BEGIN PRINT ~x~ END")


@pytest.mark.parametrize(
    "use",
    [
        "ACTION_IF comp_other=1 BEGIN END",
        "PRINT ~found: %comp_other%~",
        "COPY ~a~ ~b~ PATCH_IF (%comp_other%) BEGIN END",
        "OUTER_SET total = comp_other + 1",
        "LAF builtin INT_VAR value = comp_other END",
        "DEFINE_ACTION_FUNCTION f BEGIN PRINT ~%comp_other%~ END LAF f END",
    ],
)
def test_every_mention_of_the_variable_is_a_use(mod_dir: Path, use: str) -> None:
    assert is_optional(mod_dir, DETECTION + use)


@pytest.mark.parametrize(
    "code",
    [
        "OUTER_SET comp_other = 2",
        "ACTION_IF comp_other_mod BEGIN END",
        "DEFINE_ACTION_FUNCTION f BEGIN PRINT ~%comp_other%~ END",
    ],
    ids=["set again", "longer name", "function not launched"],
)
def test_other_code_is_not_a_use(mod_dir: Path, code: str) -> None:
    assert not is_optional(mod_dir, DETECTION + code)


@pytest.mark.parametrize(
    "condition",
    [
        f"ACTION_IF {INSTALLED} BEGIN OUTER_SET x = 1 COPY ~a~ ~b~ END",
        f"ACTION_IF {INSTALLED} BEGIN OUTER_SET x = 1 END ELSE BEGIN COPY ~a~ ~b~ END",
        f"ACTION_IF {INSTALLED} BEGIN OUTER_SET x = 1 END ELSE ACTION_IF y BEGIN COPY ~a~ ~b~ END",
        f"ACTION_IF {INSTALLED} BEGIN END",
        f"ACTION_IF {INSTALLED} BEGIN OUTER_SPRINT ~x_%y%~ ~1~ END",
        f"COPY ~a~ ~b~ PATCH_IF {INSTALLED} BEGIN WRITE_BYTE 0 1 END",
    ],
)
def test_condition_doing_more_than_setting_followed_variables_counts(
    mod_dir: Path, condition: str
) -> None:
    assert is_optional(mod_dir, condition)


def test_text_variable_of_a_chain_of_conditions_is_followed(mod_dir: Path) -> None:
    chain = (
        f"ACTION_IF {INSTALLED} THEN BEGIN OUTER_SPRINT kind EVAL ~a~ END\n"
        "ELSE ACTION_IF y THEN BEGIN OUTER_TEXT_SPRINT ~kind~ ~b~ END\n"
    )

    assert not is_optional(mod_dir, chain)
    assert is_optional(mod_dir, chain + "COPY ~%kind%~ ~override~")


@pytest.mark.parametrize("name", ["talk.d", "script.BAF", "text.tra", "table.2da"])
def test_variable_named_in_a_file_weidu_evaluates_is_read(mod_dir: Path, name: str) -> None:
    (mod_dir / "files").mkdir()
    (mod_dir / "files" / name).write_text("before %comp_other% after", encoding="utf-8")

    assert is_optional(mod_dir, DETECTION + "COMPILE EVALUATE_BUFFER ~demo/files~")
