"""L5: copy rules placing the files of a non-WeiDU archive, read without extracting it."""

from pathlib import Path, PurePosixPath
import tarfile
import zipfile

import pytest

from core.ArchiveExtractor import list_archive_files
from core.NonWeiDUCopyRules import CopyRule, declared_copy_rules, strip_wrappers

CONTENT = [
    PurePosixPath(path)
    for path in (
        "Gear/Override/a.itm",
        "Gear/Override/sub/b.itm",
        "Scripts/keep.bs",
        "deep/x/y.bs",
        "readme.txt",
    )
]


def planned(source: str, destination: str) -> list[tuple[str, str]]:
    return [
        (str(path), str(target)) for path, target in CopyRule(source, destination).plan(CONTENT)
    ]


def test_folder_rule_keeps_the_subfolders_of_its_files_whatever_the_case() -> None:
    assert planned("gear/override", "override") == [
        ("Gear/Override/a.itm", "override/a.itm"),
        ("Gear/Override/sub/b.itm", "override/sub/b.itm"),
    ]


def test_file_rule_copies_the_file_into_its_destination() -> None:
    assert planned("readme.txt", "") == [("readme.txt", "readme.txt")]


def test_pattern_rule_drops_the_folders_at_any_depth() -> None:
    assert planned("**/*.BS", "scripts") == [
        ("Scripts/keep.bs", "scripts/keep.bs"),
        ("deep/x/y.bs", "scripts/y.bs"),
    ]


def test_folder_rule_never_matches_a_folder_merely_sharing_its_prefix() -> None:
    assert planned("Gear/Over", "override") == []


def test_language_destination_names_the_language_folder_of_the_game() -> None:
    assert planned("readme.txt", "lang/{language}") == [
        ("readme.txt", "lang/%EE_LANGUAGE%/readme.txt")
    ]


@pytest.mark.parametrize(
    "names,stripped",
    [
        (["Pack/v1/a.itm", "Pack/v1/b/c.itm"], ["a.itm", "b/c.itm"]),
        (["Pack/override/a.itm"], ["override/a.itm"]),
        (["Pack/a.itm", "Other/b.itm"], ["Pack/a.itm", "Other/b.itm"]),
        (["a.itm"], ["a.itm"]),
    ],
)
def test_wrapping_folders_are_left_out_but_not_a_game_folder(
    names: list[str], stripped: list[str]
) -> None:
    assert [str(path) for path in strip_wrappers(map(PurePosixPath, names))] == stripped


def test_rules_are_read_from_std_components_and_muc_choices() -> None:
    rule = {"from": "/HD/", "to": "portraits/"}
    components = {
        "0": {"type": "std", "copy": [rule]},
        "1": {"type": "std"},
        "choice_0": {"type": "muc", "components": ["2"], "copy": {"2": [rule]}},
    }

    assert declared_copy_rules(components) == {
        "0": [CopyRule("HD", "portraits")],
        "2": [CopyRule("HD", "portraits")],
    }


def test_zip_and_tar_archives_are_listed_without_their_folders(tmp_path: Path) -> None:
    zip_path = tmp_path / "pack.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("Pack/", "")
        archive.writestr("Pack/override/a.itm", "a")
    tar_source = tmp_path / "a.itm"
    tar_source.write_text("a", encoding="utf-8")
    tar_path = tmp_path / "pack.tar.gz"
    with tarfile.open(tar_path, "w:gz") as archive:
        archive.add(tar_source, arcname="Pack/override/a.itm")

    assert list_archive_files(zip_path) == ("Pack/override/a.itm",)
    assert list_archive_files(tar_path) == ("Pack/override/a.itm",)


def test_unreadable_archive_is_not_listed(tmp_path: Path) -> None:
    path = tmp_path / "pack.tgz"
    path.write_bytes(b"not an archive")

    assert list_archive_files(path) is None
