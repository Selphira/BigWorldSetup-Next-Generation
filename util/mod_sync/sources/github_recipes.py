"""Pinned mods: downloaded from a GitHub commit rather than from their latest release,
or from an archive link chosen by hand whatever their sources publish."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
import json
import logging
from pathlib import Path
import re

from util.mod_sync.processors.github_processor import GitHubCommit

logger = logging.getLogger(__name__)

# Abbreviated commit hash shown in versions ("master@a1b2c3d")
SHORT_SHA_LENGTH = 7

# A pin reference: "branch", "sha" or "branch@sha"
COMMIT_SHA_PATTERN = re.compile(r"^[0-9a-fA-F]{7,40}$")
REF_SEPARATOR = "@"
REPOSITORY_SEPARATOR = "#"

# Stored mode of a mod pinned to an archive link rather than to a commit
DIRECT_PIN_MODE = "direct"

# Reference of a commit in a stored version: "master@a1b2c3d" or "4.5.1 (master@a1b2c3d)"
_REFERENCE = rf"[^\s@()]+{REF_SEPARATOR}[0-9a-f]{{{SHORT_SHA_LENGTH}}}"
STORED_REFERENCE_PATTERN = re.compile(
    rf"(?P<alone>{_REFERENCE})|.+ \((?P<after_tp2>{_REFERENCE})\)"
)


def stored_reference(version: object) -> str | None:
    """Return the commit reference a stored version shows, if any.

    A mod downloaded from a commit is versioned by its reference, after the
    TP2 version when there is one.
    """
    if not isinstance(version, str):
        return None
    match = STORED_REFERENCE_PATTERN.fullmatch(version)
    if match is None:
        return None
    return match["alone"] or match["after_tp2"]


class RecipeMode(Enum):
    """How the commit of a pinned mod is chosen."""

    BRANCH = "branch"  # follows the last commit of a branch
    COMMIT = "commit"  # stays on a commit chosen by hand


@dataclass(frozen=True, slots=True)
class GitHubRecipe:
    """Commit a mod is downloaded from, and how it moves."""

    mode: RecipeMode
    commit: str
    date: datetime
    branch: str | None = None
    repository: str | None = None

    @property
    def version(self) -> str:
        return f"{self.branch or 'commit'}{REF_SEPARATOR}{self.commit[:SHORT_SHA_LENGTH]}"

    @property
    def reference(self) -> str:
        """Pin reference designating this recipe again, as given to pin the mod."""
        if self.mode is RecipeMode.BRANCH:
            ref = self.branch or self.commit
        elif self.branch:
            ref = f"{self.branch}{REF_SEPARATOR}{self.commit}"
        else:
            ref = self.commit
        return f"{self.repository}{REPOSITORY_SEPARATOR}{ref}" if self.repository else ref

    def moved_to(self, commit: GitHubCommit) -> GitHubRecipe:
        return replace(self, commit=commit.sha, date=commit.date)

    @staticmethod
    def parse_ref(ref: str) -> tuple[str | None, str | None]:
        """Split a pin reference into (branch, commit); either may be missing."""
        branch, separator, commit = ref.partition(REF_SEPARATOR)
        if separator:
            return branch or None, commit or None
        if COMMIT_SHA_PATTERN.match(ref):
            return None, ref
        return ref, None

    def to_json(self) -> dict[str, str]:
        data = {"mode": self.mode.value, "commit": self.commit, "date": self.date.isoformat()}
        if self.branch:
            data["branch"] = self.branch
        if self.repository:
            data["repository"] = self.repository
        return data

    @classmethod
    def from_json(cls, data: dict[str, str]) -> GitHubRecipe:
        return cls(
            mode=RecipeMode(data["mode"]),
            commit=data["commit"],
            date=datetime.fromisoformat(data["date"]),
            branch=data.get("branch"),
            repository=data.get("repository"),
        )


@dataclass(frozen=True, slots=True)
class DirectPin:
    """Archive link a mod is downloaded from as is, whatever its sources publish.

    Attributes:
        url: Link of the archive, on GitHub or any other host
    """

    url: str

    @property
    def reference(self) -> str:
        """Pin reference designating this archive link again, as given to pin the mod."""
        return self.url

    def to_json(self) -> dict[str, str]:
        return {"mode": DIRECT_PIN_MODE, "url": self.url}

    @classmethod
    def from_json(cls, data: dict[str, str]) -> DirectPin:
        return cls(url=data["url"])


class GitHubRecipes:
    """Maintainer file of the pinned mods: GitHub commit or archive link.

    The file stays outside ``data/``: it drives mod_sync only and is never
    published with the catalogue. Keys are lowercase tp2 names.
    """

    def __init__(self, recipes_path: Path):
        self.recipes_path = Path(recipes_path)
        self._recipes = self._load()

    def get(self, tp2_name: str) -> GitHubRecipe | None:
        """Return the GitHub commit a mod is pinned to, if any."""
        recipe = self._recipes.get(tp2_name.lower())
        return recipe if isinstance(recipe, GitHubRecipe) else None

    def direct_pin(self, tp2_name: str) -> DirectPin | None:
        """Return the archive link a mod is pinned to, if any."""
        recipe = self._recipes.get(tp2_name.lower())
        return recipe if isinstance(recipe, DirectPin) else None

    def reference(self, tp2_name: str) -> str | None:
        """Return the reference a mod is pinned with, commit or archive link, if any."""
        recipe = self._recipes.get(tp2_name.lower())
        return recipe.reference if recipe is not None else None

    def set(self, tp2_name: str, recipe: GitHubRecipe | DirectPin) -> None:
        """Record the pin of a mod, replacing any other one, and save the file."""
        self._recipes[tp2_name.lower()] = recipe
        self._save()

    def remove(self, tp2_name: str) -> bool:
        """Forget the recipe of a mod; tell whether it had one."""
        if self._recipes.pop(tp2_name.lower(), None) is None:
            return False
        self._save()
        return True

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _load(self) -> dict[str, GitHubRecipe | DirectPin]:
        """Load the recipes; an unreadable file stops the run rather than unpinning mods."""
        try:
            stored = json.loads(self.recipes_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

        try:
            return {
                tp2.lower(): (
                    DirectPin.from_json(data)
                    if data.get("mode") == DIRECT_PIN_MODE
                    else GitHubRecipe.from_json(data)
                )
                for tp2, data in stored.items()
            }
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            raise ValueError(f"Invalid GitHub recipe file {self.recipes_path}: {e}") from e

    def _save(self) -> None:
        stored = {tp2: recipe.to_json() for tp2, recipe in sorted(self._recipes.items())}
        self.recipes_path.parent.mkdir(parents=True, exist_ok=True)
        partial_path = self.recipes_path.with_suffix(".part")
        partial_path.write_text(json.dumps(stored, indent=2) + "\n", encoding="utf-8")
        partial_path.replace(self.recipes_path)
