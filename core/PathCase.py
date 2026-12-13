"""Paths found with their real case on disk, as WeiDU finds them on every system.

On Windows the file system ignores case. Elsewhere a name the application
derives from a mod (its TP2 name, kept in lowercase) may differ in case from
the file the archive holds: the real spelling is looked up in the folder
listing, as WeiDU does on Linux (fcase), without any case-insensitive file
system.
"""

from __future__ import annotations

import logging
from pathlib import Path, PurePosixPath, PureWindowsPath

logger = logging.getLogger(__name__)

# Folder listings kept to find paths regardless of case, across lookups
FOLDER_LISTINGS_CACHE_SIZE = 4096


class CaseInsensitivePathFinder:
    """Finds paths regardless of case, listing each folder once.

    Names absent with their own case are looked for in the listing of their
    folder. TP2 files look for many files that do not exist (generated at
    install time, or for another game) in a game folder that may hold
    thousands of mods: listing it again for each would dominate the parse.
    The listings are shared by all finders, each kept while the modification
    time of its folder, which an added or removed entry changes, is the same.
    """

    # Folder -> (modification time, lowercase name -> first spelling)
    _listings: dict[Path, tuple[int, dict[str, str]]] = {}

    def find(self, root: Path, relative: str) -> Path | None:
        """Find relative under root, matching each name regardless of case.

        Returns:
            The path under root with the spelling found on disk, or None if
            it does not exist, is absolute or cannot be reached (a name
            Windows rejects, an unreadable folder)
        """
        parts = PurePosixPath(relative.replace("\\", "/")).parts
        if not parts or parts[0] == "/" or PureWindowsPath(relative).drive:
            return None

        path = root
        try:
            for part in parts:
                candidate = path / part
                if not candidate.exists():
                    name = self._listing(path).get(part.lower())
                    if name is None:
                        return None
                    candidate = path / name
                path = candidate
        except OSError as error:
            logger.debug("Cannot reach %s under %s: %s", relative, root, error)
            return None

        return path

    def _listing(self, folder: Path) -> dict[str, str]:
        """Map the lowercase names of the entries of folder to their first spelling.

        Raises:
            OSError: If folder is not a readable folder
        """
        modified = folder.stat().st_mtime_ns
        cached = self._listings.get(folder)
        if cached is not None and cached[0] == modified:
            return cached[1]

        listing: dict[str, str] = {}
        for entry in folder.iterdir():
            listing.setdefault(entry.name.lower(), entry.name)

        if len(self._listings) >= FOLDER_LISTINGS_CACHE_SIZE:
            self._listings.clear()
        self._listings[folder] = (modified, listing)
        return listing


_finder = CaseInsensitivePathFinder()


def resolve_case(root: Path, relative: str) -> Path | None:
    """Path of relative under root with its real case on disk, None when absent."""
    return _finder.find(root, relative)


def resolve_case_or_keep(root: Path, relative: str) -> Path:
    """Path of relative under root with its real case, or as given when absent.

    For a file another program may already have written: its spelling is
    kept, the given one names it when it does not exist yet.
    """
    return resolve_case(root, relative) or root / relative
