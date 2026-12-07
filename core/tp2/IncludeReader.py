"""Files a TP2 includes, found regardless of case as WeiDU on Windows."""

from __future__ import annotations

import logging
from pathlib import Path, PurePosixPath, PureWindowsPath
import platform

from core.ComponentRequirement import normalize_tp2_name
from core.File import safe_read
from core.tp2.Tokenizer import Token, Tokenizer, strip_comments

logger = logging.getLogger(__name__)

# Folder listings kept to find TP2 files regardless of case, across parses
TP2_FOLDER_LISTINGS_CACHE_SIZE = 4096

OS_CODE_MAP: dict[str, str] = {
    "Windows": "win32",
    "Darwin": "osx",
}
DEFAULT_OS_CODE: str = "unix"

_WEIDU_OS_NAME: str = "WEIDU_OS"
_MOD_FOLDER_NAME: str = "MOD_FOLDER"


def get_os_code() -> str:
    """Return the WEIDU_OS value of the current system: win32, osx or unix."""
    return OS_CODE_MAP.get(platform.system(), DEFAULT_OS_CODE)


class CaseInsensitivePathFinder:
    """Finds paths regardless of case as WeiDU on Windows, listing each folder once.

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
            The resolved path, or None if it does not exist, is absolute or
            cannot be reached (a name Windows rejects, an unreadable folder)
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

            return path.resolve()
        except OSError as error:
            logger.debug("Cannot reach %s under %s: %s", relative, root, error)
            return None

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

        if len(self._listings) >= TP2_FOLDER_LISTINGS_CACHE_SIZE:
            self._listings.clear()
        self._listings[folder] = (modified, listing)
        return listing


class IncludeReader:
    """Finds and reads the files the components of a TP2 include.

    WeiDU runs from the game folder: an included path is relative to it, and
    %MOD_FOLDER% names the mod folder inside it. The TP2 lies either in the
    mod folder (mymod/setup-mymod.tp2), or beside it in the game folder
    (setup-mymod.tp2 next to mymod/).
    """

    def __init__(self, tp2_dir: Path | None, tp2_name: str) -> None:
        """Initialize the reader of a TP2.

        Args:
            tp2_dir: Folder of the TP2, None when it was not read from disk
            tp2_name: Name of the TP2, with or without its setup- prefix
        """
        mod_name = normalize_tp2_name(tp2_name)
        self.game_dir: Path | None = None
        # Without the folder, the mod folder is taken to be named after the mod.
        self.variables: dict[str, str] = {
            _WEIDU_OS_NAME: get_os_code(),
            _MOD_FOLDER_NAME: mod_name,
        }
        self._tokenizer = Tokenizer()
        self._tokens: dict[Path, list[Token]] = {}
        self._path_finder = CaseInsensitivePathFinder()
        self._found: dict[str, Path | None] = {}

        if tp2_dir is None:
            return

        tp2_dir = tp2_dir.resolve()
        mod_dir = None
        if tp2_dir.name.lower() != mod_name:
            mod_dir = self._path_finder.find(tp2_dir, mod_name)

        if mod_dir is not None and mod_dir.is_dir():
            self.game_dir = tp2_dir
        else:
            self.game_dir, mod_dir = tp2_dir.parent, tp2_dir
        self.variables[_MOD_FOLDER_NAME] = mod_dir.name

    def find(self, path_text: str) -> Path | None:
        """Find the file an INCLUDE or a LANGUAGE names, its variables already expanded.

        Returns:
            The resolved file path, or None if there is no such file
        """
        if self.game_dir is None:
            return None
        if path_text not in self._found:
            path = self._path_finder.find(self.game_dir, path_text)
            self._found[path_text] = path if path is not None and path.is_file() else None
        return self._found[path_text]

    def read_tokens(self, path: Path) -> list[Token]:
        """Tokenize an included file once, without its comments.

        Raises:
            OSError: If the file cannot be read
        """
        if path not in self._tokens:
            self._tokens[path] = self._tokenizer.tokenize(strip_comments(safe_read(path)))
        return self._tokens[path]

    def describe(self, path: Path) -> str:
        """Return the path of an included file relative to the game folder."""
        if self.game_dir is not None and path.is_relative_to(self.game_dir):
            return path.relative_to(self.game_dir).as_posix()
        return path.as_posix()
