"""Copy rules a non-WeiDU mod definition declares to place the files of its archive.

A rule names files of the archive content, once the folders wrapping the whole
archive are left out, and the game folder they are copied to. A folder or a
file keeps its path below the destination; a glob pattern drops it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

# Game folders kept as they are by the guessed placement, and never taken for a wrapping folder
NON_WEIDU_GAME_FOLDERS = frozenset(
    {"override", "music", "movies", "sounds", "scripts", "portraits", "characters", "data"}
)

# Placeholder of a rule destination standing for the language folder of an Enhanced Edition
GAME_LANGUAGE_PLACEHOLDER = "{language}"
# WeiDU variable holding the language folder of the game, set on Enhanced Editions
WEIDU_GAME_LANGUAGE = "%EE_LANGUAGE%"

# Characters marking a rule source as a glob pattern
_GLOB_CHARACTERS = frozenset("*?[")


@dataclass(frozen=True, slots=True)
class CopyRule:
    """Files of the archive content copied to a folder of the game.

    Attributes:
        source: Folder, file or glob pattern, relative to the archive content
        destination: Folder relative to the game folder, empty for the game folder itself
    """

    source: str
    destination: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CopyRule:
        """Rule as a definition declares it: {"from": ..., "to": ...}."""
        return cls(str(data["from"]).strip("/"), str(data["to"]).strip("/"))

    @property
    def is_glob(self) -> bool:
        return bool(_GLOB_CHARACTERS.intersection(self.source))

    def describe(self) -> str:
        """Rule as written in logs and messages."""
        return f"{self.source} -> {self.destination or '.'}"

    def plan(self, paths: Iterable[PurePosixPath]) -> list[tuple[PurePosixPath, PurePosixPath]]:
        """Files the rule copies, each with its destination relative to the game folder.

        Names are compared without case, as on the file systems the games run on.

        Args:
            paths: Files of the archive content, relative to it

        Returns:
            (file, destination) pairs, in the order of the paths
        """
        destination = PurePosixPath(
            self.destination.replace(GAME_LANGUAGE_PLACEHOLDER, WEIDU_GAME_LANGUAGE)
        )
        if self.is_glob:
            pattern = self.source.lower()
            return [
                (path, destination / path.name)
                for path in paths
                if PurePosixPath(path.as_posix().lower()).full_match(pattern)
            ]

        source_parts = tuple(part.lower() for part in PurePosixPath(self.source).parts)
        copies = []
        for path in paths:
            parts = path.parts
            if tuple(part.lower() for part in parts[: len(source_parts)]) != source_parts:
                continue
            # The source file itself, or a file below the source folder keeping its subfolders
            kept_parts = parts[len(source_parts) :] or (path.name,)
            copies.append((path, destination.joinpath(*kept_parts)))
        return copies


def declared_copy_rules(components: dict[str, Any]) -> dict[str, list[CopyRule]]:
    """Copy rules of a definition by component key: those of a std, those of each MUC choice.

    Args:
        components: Components of the definition, as stored
    """
    declared: dict[str, list[dict[str, Any]]] = {}
    for key, component in components.items():
        copy = component.get("copy") if isinstance(component, dict) else None
        if isinstance(copy, list):
            declared[key] = copy
        elif isinstance(copy, dict):
            declared.update(copy)

    return {
        key: [CopyRule.from_dict(rule) for rule in rules] for key, rules in declared.items()
    }


def strip_wrappers(paths: Iterable[PurePosixPath]) -> list[PurePosixPath]:
    """Paths without the folders wrapping all of them, a game folder being content.

    Args:
        paths: Files of an archive, relative to its root

    Returns:
        The same files, relative to the innermost folder holding them all
    """
    stripped = list(paths)
    while stripped and all(len(path.parts) > 1 for path in stripped):
        wrapper = stripped[0].parts[0]
        if wrapper.lower() in NON_WEIDU_GAME_FOLDERS or any(
            path.parts[0] != wrapper for path in stripped
        ):
            break
        stripped = [PurePosixPath(*path.parts[1:]) for path in stripped]
    return stripped
