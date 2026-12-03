"""Maintainer overrides of mod_sync, kept in one file outside ``data/``.

The file gathers the decisions taken by hand on given mods:

- ``pins``: mods downloaded from a GitHub commit or an archive link, written
  by the tool (see GitHubRecipes);
- ``ignored_lcc_entries``: LCC entries left out, by id, with the reason;
- ``names``: names replacing the LCC name of a mod, by tp2.

The last two sections are edited by hand only. The tool rewrites the pins
section alone and keeps the rest of the file as it is.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any

PINS_SECTION = "pins"
IGNORED_LCC_ENTRIES_SECTION = "ignored_lcc_entries"
NAMES_SECTION = "names"


class OverridesFile:
    """Reads the sections of the overrides file and rewrites one of them.

    A missing file has empty sections. An unreadable one raises ValueError:
    the run stops rather than going on without the decisions it holds, and
    the file is never overwritten.
    """

    def __init__(self, path: Path):
        self.path = Path(path)

    def section(self, name: str) -> dict[str, Any]:
        """Return a section of the file, empty when missing."""
        section = self._read().get(name, {})
        if not isinstance(section, dict):
            raise ValueError(f"Invalid section {name!r} in {self.path}: an object is expected")
        return section

    def write_section(self, name: str, content: dict[str, Any]) -> None:
        """Replace a section, the others staying as they are in the file."""
        overrides = self._read()
        overrides[name] = content

        self.path.parent.mkdir(parents=True, exist_ok=True)
        partial_path = self.path.with_suffix(".part")
        partial_path.write_text(
            json.dumps(overrides, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        partial_path.replace(self.path)

    def _read(self) -> dict[str, Any]:
        try:
            overrides = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            raise ValueError(f"Unreadable overrides file {self.path}: {e}") from e

        if not isinstance(overrides, dict):
            raise ValueError(f"Invalid overrides file {self.path}: an object is expected")
        return overrides


@dataclass(frozen=True, slots=True)
class LccOverrides:
    """Corrections of the LCC data decided by hand.

    Attributes:
        ignored_entry_ids: LCC entries left out, such as a port duplicating the
            tp2 of the entry describing the mod
        names: Name of a mod replacing the LCC one, by lowercase tp2
    """

    ignored_entry_ids: frozenset[int] = frozenset()
    names: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, overrides_file: OverridesFile) -> LccOverrides:
        """Read the LCC corrections of the overrides file.

        Raises:
            ValueError: The file or one of its LCC sections is invalid
        """
        ignored_entries = overrides_file.section(IGNORED_LCC_ENTRIES_SECTION)
        names = overrides_file.section(NAMES_SECTION)
        try:
            ignored_entry_ids = frozenset(int(entry_id) for entry_id in ignored_entries)
        except ValueError as e:
            raise ValueError(
                f"Invalid {IGNORED_LCC_ENTRIES_SECTION} in {overrides_file.path}: "
                f"LCC ids are expected: {e}"
            ) from e
        if not all(isinstance(name, str) and name.strip() for name in names.values()):
            raise ValueError(
                f"Invalid {NAMES_SECTION} in {overrides_file.path}: non-empty names are expected"
            )

        return cls(
            ignored_entry_ids=ignored_entry_ids,
            names={tp2.lower(): name.strip() for tp2, name in names.items()},
        )
