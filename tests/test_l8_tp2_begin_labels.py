"""L8: a component starts at a BEGIN whose label is a bare word or touches it, not at a block BEGIN."""

from pathlib import Path

from core.tp2.WeiDUTp2Parser import WeiDUTp2Parser

BARE_WORD_TP2 = """BACKUP ~Mana_Caster/backup~
AUTHOR ~author~
LANGUAGE ~English~ ~english~ ~%MOD_FOLDER%/language/english/main.tra~

BEGIN Mana_Caster

ACTION_PHP_EACH spells AS file => _ BEGIN
ACTION_IF (GAME_IS_BG2EE OR GAME_IS_EET)
BEGIN
  LAF FIND_FREE_ANIM_SLOT RET slot END
END
ACTION_IF FILE_EXISTS_IN_GAME ~%file%~
BEGIN
  COPY_EXISTING ~%file%~ ~override~
END
ACTION_IF FILE_EXISTS_IN_GAME ~%file%~
BEGIN OUTER_SET stack = 20 END
END
"""

TOUCHING_LABELS_TP2 = """BACKUP ~SandrahNPC/backup~
AUTHOR ~author~

BEGIN~Sandrah Alternative Portrait~
DESIGNATED 10
ACTION_IF NOT FILE_EXISTS_IN_GAME ~CVSandr.dlg~ THEN BEGIN
  FAIL ~Sandrah is not installed~
END

BEGIN"Mikael Leger Sandrah Portrait"
DESIGNATED 11
"""


def component_labels(tmp_path: Path, content: str) -> dict[str, str | None]:
    tp2 = WeiDUTp2Parser(tmp_path).parse_string(content, "demo", None, tmp_path)
    return {component.designated: component.text for component in tp2.components}


def test_bare_word_label_is_one_component_despite_block_begins(tmp_path: Path) -> None:
    assert component_labels(tmp_path, BARE_WORD_TP2) == {"0": "Mana_Caster"}


def test_label_touching_begin_starts_a_component(tmp_path: Path) -> None:
    assert component_labels(tmp_path, TOUCHING_LABELS_TP2) == {
        "10": "Sandrah Alternative Portrait",
        "11": "Mikael Leger Sandrah Portrait",
    }
