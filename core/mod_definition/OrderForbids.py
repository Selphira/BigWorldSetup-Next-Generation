"""FORBID_COMPONENT declarations that mean an installation order, not an incompatibility.

WeiDU refuses a component whose FORBID_COMPONENT target is already installed:
the TP2 only says that the source must not be installed after the target.
Most mods use it for components that cannot live together, some to make sure
they are installed first (every mod forbidding EET_end, for instance). The
TP2 does not tell them apart, so the maintainer lists the second ones in a
file read by mod_sync.

File format::

    {"forbid_as_order": [
        {"target": "eet_end"},
        {"source": "c#endlessbg1(0)", "target": "transitions(0)"}
    ]}

Each side is a mod, optionally followed by its component numbers; a side
without numbers covers every component, a missing source covers every mod.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from core.ComponentRequirement import ComponentTarget
from core.mod_definition.MaintainerList import EntrySide, read_entries

ENTRIES_KEY = "forbid_as_order"


@dataclass(frozen=True, slots=True)
class OrderForbid:
    """A FORBID_COMPONENT of a source towards a target that means "source before target"."""

    target: EntrySide
    source: EntrySide | None = None

    def covers(self, mod: str, component: str, target: ComponentTarget) -> bool:
        if self.source is not None and not self.source.covers(mod, component):
            return False
        return self.target.covers(target.tp2, target.component or "")


class OrderForbids:
    """The FORBID_COMPONENT declarations turned into order rules."""

    def __init__(self, entries: tuple[OrderForbid, ...] = ()) -> None:
        self._entries = entries

    @classmethod
    def load(cls, path: Path) -> OrderForbids:
        """Read the maintainer file; a missing or unreadable file lists nothing."""
        return cls(read_entries(path, ENTRIES_KEY, cls._read_entry))

    @staticmethod
    def _read_entry(raw_entry: object) -> OrderForbid | None:
        if not isinstance(raw_entry, dict):
            return None

        target = EntrySide.parse(raw_entry.get("target"))
        raw_source = raw_entry.get("source")
        if raw_source is None:
            return OrderForbid(target) if target else None

        source = EntrySide.parse(raw_source)
        return OrderForbid(target, source) if target and source else None

    def means_order(self, mod: str, component: str, target: ComponentTarget) -> bool:
        """Tell whether the component of a mod forbidding a target must just be installed first.

        Args:
            mod: Normalized tp2 name of the mod declaring the FORBID_COMPONENT
            component: Number of the declaring component
            target: Forbidden component
        """
        return any(entry.covers(mod, component, target) for entry in self._entries)
