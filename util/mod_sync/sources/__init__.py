"""Data sources for mod synchronization.

This package contains extractors for different data sources:
- LCCSource: LCC database (lcc-docs)
- TP2Source: WeiDU TP2 files
- IniSource: Mod INI configuration files
- ArchiveSource: Archive download and hash calculation
- GitHubSource: Latest GitHub release as file entries
- GitHubRecipes: Mods pinned to a GitHub commit or to an archive link
- SourceCheckLog: Spacing of the source checks of each mod
- WeaselSource: Publication of a Weasel Mods package page
"""

from core.mod_definition.IniSource import IniData, IniSource
from core.mod_definition.Tp2Source import TP2Source
from util.mod_sync.sources.archive_source import ArchiveFile, ArchiveSource
from util.mod_sync.sources.github_recipes import (
    DirectPin,
    GitHubRecipe,
    GitHubRecipes,
    RecipeMode,
)
from util.mod_sync.sources.github_source import (
    GitHubPinError,
    GitHubPinnedUpdate,
    GitHubSource,
    GitHubUpdate,
)
from util.mod_sync.sources.lcc_source import LCCSource
from util.mod_sync.sources.source_check_log import SourceCheckLog
from util.mod_sync.sources.weasel_source import (
    WeaselPublication,
    WeaselSource,
    WeaselUnavailableError,
)

__all__ = [
    "LCCSource",
    "TP2Source",
    "IniSource",
    "IniData",
    "ArchiveSource",
    "ArchiveFile",
    "DirectPin",
    "GitHubPinError",
    "GitHubPinnedUpdate",
    "GitHubRecipe",
    "GitHubRecipes",
    "GitHubSource",
    "RecipeMode",
    "SourceCheckLog",
    "GitHubUpdate",
    "WeaselPublication",
    "WeaselSource",
    "WeaselUnavailableError",
]
