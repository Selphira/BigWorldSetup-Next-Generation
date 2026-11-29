"""L8: the header of a TP2 component block ends where its body starts."""

import logging
from pathlib import Path

import pytest

from core.ComponentRequirement import ComponentOrder, OrderPosition
from core.WeiDUTp2Parser import (
    ComponentParser,
    MucComponent,
    WeiDUTp2,
    WeiDUTp2Parser,
    strip_comments,
)


def parse_components(tmp_path: Path, components: str) -> WeiDUTp2:
    content = f"BACKUP ~demo/backup~\nAUTHOR ~author~\n\n{components}"
    return WeiDUTp2Parser(tmp_path).parse_string(content, "demo", None, tmp_path)


def test_body_starts_at_the_first_token_that_is_not_a_flag() -> None:
    parser = ComponentParser()
    tokens = parser.tokenizer.tokenize(
        "BEGIN @1 DESIGNATED 10 GROUP @2 INSTALL_BY_DEFAULT\n"
        "REQUIRE_COMPONENT ~setup-demo.tp2~ ~0~ @3\n"
        "COPY_EXISTING ~sw1h01.itm~ ~override~\n"
    )

    header = parser.parse_header(tokens)

    assert header is not None
    assert header.designated == "10"
    assert tokens[header.body_start].value == "COPY_EXISTING"


def test_block_without_body_ends_on_eof() -> None:
    parser = ComponentParser()
    tokens = parser.tokenizer.tokenize("BEGIN @1 DESIGNATED 10 NO_LOG_RECORD")

    header = parser.parse_header(tokens)

    assert header is not None
    assert header.no_log_record
    assert header.body_start == len(tokens) - 1


@pytest.mark.parametrize(
    "predicate",
    [
        "MOD_IS_INSTALLED ~setup-demo.tp2~ ~0~",
        "MOD_IS_INSTALLED setup-demo.tp2 0 || IS_AN_INT demo_component_0_installed",
        "NOT ~%WEIDU_ARCH%~ STR_EQ ~x86~",
        "IDS_OF_SYMBOL(~kit~ ~DEMO_KIT~) > 0",
        "((GAME_INCLUDES ~bg2~) OR\n (GAME_IS ~iwdee~))",
    ],
)
def test_flags_after_a_require_predicate_are_read(tmp_path: Path, predicate: str) -> None:
    tp2 = parse_components(
        tmp_path, f"BEGIN @1\nREQUIRE_PREDICATE {predicate} @2\nDESIGNATED 7\nNO_LOG_RECORD\n"
    )

    assert [component.designated for component in tp2.components] == ["7"]
    assert tp2.unlogged_components() == {"7"}


def test_flags_after_a_subcomponent_predicate_are_read(tmp_path: Path) -> None:
    tp2 = parse_components(
        tmp_path,
        "BEGIN @1 SUBCOMPONENT @10 (GAME_IS ~bg2ee~) DESIGNATED 5\n"
        "BEGIN @2 SUBCOMPONENT @10 DESIGNATED 6\n",
    )

    [choice] = tp2.components
    assert isinstance(choice, MucComponent)
    assert [component.designated for component in choice.components] == ["5", "6"]


def test_no_log_record_after_a_bare_label_or_metadata_is_kept(tmp_path: Path) -> None:
    tp2 = parse_components(
        tmp_path,
        "BEGIN @1 DESIGNATED 1 LABEL c#demo-main NO_LOG_RECORD\n"
        "BEGIN @2 DESIGNATED 2 METADATA ~demo~ NO_LOG_RECORD\n",
    )

    assert tp2.unlogged_components() == {"1", "2"}


def test_metadata_orders_are_read_and_other_clauses_reported(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        tp2 = parse_components(
            tmp_path,
            "BEGIN @1 DESIGNATED 10\n"
            "METADATA ~AFTER = ACBre, Blackhearts EET, ACBre; BEFORE = c#demo\nPRIORITY = 5~\n"
            "REQUIRE_COMPONENT ~demo.tp2~ ~0~ @2\n",
        )

    [component] = tp2.components
    assert component.orders == [
        ComponentOrder(OrderPosition.AFTER, ("ACBre", "Blackhearts EET")),
        ComponentOrder(OrderPosition.BEFORE, ("c#demo",)),
    ]
    assert len(component.requirements) == 1
    assert "demo:10: Skipping unsupported METADATA clause: PRIORITY = 5" in caplog.text


def test_bare_label_keeps_hash_and_dot() -> None:
    block = ComponentParser().parse_block("BEGIN @1 LABEL c#demo-v1.2\nCOPY ~a~ ~b~")

    assert block is not None
    assert block.header.label == "c#demo-v1.2"


def test_body_begin_does_not_replace_the_component_label(tmp_path: Path) -> None:
    tp2 = parse_components(
        tmp_path,
        "BEGIN ~Demo Core~ DESIGNATED 0\n"
        "ACTION_FOR_EACH file IN ~ar0602~ BEGIN\n"
        "  WHILE 0 BEGIN ~not a label~ END\n"
        "END\n",
    )

    assert tp2.untranslated_component_labels == {"0": "Demo Core"}


def test_body_words_are_not_read_as_header_flags() -> None:
    block = ComponentParser().parse_block(
        "BEGIN @1 DESIGNATED 3\nLAF demo STR_VAR group = ~cre~ label = ~x~ END\n"
    )

    assert block is not None
    assert block.header.group is None
    assert block.header.label is None


def test_second_string_after_the_label_is_skipped(tmp_path: Path) -> None:
    tp2 = parse_components(
        tmp_path, "BEGIN ~Demo Movies~ ~Not for the selected language~\nDESIGNATED 2\n"
    )

    assert tp2.untranslated_component_labels == {"2": "Demo Movies"}


def test_body_begin_followed_by_an_assignment_is_not_a_component(tmp_path: Path) -> None:
    tp2 = parse_components(
        tmp_path,
        "BEGIN @0 DESIGNATED 0\n"
        "COPY_EXISTING ~ar0602.are~ ~override~\n"
        '  PATCH_IF ("%actors_offset%" > 0)\n'
        "  BEGIN\n"
        '    "actors_offset" = "%actors_offset%" + 4\n'
        "  END\n"
        "  PATCH_IF (1)\n"
        "  BEGIN\n"
        "    ~spawns_offset~ = 0\n"
        "  END\n",
    )

    assert [component.designated for component in tp2.components] == ["0"]


def test_component_label_may_be_on_the_line_after_begin(tmp_path: Path) -> None:
    tp2 = parse_components(
        tmp_path, "BEGIN\n@800\nDESIGNATED 0\nBEGIN\n~Demo Rescue~\nDESIGNATED 1\n"
    )

    assert [component.designated for component in tp2.components] == ["0", "1"]
    assert tp2.untranslated_component_labels == {"1": "Demo Rescue"}


def test_label_reference_written_with_spaces_keeps_the_following_flags(tmp_path: Path) -> None:
    tp2 = parse_components(tmp_path, "BEGIN @ 123 DESIGNATED 7\nCOPY ~a~ ~b~\n")

    assert [(component.designated, component.text_ref) for component in tp2.components] == [
        ("7", "123")
    ]


@pytest.mark.parametrize(
    "body",
    [
        "PRINT ~Install notes:\nBEGIN @123\n~\n",
        'REPLACE_TEXTUALLY "BEGIN @11" "*/\nBEGIN @11"\n',
        "PRINT ~~~~~a ~ quote\nBEGIN ~x~ here~~~~~\n",
        "PRINT %\nBEGIN @7%\n",
    ],
    ids=["tilde", "quote", "five tildes", "percent"],
)
def test_begin_inside_a_string_does_not_start_a_component(tmp_path: Path, body: str) -> None:
    tp2 = parse_components(tmp_path, f"BEGIN @1 DESIGNATED 10\n{body}BEGIN @2 DESIGNATED 20\n")

    assert [component.designated for component in tp2.components] == ["10", "20"]


@pytest.mark.parametrize(
    "code",
    [
        "OUTER_SPRINT url %http://example.org% PRINT ~x~",
        "PRINT ~~~~~a ~ b // c~~~~~ PRINT ~x~",
        'PRINT ~it\'s~ PRINT "a /* b" PRINT ~x~',
    ],
    ids=["percent", "five tildes", "tilde and quote"],
)
def test_comment_marker_inside_a_string_is_kept(code: str) -> None:
    assert strip_comments(code) == code


def test_apostrophe_does_not_hide_a_comment() -> None:
    code = "OUTER_SPRINT name mod's // the name\nPRINT ~it's done~"

    assert strip_comments(code) == "OUTER_SPRINT name mod's \nPRINT ~it's done~"


def test_version_is_read_from_the_code_and_not_from_a_string(tmp_path: Path) -> None:
    tp2 = parse_components(
        tmp_path, "PRINT ~GAME VERSION 2 needed~\nVERSION ~v5.0~\nBEGIN @1 DESIGNATED 10\n"
    )

    assert tp2.version == "5.0"
