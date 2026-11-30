"""Reading an exported selection and checking the answers of its SUB prompts."""

import json
from pathlib import Path

import pytest

from core.ComponentReference import ComponentReference, IndexManager
from core.SelectionImport import SelectionImport


def ref(value: str) -> ComponentReference:
    return ComponentReference.from_string(value)


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ({"catalogue_revision": "abc", "components": ["a:0"]}, (["a:0"], "abc")),
        ({"components": ["a:0"]}, (["a:0"], None)),
        (["a:0", "b:0"], (["a:0", "b:0"], None)),
    ],
    ids=["exported selection", "without revision", "bare list of an older version"],
)
def test_load_reads_references_and_revision(
    tmp_path: Path, content: object, expected: tuple[list[str], str | None]
) -> None:
    path = tmp_path / "selection.json"
    path.write_text(json.dumps(content), encoding="utf-8")

    assert SelectionImport.load(path) == expected


def test_load_refuses_a_file_without_components(tmp_path: Path) -> None:
    path = tmp_path / "selection.json"
    path.write_text(json.dumps({"catalogue_revision": "abc"}), encoding="utf-8")

    with pytest.raises(KeyError):
        SelectionImport.load(path)


def test_selected_prompt_needs_one_of_its_answers() -> None:
    indexes = IndexManager.get_indexes()
    prompt, first, second = ref("demo:1.1"), ref("demo:1.1.A"), ref("demo:1.1.B")
    indexes.register_parent_child(prompt, [first, second])

    indexes.select(prompt)
    assert indexes.has_unanswered_sub()

    indexes.select(second)
    assert not indexes.has_unanswered_sub()
