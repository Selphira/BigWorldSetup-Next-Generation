"""Turn the extracted archive of a non-WeiDU mod into a mod WeiDU can install and remove.

A non-WeiDU mod only ships files to drop into the game. Copying them directly
would overwrite game files for good: they are kept in a folder named after
the mod, next to a generated TP2 whose single component copies them. WeiDU
then backs up what they replace and restores it on uninstall.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path, PurePosixPath
import shutil

from constants import (
    NON_WEIDU_COMPONENT,
    NON_WEIDU_DEFAULT_FOLDER,
    NON_WEIDU_GAME_EXTENSIONS,
    NON_WEIDU_GAME_FOLDERS,
    NON_WEIDU_TP2_FALLBACK_AUTHOR,
    NON_WEIDU_TP2_HEADER,
    TP2_EXTENSION,
    WEIDU_STRING_DELIMITERS,
)
from core.Mod import Mod

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FileCopy:
    """One file copied by the generated TP2, both paths relative to the game folder."""

    source: PurePosixPath
    destination: PurePosixPath


class NonWeiDUPackager:
    """Gather the files of a non-WeiDU mod in its folder and write the TP2 copying them.

    Game folders found in the archive (override, portraits…) are copied as
    they are; every other file the game reads goes to override. Files the
    game does not read, such as readmes, stay in the mod folder only.
    """

    def __init__(self, mod: Mod) -> None:
        """
        Args:
            mod: Non-WeiDU mod whose TP2 name is its identifier
        """
        self._mod = mod

    def package(self, staging: Path) -> bool:
        """Move the extracted content into staging/<tp2>/ and write <tp2>.tp2 there.

        Args:
            staging: Directory holding the raw archive content

        Returns:
            False when the archive holds no file the game reads
        """
        mod_dir = self._gather(staging)

        copies = self._plan_copies(mod_dir)
        if not copies:
            logger.error("No game file in the archive of %s", self._mod.id)
            return False

        tp2_path = mod_dir / f"{self._mod.tp2}{TP2_EXTENSION}"
        tp2_path.write_text(self._script(copies), encoding="utf-8")
        logger.info("Wrote %s copying %d files", tp2_path.name, len(copies))
        return True

    # ------------------------------------------------------------------
    # Mod folder
    # ------------------------------------------------------------------

    def _gather(self, staging: Path) -> Path:
        """Move the archive content, without its wrapping folders, into the mod folder."""
        content_root = self._content_root(staging)
        mod_dir = staging / self._mod.tp2

        if content_root == staging:
            entries = list(staging.iterdir())
            mod_dir.mkdir()
            for entry in entries:
                shutil.move(entry, mod_dir / entry.name)
            return mod_dir

        wrapper = staging / content_root.relative_to(staging).parts[0]
        shutil.move(content_root, mod_dir)
        if wrapper != content_root:
            shutil.rmtree(wrapper)
        return mod_dir

    @staticmethod
    def _content_root(staging: Path) -> Path:
        """Innermost folder wrapping the whole archive, a game folder being content."""
        root = staging
        while True:
            entries = list(root.iterdir())
            if (
                len(entries) != 1
                or not entries[0].is_dir()
                or entries[0].name.lower() in NON_WEIDU_GAME_FOLDERS
            ):
                return root
            root = entries[0]

    # ------------------------------------------------------------------
    # Generated TP2
    # ------------------------------------------------------------------

    def _plan_copies(self, mod_dir: Path) -> list[FileCopy]:
        """Copies of the game files of the mod folder, in a stable order."""
        mod_folder = PurePosixPath(self._mod.tp2)
        copies: list[FileCopy] = []

        for path in sorted(mod_dir.rglob("*")):
            if not path.is_file():
                continue
            relative = PurePosixPath(path.relative_to(mod_dir).as_posix())
            if relative.suffix[1:].lower() not in NON_WEIDU_GAME_EXTENSIONS:
                logger.debug("Not copied by %s: %s", self._mod.id, relative)
                continue

            copies.append(FileCopy(mod_folder / relative, self._destination(relative)))
        return copies

    @staticmethod
    def _destination(relative: PurePosixPath) -> PurePosixPath:
        """Same place inside a game folder, else override."""
        top_folder = relative.parts[0].lower()
        if len(relative.parts) > 1 and top_folder in NON_WEIDU_GAME_FOLDERS:
            return PurePosixPath(top_folder, *relative.parts[1:])
        return PurePosixPath(NON_WEIDU_DEFAULT_FOLDER, relative.name)

    def _script(self, copies: list[FileCopy]) -> str:
        """TP2 of a single component copying every planned file."""
        author = ", ".join(self._mod.authors) or NON_WEIDU_TP2_FALLBACK_AUTHOR
        lines = [
            NON_WEIDU_TP2_HEADER,
            f"BACKUP {self._quote(f'weidu_external/backup/{self._mod.tp2}')}",
            f"AUTHOR {self._quote(author)}",
            "",
            f"BEGIN {self._quote(self._mod.name or self._mod.id)} DESIGNATED {NON_WEIDU_COMPONENT}",
        ]
        lines += [
            f"COPY {self._quote(str(copy.source))} {self._quote(str(copy.destination))}"
            for copy in copies
        ]
        return "\n".join(lines) + "\n"

    @staticmethod
    def _quote(text: str) -> str:
        """WeiDU string holding the text, whatever delimiters it contains."""
        delimiter = next(
            (delimiter for delimiter in WEIDU_STRING_DELIMITERS if delimiter not in text),
            WEIDU_STRING_DELIMITERS[-1],
        )
        return f"{delimiter}{text}{delimiter}"
