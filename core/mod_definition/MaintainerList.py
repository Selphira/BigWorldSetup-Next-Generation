"""Lists of the maintainer read by mod_sync: JSON files of entries naming mods and components.

Each side of an entry is a mod, optionally followed by its component numbers:
"mod", "mod(1,2)", or a quoted mod name as in the rule notation.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
from pathlib import Path
import re

from core.atomic_io import read_json
from core.ComponentRequirement import normalize_tp2_name

logger = logging.getLogger(__name__)

SIDE_PATTERN = re.compile(
    r'^\s*(?:"([^"]+)"|([^()"]*[^()"\s]))\s*(?:\(\s*(\d+(?:\s*,\s*\d+)*)\s*\))?\s*$'
)


@dataclass(frozen=True, slots=True)
class EntrySide:
    """Components of a mod one side of an entry covers.

    Attributes:
        mod: Normalized tp2 name of the mod
        components: Component numbers covered, every component when empty
    """

    mod: str
    components: frozenset[str] = frozenset()

    @classmethod
    def parse(cls, notation: object) -> EntrySide | None:
        """Read 'mod', 'mod(1,2)' or '"mod"(1,2)', None for anything else."""
        match = SIDE_PATTERN.match(notation) if isinstance(notation, str) else None
        if match is None:
            return None

        quoted_mod, mod, numbers = match.groups()
        components = frozenset(
            number.strip() for number in (numbers or "").split(",") if number
        )
        return cls(normalize_tp2_name(quoted_mod or mod), components)

    def covers(self, mod: str, component: str) -> bool:
        return self.mod == mod and (not self.components or component in self.components)


def read_entries[T](
    path: Path, key: str, read_entry: Callable[[object], T | None]
) -> tuple[T, ...]:
    """Read the entries of a maintainer file; a missing or unreadable file lists nothing.

    Args:
        path: File of the maintainer
        key: Key of the list of entries
        read_entry: Builds an entry, or returns None when it is malformed
    """
    try:
        raw_entries = read_json(path).get(key) or []
    except FileNotFoundError:
        logger.info(f"No maintainer list at {path}")
        return ()
    except (OSError, ValueError, AttributeError) as e:
        logger.error(f"Unreadable maintainer list {path}: {e}")
        return ()

    entries = []
    for index, raw_entry in enumerate(raw_entries):
        entry = read_entry(raw_entry)
        if entry is None:
            logger.warning(f"{path.name}: Entry {index} skipped, malformed: {raw_entry!r}")
            continue
        entries.append(entry)

    logger.debug(f"{path.name}: {len(entries)} entries read")
    return tuple(entries)
