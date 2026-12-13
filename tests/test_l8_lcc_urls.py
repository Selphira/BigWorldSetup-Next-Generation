"""L8: the links LCC lists for a mod give its homepage, its forums and its archive."""

from pathlib import Path

import pytest

from tests.test_l8_lcc_source import cached_lcc, lcc_entry
from util.mod_sync.sources.lcc_urls import LccUrls

MISCELLANEOUS = "https://github.com/Spellhold-Studios/Miscellaneous"
RAW_ARCHIVE = f"{MISCELLANEOUS}/raw/refs/heads/main/mods/3.5-Universal-Con-Bonus.rar"
FORUM = "https://www.shsforums.net/topic/59168-mod/"


def test_archive_of_a_shared_repository_is_downloaded_as_is() -> None:
    urls = LccUrls.sort([RAW_ARCHIVE, FORUM])

    assert urls.homepage == MISCELLANEOUS
    assert urls.forums == [FORUM]
    assert urls.file_entries() == [
        {"filename": "3.5-Universal-Con-Bonus.rar", "download": RAW_ARCHIVE}
    ]


def test_release_asset_link_is_downloaded_as_is() -> None:
    link = f"{MISCELLANEOUS}/releases/download/large/Dimension_Gate_1.3.rar"

    urls = LccUrls.sort([link])

    assert urls.file_entries() == [{"filename": "Dimension_Gate_1.3.rar", "download": link}]


def test_repository_of_the_mod_prevails_over_an_archive_mirror() -> None:
    repository = "https://github.com/Plutonium-X/1D_NPC_Cassius"
    mirror = "https://america.iegmc.com/com/Cassius_v105.rar"

    urls = LccUrls.sort([mirror, repository, FORUM])

    assert urls.homepage == repository
    assert urls.forums == [FORUM]
    assert urls.file_entries() == []
    assert urls.ignored_archives == [mirror]


def test_archive_outside_github_has_no_homepage() -> None:
    link = "https://baldur.cob-bg.pl/download/bg2/kits/Astral_Warrior.exe"

    urls = LccUrls.sort([link, FORUM])

    assert urls.homepage is None
    assert urls.forums == [FORUM]
    assert urls.archive == link


@pytest.mark.parametrize(
    ("mirrors", "kept"),
    [
        (
            ["https://america.iegmc.com/hlid/ClearFogOfWar.rar", RAW_ARCHIVE],
            RAW_ARCHIVE,
        ),
        (
            [
                "https://www.mediafire.com/download/2u3exty5yene14r/CrusaderPack4.3.rar",
                "https://america.iegmc.com/moongaze/Crusade_v4.rar",
            ],
            "https://america.iegmc.com/moongaze/Crusade_v4.rar",
        ),
        (
            [
                "https://example.org/mod.zip",
                "https://www.mediafire.com/download/abc/mod.zip",
            ],
            "https://www.mediafire.com/download/abc/mod.zip",
        ),
        (
            ["https://example.org/first.zip", "https://example.net/second.zip"],
            "https://example.org/first.zip",
        ),
    ],
)
def test_single_archive_is_kept_among_mirrors_by_host_preference(
    mirrors: list[str], kept: str
) -> None:
    urls = LccUrls.sort(mirrors)

    assert urls.archive == kept
    assert urls.ignored_archives == [url for url in mirrors if url != kept]


@pytest.mark.parametrize(
    "link",
    [
        "https://example.org/mod.7z",
        "https://example.org/mod.ZIP",
        "https://example.org/mod.exe",
        "https://example.org/mod.tar.gz",
        "https://example.org/mod.tgz",
        "https://example.org/mod.gz",
        "https://example.org/mod.zip?download=1",
    ],
)
def test_archive_is_recognized_by_its_extension(link: str) -> None:
    assert LccUrls.sort([link]).archive == link


def test_page_is_never_taken_for_an_archive() -> None:
    page = "https://example.org/mods/zip-tools"

    urls = LccUrls.sort([page])

    assert (urls.archive, urls.forums) == (None, [page])


def test_filename_of_an_archive_is_decoded() -> None:
    link = "https://example.org/files/My%20Mod%20v1.zip"

    assert LccUrls.sort([link]).file_entries()[0]["filename"] == "My Mod v1.zip"


def test_lcc_entry_linking_an_archive_brings_its_file(tmp_path: Path) -> None:
    entry = {**lcc_entry(1, "Con Bonus", "35conbonus", ["stable"]), "urls": [RAW_ARCHIVE]}

    mod = cached_lcc(tmp_path, [entry]).get_all_mods()["35conbonus"]

    assert mod["links"] == {"homepage": MISCELLANEOUS}
    assert mod["files"] == [
        {"filename": "3.5-Universal-Con-Bonus.rar", "download": RAW_ARCHIVE}
    ]


NEXUS = "https://www.nexusmods.com/baldursgate2ee/mods/47"
G3_FILE = "https://www.gibberlings3.net/files/file/702-a-mod-for-the-orderly/"
G3_TOPIC = "https://www.gibberlings3.net/forums/topic/31674-a-mod/"
BEAMDOG = "https://forums.beamdog.com/discussion/32192/"


def test_page_presenting_the_mod_is_its_homepage() -> None:
    urls = LccUrls.sort([BEAMDOG, NEXUS])

    assert urls.homepage == NEXUS
    assert urls.forums == [BEAMDOG]


@pytest.mark.parametrize(
    ("pages", "homepage"),
    [
        ([NEXUS, "https://github.com/Author/Mod", G3_FILE], "https://github.com/Author/Mod"),
        ([NEXUS, G3_FILE], G3_FILE),
        (
            [NEXUS, "https://www.pocketplane.net/ashes-of-embers/"],
            "https://www.pocketplane.net/ashes-of-embers/",
        ),
        (
            ["https://www.moddb.com/mods/easthavenplus", NEXUS],
            NEXUS,
        ),
        (
            [
                "https://downloads.weaselmods.net/download/aeon/",
                "https://theartisanbg.github.io/The-Artisans-Corner/aura-npc",
            ],
            "https://downloads.weaselmods.net/download/aeon/",
        ),
    ],
)
def test_homepage_is_taken_by_host_preference_then_lcc_order(
    pages: list[str], homepage: str
) -> None:
    urls = LccUrls.sort(pages)

    assert urls.homepage == homepage
    assert urls.forums == [url for url in pages if url != homepage]


@pytest.mark.parametrize(
    "forum",
    [
        G3_TOPIC,
        BEAMDOG,
        "https://forums.pocketplane.net/index.php?topic=27655.0",
        "https://www.weaselmods.net/forumdisplay.php?fid=5",
        "https://www.nexusmods.com/baldursgate2ee/users/123",
        "https://sorcerers.net/Games/dl.php?s=BG2&f=BG2/acidelem.zip",
    ],
)
def test_forum_or_download_page_never_becomes_the_homepage(forum: str) -> None:
    urls = LccUrls.sort([forum])

    assert (urls.homepage, urls.forums) == (None, [forum])


def test_repository_of_a_github_archive_prevails_over_a_mod_page() -> None:
    urls = LccUrls.sort([NEXUS, RAW_ARCHIVE])

    assert urls.homepage == MISCELLANEOUS
    assert urls.forums == [NEXUS]


def test_archive_outside_github_leaves_the_homepage_to_a_mod_page() -> None:
    link = "https://baldur.cob-bg.pl/download/bg2/kits/Astral_Warrior.exe"

    urls = LccUrls.sort([link, NEXUS])

    assert (urls.homepage, urls.archive) == (NEXUS, link)


def test_same_page_listed_twice_is_kept_once() -> None:
    urls = LccUrls.sort(
        [BEAMDOG, "http://forums.beamdog.com/discussion/32192", NEXUS, f"{NEXUS}/"]
    )

    assert urls.homepage == NEXUS
    assert urls.forums == [BEAMDOG]


def test_lcc_entry_whose_only_link_is_its_homepage_has_no_forums(tmp_path: Path) -> None:
    entry = {**lcc_entry(1, "Demo", "demo", ["stable"]), "urls": [NEXUS]}

    mod = cached_lcc(tmp_path, [entry]).get_all_mods()["demo"]

    assert mod["links"] == {"homepage": NEXUS}
