"""L5: DirectoryMerger never loses the original destination."""

import errno
import os
from pathlib import Path
import shutil

import pytest

from core.DirectoryMerger import DirectoryMerger, MergeResult

ITEM = "item"


class Layout:
    """Source and destination trees of a merge, with one conflicting item."""

    def __init__(self, root: Path) -> None:
        self.source = root / "source"
        self.destination = root / "destination"
        self.source.mkdir()
        self.destination.mkdir()

    @property
    def source_item(self) -> Path:
        return self.source / ITEM

    @property
    def target(self) -> Path:
        return self.destination / ITEM

    def new_file(self) -> None:
        self.source_item.write_text("new")

    def new_directory(self) -> None:
        self.source_item.mkdir()
        (self.source_item / "new.txt").write_text("new")
        (self.source_item / "shared.txt").write_text("new")

    def old_file(self) -> None:
        self.target.write_text("old")

    def old_directory(self) -> None:
        self.target.mkdir()
        (self.target / "old.txt").write_text("old")
        (self.target / "shared.txt").write_text("old")

    def merge(self) -> MergeResult:
        return DirectoryMerger().merge_directories(self.source, self.destination)

    def destination_names(self) -> set[str]:
        return {path.name for path in self.destination.iterdir()}


def tree(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): path.read_text()
        for path in folder.rglob("*")
        if path.is_file()
    }


OLD_TREE = {"old.txt": "old", "shared.txt": "old"}
NEW_TREE = {"new.txt": "new", "shared.txt": "new"}


@pytest.fixture
def layout(tmp_path: Path) -> Layout:
    return Layout(tmp_path)


def other_volume(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every rename out of its own folder fail as it does across volumes."""
    real_replace = os.replace

    def replace(source: str | os.PathLike[str], destination: str | os.PathLike[str]) -> None:
        if Path(source).parent != Path(destination).parent:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real_replace(source, destination)

    monkeypatch.setattr("core.DirectoryMerger.os.replace", replace)


# ----------------------------------------------------------------------
# Destination absent: the item is simply moved
# ----------------------------------------------------------------------


def test_absent_file_is_moved(layout: Layout) -> None:
    layout.new_file()

    result = layout.merge()

    assert result.success and result.moved_files == 1
    assert layout.target.read_text() == "new"
    assert not layout.source.exists()


def test_absent_directory_is_moved(layout: Layout) -> None:
    layout.new_directory()

    result = layout.merge()

    assert result.success and result.moved_dirs == 1
    assert tree(layout.target) == NEW_TREE
    assert not layout.source.exists()


# ----------------------------------------------------------------------
# Existing item of the same type
# ----------------------------------------------------------------------


def test_replaced_file_is_traced(layout: Layout) -> None:
    layout.new_file()
    layout.old_file()

    result = layout.merge()

    assert result.success and result.moved_files == 1
    assert result.overwritten_paths == [layout.target]
    assert layout.target.read_text() == "new"
    assert layout.destination_names() == {ITEM}


def test_merged_directory_combines_contents(layout: Layout) -> None:
    layout.new_directory()
    layout.old_directory()

    result = layout.merge()

    assert result.success
    assert tree(layout.target) == {"old.txt": "old", "new.txt": "new", "shared.txt": "new"}
    assert result.overwritten_paths == [layout.target / "shared.txt"]


# ----------------------------------------------------------------------
# Item of another type at the destination
# ----------------------------------------------------------------------


def test_file_over_directory_is_a_failure(layout: Layout) -> None:
    layout.new_file()
    layout.old_directory()

    result = layout.merge()

    assert not result.success
    assert tree(layout.target) == OLD_TREE
    assert layout.destination_names() == {ITEM}


def test_directory_over_file_is_a_failure(layout: Layout) -> None:
    layout.new_directory()
    layout.old_file()

    result = layout.merge()

    assert not result.success
    assert layout.target.read_text() == "old"
    assert layout.destination_names() == {ITEM}


# ----------------------------------------------------------------------
# Injected failures leave the original destination intact
# ----------------------------------------------------------------------


def test_failed_file_replacement_keeps_both_files(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout.new_file()
    layout.old_file()

    def locked_replace(*_args: object, **_kwargs: object) -> None:
        raise PermissionError("locked")

    monkeypatch.setattr("core.DirectoryMerger.os.replace", locked_replace)
    result = layout.merge()

    assert not result.success and result.overwritten_paths == []
    assert layout.target.read_text() == "old"
    assert layout.source_item.read_text() == "new"
    assert layout.destination_names() == {ITEM}


def test_failed_copy_across_volumes_keeps_destination(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout.new_file()
    layout.old_file()

    def partial_copy(source: str, destination: str, **_kwargs: object) -> None:
        Path(destination).write_text("partial")
        raise OSError("disk full")

    other_volume(monkeypatch)
    monkeypatch.setattr("core.DirectoryMerger.shutil.copy2", partial_copy)
    result = layout.merge()

    assert not result.success
    assert layout.target.read_text() == "old"
    assert layout.source_item.read_text() == "new"
    assert layout.destination_names() == {ITEM}


def test_copy_across_volumes_replaces_file(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout.new_file()
    layout.old_file()

    other_volume(monkeypatch)
    result = layout.merge()

    assert result.success and result.overwritten_paths == [layout.target]
    assert layout.target.read_text() == "new"
    assert layout.destination_names() == {ITEM}
    assert not layout.source.exists()


def test_unremovable_source_does_not_fail_completed_merge(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout.new_file()
    real_rmtree = shutil.rmtree

    def locked_source(path: str | os.PathLike[str], *args: object, **kwargs: object) -> None:
        if Path(path) == layout.source:
            raise PermissionError("locked")
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr("core.DirectoryMerger.shutil.rmtree", locked_source)
    result = layout.merge()

    assert result.success
    assert layout.target.read_text() == "new"
