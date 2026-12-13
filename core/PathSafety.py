"""Path safety checks shared by backups, extraction and folder configuration."""

from collections.abc import Iterator
from dataclasses import dataclass
import os
from pathlib import Path, PurePosixPath
import stat

from core.TranslationManager import tr


class UnsafePathError(RuntimeError):
    """A link, a junction or a special file met where only real entries are allowed."""

    def __init__(self, path: Path, *, is_link: bool) -> None:
        super().__init__(tr("backup_manager.error.unsafe_path"))
        self.path: Path = path
        self.is_link: bool = is_link


@dataclass(frozen=True, slots=True)
class TreeEntry:
    """A real directory or regular file met by a safe walk."""

    path: Path
    relative: str  # POSIX path from the walked root
    is_dir: bool
    size: int = 0
    mtime_ns: int = 0


class PathSafety:
    """Reject links and overlapping roots before filesystem operations."""

    @classmethod
    def reject_links(cls, path: Path) -> None:
        for item in (path, *path.parents):
            cls.reject_link(item)

    @classmethod
    def reject_links_below(cls, root: Path, relative: str) -> None:
        """Check every part of ``relative`` under a root whose own chain was checked."""
        path = root
        for part in PurePosixPath(relative).parts:
            path = path / part
            cls.reject_link(path)

    @staticmethod
    def reject_link(path: Path) -> None:
        """Check only the path itself, for walks that already checked its parents."""
        if path.is_symlink() or path.is_junction():
            raise UnsafePathError(path, is_link=True)

    @classmethod
    def independent_paths(cls, first: Path, second: Path) -> None:
        cls.reject_links(first)
        cls.reject_links(second)
        first, second = first.resolve(), second.resolve()
        if first.is_relative_to(second) or second.is_relative_to(first):
            raise RuntimeError(tr("backup_manager.error.unsafe_path"))

    @staticmethod
    def walk_regular(root: Path) -> Iterator[TreeEntry]:
        """Yield every directory and regular file under ``root``, top-down.

        The caller checks ``root`` itself. All entries of a directory are checked, in
        name order, before the walk descends into it: an entry only needs its own check.
        Link and type come from the listing, files are stat'ed once. A listing error is
        raised (``OSError``): an unreadable subtree never passes for an empty one.
        """
        pending: list[tuple[Path, str]] = [(root, "")]
        while pending:
            directory, prefix = pending.pop()
            with os.scandir(directory) as listing:
                children = list(listing)

            for child in sorted(children, key=lambda item: item.name):
                path = directory / child.name
                if child.is_symlink() or child.is_junction():
                    raise UnsafePathError(path, is_link=True)
                if child.is_dir(follow_symlinks=False):
                    yield TreeEntry(path, prefix + child.name, is_dir=True)
                    continue
                status = path.lstat()
                if not stat.S_ISREG(status.st_mode):
                    raise UnsafePathError(path, is_link=False)
                yield TreeEntry(
                    path, prefix + child.name, False, status.st_size, status.st_mtime_ns
                )

            # Subdirectories are descended in listing order, as Path.walk did.
            subdirectories = [
                (directory / child.name, f"{prefix}{child.name}/")
                for child in children
                if child.is_dir(follow_symlinks=False)
            ]
            pending.extend(reversed(subdirectories))
