"""Common result of checking a mod's download source for a new publication.

Provider adapters (GitHub, Weasel Mods, Gibberlings3, Nexus Mods) describe what
they observed; the orchestrator alone decides whether to download and apply it.
A check keeps three dimensions apart, so that, for instance, a certain update
whose download must stay manual remains representable:

- the consultation outcome: did the provider answer?
- the update finding: what does the answer prove?
- the acquisition: can the selected archive be downloaded automatically?
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class SourceProvider(Enum):
    """Host a mod is checked on."""

    GITHUB = "github"
    WEASEL = "weasel"
    GIBBERLINGS3 = "g3"
    NEXUS = "nexus"


class ConsultationOutcome(Enum):
    """Whether the provider was consulted."""

    SUCCEEDED = "succeeded"
    DEFERRED = "deferred"  # checked too recently, or rate limited
    FAILED = "failed"  # network error, unexpected page, missing field


class UpdateFinding(Enum):
    """What a consultation proves about the publication."""

    UNCHANGED = "unchanged"
    NEW_PUBLICATION = "new_publication"  # another version or publication identity
    CONTENT_CHANGED = "content_changed"  # same publication, different archive content
    UNDETERMINED = "undetermined"


class Acquisition(Enum):
    """How the selected archive can be obtained."""

    AUTOMATIC = "automatic"
    MANUAL = "manual"  # e.g. Nexus Mods without a usable key
    UNAVAILABLE = "unavailable"


class EvidenceKind(Enum):
    """Kinds of evidence, from the most to the least authoritative."""

    VERSION = "version"
    PUBLICATION_ID = "publication_id"
    FILE_ID = "file_id"
    HTTP_VALIDATOR = "http_validator"
    SHA256 = "sha256"
    FILENAME = "filename"
    SIZE = "size"
    PAGE_DATE = "page_date"


class Certainty(Enum):
    """How much a piece of evidence proves."""

    CONCLUSIVE = "conclusive"
    HINT = "hint"  # only a reason to look closer


@dataclass(frozen=True, slots=True)
class SourceIdentity:
    """Stable identity of a checked source; its cache key changes with it.

    Attributes:
        provider: Host of the source
        reference: Provider reference ("owner/repo", canonical page URL,
            "game_domain/mod_id")
        selection: Variant followed within the source, when several exist
    """

    provider: SourceProvider
    reference: str
    selection: str | None = None

    @property
    def cache_key(self) -> str:
        """Key of the check state: another source or variant is checked anew."""
        key = f"{self.provider.value}:{self.reference}"
        return f"{key}#{self.selection}" if self.selection else key


@dataclass(frozen=True, slots=True)
class AnnouncedVersion:
    """Version as published by the source, never normalized in place.

    Attributes:
        label: Version exactly as displayed by the source
        origin: Where it was read (e.g. "weasel:packageinfo", "github:tag")
    """

    label: str
    origin: str


@dataclass(frozen=True, slots=True)
class CandidateFile:
    """Archive a source offers for the checked publication.

    Attributes:
        filename: Archive name, when the source gives it
        download_url: Stable link to store in the catalogue; never a signed
            or temporary URL, resolved at download time instead
        file_id: Provider identity of this file, when it has one
        size: Size announced by the source, in bytes
        platforms: Platforms the file is meant for (empty: all)
    """

    filename: str | None = None
    download_url: str | None = None
    file_id: str | None = None
    size: int | None = None
    platforms: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ChangeEvidence:
    """One observation compared with the applied definition."""

    kind: EvidenceKind
    certainty: Certainty
    observed: str
    applied: str | None = None

    @property
    def shows_change(self) -> bool:
        return self.observed != self.applied


@dataclass(frozen=True, slots=True)
class SourceCheck:
    """Result of checking one source of one mod.

    Invariants:
        - only a successful consultation can establish a finding;
        - a finding other than UNDETERMINED rests on conclusive evidence:
          a change proved by at least one of them, or none of them changed;
        - the selected file is one of the candidates.
    """

    identity: SourceIdentity
    outcome: ConsultationOutcome
    finding: UpdateFinding
    acquisition: Acquisition
    explanation: str = ""
    version: AnnouncedVersion | None = None
    publication_id: str | None = None
    candidates: tuple[CandidateFile, ...] = ()
    selected: CandidateFile | None = None
    evidence: tuple[ChangeEvidence, ...] = ()

    def __post_init__(self) -> None:
        if self.outcome is not ConsultationOutcome.SUCCEEDED:
            if self.finding is not UpdateFinding.UNDETERMINED:
                raise ValueError(f"A {self.outcome.value} check cannot establish a finding")
        elif self.finding is not UpdateFinding.UNDETERMINED:
            self._check_finding_evidence()

        if self.selected is not None and self.selected not in self.candidates:
            raise ValueError("The selected file must be one of the candidates")

    @property
    def is_update(self) -> bool:
        """Tell whether the source published something the catalogue lacks."""
        return self.finding in (UpdateFinding.NEW_PUBLICATION, UpdateFinding.CONTENT_CHANGED)

    def _check_finding_evidence(self) -> None:
        conclusive = [item for item in self.evidence if item.certainty is Certainty.CONCLUSIVE]
        if not conclusive:
            raise ValueError(f"A {self.finding.value} finding needs conclusive evidence")

        proves_change = any(item.shows_change for item in conclusive)
        if proves_change != self.is_update:
            raise ValueError(
                f"The conclusive evidence contradicts a {self.finding.value} finding"
            )
