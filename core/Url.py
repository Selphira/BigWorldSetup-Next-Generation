from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from core.TranslationManager import tr

if TYPE_CHECKING:
    from core.Mod import Mod

_FORUM_CODES = {
    "beamdog.com": "BD",
    "gibberlings3.net": "G3",
    "shsforums.net": "SHS",
    "baldursgateworld.fr": "BGW",
    "pocketplane.net": "PPG",
    "blackwyrmlair.net": "BWL",
    "weaselmods.net": "WM",
}


def get_forum_code(url: str) -> str:
    """Extract short forum code from a forum URL. Returns empty string if unknown."""
    url_lower = url.lower()
    return next((code for domain, code in _FORUM_CODES.items() if domain in url_lower), "")


class ModLinkKind(Enum):
    """Kind of external link of a mod; its value is the translation key of its name."""

    HOMEPAGE = "widget.mod_details.link.homepage"
    README = "widget.mod_details.link.readme"
    DOWNLOAD = "widget.mod_details.link.download"
    FORUM = "widget.mod_details.link.forum"


@dataclass(frozen=True, slots=True)
class ModLink:
    """External link of a mod."""

    kind: ModLinkKind
    url: str

    @property
    def label(self) -> str:
        """Translated name of the link, a forum followed by its short code when known."""
        label = tr(self.kind.value)
        code = get_forum_code(self.url) if self.kind == ModLinkKind.FORUM else ""
        return f"{label} ({code})" if code else label


def mod_links(mod: Mod) -> list[ModLink]:
    """Links of a mod, then its forums; an address shared by two links keeps the last kind."""
    kinds = {
        mod.homepage: ModLinkKind.HOMEPAGE,
        mod.readme: ModLinkKind.README,
        mod.get_download_url(): ModLinkKind.DOWNLOAD,
    }
    links = [ModLink(kind, url) for url, kind in kinds.items() if url]
    links.extend(ModLink(ModLinkKind.FORUM, url) for url in mod.forums)
    return links
