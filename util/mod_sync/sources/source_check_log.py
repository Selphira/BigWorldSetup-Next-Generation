"""Date and source of the last successful check of each mod."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path

from util.mod_sync.models.source_check import SourceIdentity, SourceProvider

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _CheckEntry:
    source: str  # SourceIdentity.cache_key
    checked_at: datetime
    publication: str | None = None  # last publication applied from that source


class SourceCheckLog:
    """Remember when, and on which source, each mod was last checked, to space the checks out.

    Only checks a provider answered are recorded: a failed or rate limited
    check leaves the mod due. A check made on another source or variant (a
    new pin, another host) does not count. The log is written after each
    record, so an interrupted run keeps the checks already made.

    A provider whose definitions do not identify the publication (a Weasel
    Mods version, the TP2 one being stored) records the applied one with its
    check: it stays the reference while the source is not consulted again.
    """

    def __init__(self, log_path: Path, intervals: Mapping[SourceProvider, timedelta]):
        """Initialize the log.

        Args:
            log_path: JSON file {tp2 (lowercase): {"source": cache key,
                "checked_at": ISO date, "publication": applied publication (optional)}}
            intervals: Minimal delay between two checks, per provider (missing
                or zero: always check)
        """
        self.log_path = Path(log_path)
        self.intervals = dict(intervals)
        self._entries = self._load()

    def is_due(
        self, tp2_name: str, identity: SourceIdentity, now: datetime | None = None
    ) -> bool:
        """Tell whether a mod may be checked again on a source."""
        entry = self._entries.get(tp2_name.lower())
        if entry is None or entry.source != identity.cache_key:
            return True

        interval = self.intervals.get(identity.provider, timedelta(0))
        if interval <= timedelta(0):
            return True
        return (now or self._now()) - entry.checked_at >= interval

    def record(
        self,
        tp2_name: str,
        identity: SourceIdentity,
        now: datetime | None = None,
        publication: str | None = None,
    ) -> None:
        """Record a check the provider answered, with the publication applied, and save the log."""
        self._entries[tp2_name.lower()] = _CheckEntry(
            identity.cache_key, now or self._now(), publication
        )
        self._save()

    def applied_publication(self, tp2_name: str, identity: SourceIdentity) -> str | None:
        """Return the publication last applied from a source, if recorded for it."""
        entry = self._entries.get(tp2_name.lower())
        if entry is None or entry.source != identity.cache_key:
            return None
        return entry.publication

    def forget(self, tp2_name: str) -> None:
        """Make a mod due again, and save the log."""
        if self._entries.pop(tp2_name.lower(), None) is not None:
            self._save()

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _load(self) -> dict[str, _CheckEntry]:
        try:
            stored = json.loads(self.log_path.read_text(encoding="utf-8"))
            return {
                tp2: _CheckEntry(
                    entry["source"],
                    datetime.fromisoformat(entry["checked_at"]),
                    entry.get("publication"),
                )
                for tp2, entry in stored.items()
            }
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError, AttributeError, KeyError) as e:
            logger.warning(
                f"Unreadable source check log {self.log_path}, every mod is due: {e}"
            )
            return {}

    def _save(self) -> None:
        stored = {tp2: self._serialize(entry) for tp2, entry in sorted(self._entries.items())}
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            partial_path = self.log_path.with_suffix(".part")
            partial_path.write_text(json.dumps(stored, indent=2), encoding="utf-8")
            partial_path.replace(self.log_path)
        except OSError as e:
            logger.error(f"Could not save source check log {self.log_path}: {e}")

    @staticmethod
    def _serialize(entry: _CheckEntry) -> dict[str, str]:
        stored = {"source": entry.source, "checked_at": entry.checked_at.isoformat()}
        if entry.publication is not None:
            stored["publication"] = entry.publication
        return stored

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)
