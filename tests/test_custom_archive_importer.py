"""An archive the user provides turns the mods of a WeiDU.log missing from the catalogue into custom mods."""

from pathlib import Path
import zipfile

import pytest

from core.CustomArchiveImporter import (
    ArchiveImportCancelled,
    ArchiveImportError,
    ArchiveImportFailure,
    CustomArchiveImporter,
    MissingMod,
    missing_mods,
)
from core.CustomModScanner import CataloguedDefinition, CustomModScanner
from core.GameModels import GameDefinition
from core.Mod import Mod
from core.QuickInstallPlan import QuickInstallPlan, UnresolvedEntry, UnresolvedReason
from core.WeiDULogParser import WeiDULogEntry
from tests.conftest import ModCatalogue, read_json, sha256, write_json

GAME = "eet"
TRILOGY = GameDefinition.from_dict(
    {"id": GAME, "name": "EET", "sequences": [{"game": "sod"}, {"game": "bg2ee"}]}
)
TP2 = "BACKUP ~backup~\nAUTHOR ~author~\nBEGIN ~Main~\n"

ALPHA = MissingMod("Alpha", ("bg2ee",))
BETA = MissingMod("beta", ("sod",))


@pytest.fixture
def folders(tmp_path: Path) -> dict[str, Path]:
    paths = {name: tmp_path / name for name in ("mods", "custom", "downloads", "staging")}
    for path in paths.values():
        path.mkdir()
    return paths


def importer(
    folders: dict[str, Path], catalogued: dict[str, CataloguedDefinition] | None = None
) -> CustomArchiveImporter:
    scanner = CustomModScanner(
        [], GAME, catalogued or {}, [folders["mods"], folders["custom"]], folders["custom"]
    )
    return CustomArchiveImporter(scanner, folders["downloads"], folders["staging"])


def write_archive(path: Path, files: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return path


def staging_is_empty(folders: dict[str, Path]) -> bool:
    return not any(folders["staging"].iterdir())


# ========================================
# Definitions
# ========================================


def test_requested_mod_becomes_a_custom_mod_delivered_by_the_copied_archive(
    folders: dict[str, Path], tmp_path: Path
) -> None:
    archive = write_archive(tmp_path / "alpha-v1.zip", {"alpha-v1/Alpha/setup-alpha.tp2": TP2})

    report = importer(folders).import_archive(archive, ALPHA, [ALPHA])

    assert report.changed_mod_ids == ["alpha"]
    definition = read_json(folders["custom"] / "alpha.json")
    assert definition["custom"] is True
    assert definition["categories"] == ["custom"]
    assert definition["games"] == ["bg2ee", GAME]
    assert definition["files"] == [
        {
            "filename": "alpha-v1.zip",
            "size": archive.stat().st_size,
            "sha256": sha256(archive.read_bytes()),
        }
    ]
    assert (folders["downloads"] / "alpha-v1.zip").read_bytes() == archive.read_bytes()
    assert staging_is_empty(folders)


def test_other_missing_mods_of_the_archive_come_with_the_requested_one(
    folders: dict[str, Path], tmp_path: Path
) -> None:
    archive = write_archive(
        tmp_path / "pack.zip",
        {
            "pack/beta/beta.tp2": TP2,
            "pack/alpha/setup-alpha.tp2": TP2,
            "pack/other/other.tp2": TP2,
        },
    )

    report = importer(folders).import_archive(archive, ALPHA, [BETA, ALPHA])

    assert sorted(report.changed_mod_ids) == ["alpha", "beta"]
    assert "files" in read_json(folders["custom"] / "alpha.json")
    beta = read_json(folders["custom"] / "beta.json")
    assert beta["provided_by"] == "alpha"
    assert "files" not in beta
    assert not (folders["custom"] / "other.json").exists()


def test_archive_without_the_requested_mod_still_delivers_another_missing_mod(
    folders: dict[str, Path], tmp_path: Path
) -> None:
    archive = write_archive(tmp_path / "beta.zip", {"setup-beta.tp2": TP2})

    report = importer(folders).import_archive(archive, ALPHA, [ALPHA, BETA])

    assert report.changed_mod_ids == ["beta"]
    assert read_json(folders["custom"] / "beta.json")["files"][0]["filename"] == "beta.zip"


def test_archive_of_a_custom_mod_updates_its_definition(
    folders: dict[str, Path], tmp_path: Path
) -> None:
    stored = write_json(
        folders["custom"] / "alpha.json",
        {"name": "Alpha", "tp2": "alpha", "custom": True, "provided_by": "gone", "games": []},
    )
    archive = write_archive(tmp_path / "alpha.zip", {"alpha/alpha.tp2": TP2})

    report = importer(folders, {"alpha": CataloguedDefinition(stored, True)}).import_archive(
        archive, ALPHA, [ALPHA]
    )

    assert [mod.mod_id for mod in report.updated] == ["alpha"]
    definition = read_json(stored)
    assert "provided_by" not in definition
    assert definition["files"][0]["filename"] == "alpha.zip"


# ========================================
# Archive without a requested mod
# ========================================


def test_every_mod_of_the_archive_is_added_the_shallowest_owning_it(
    folders: dict[str, Path], tmp_path: Path
) -> None:
    archive = write_archive(
        tmp_path / "pack.zip",
        {
            "pack/beta/beta/beta.tp2": TP2,
            "pack/setup-Alpha.tp2": TP2,
            "pack/alpha/lib/readme.txt": "",
        },
    )

    report = importer(folders).import_archive(archive)

    assert sorted(report.changed_mod_ids) == ["alpha", "beta"]
    alpha = read_json(folders["custom"] / "alpha.json")
    assert alpha["games"] == [GAME]
    assert alpha["files"][0]["filename"] == "pack.zip"
    assert read_json(folders["custom"] / "beta.json")["provided_by"] == "alpha"


def test_official_mods_of_the_archive_are_counted_and_left_unchanged(
    folders: dict[str, Path], tmp_path: Path
) -> None:
    official = write_json(folders["mods"] / "beta.json", {"name": "Beta", "tp2": "beta"})
    archive = write_archive(
        tmp_path / "pack.zip", {"alpha/alpha.tp2": TP2, "beta/beta.tp2": TP2}
    )

    report = importer(folders, {"beta": CataloguedDefinition(official, False)}).import_archive(
        archive
    )

    assert report.changed_mod_ids == ["alpha"]
    assert report.known_count == 1
    assert not (folders["custom"] / "beta.json").exists()


@pytest.mark.parametrize(
    "files", [{"readme.txt": ""}, {"beta/beta.tp2": TP2}], ids=["no_tp2", "official_only"]
)
def test_archive_without_any_new_mod_writes_nothing(
    folders: dict[str, Path], tmp_path: Path, files: dict[str, str]
) -> None:
    official = write_json(folders["mods"] / "beta.json", {"name": "Beta", "tp2": "beta"})
    archive = write_archive(tmp_path / "pack.zip", files)

    with pytest.raises(ArchiveImportError) as refusal:
        importer(folders, {"beta": CataloguedDefinition(official, False)}).import_archive(
            archive
        )

    assert refusal.value.failure is ArchiveImportFailure.NO_NEW_MOD
    assert not any(folders["custom"].iterdir())
    assert not any(folders["downloads"].iterdir())
    assert staging_is_empty(folders)


# ========================================
# Refusals
# ========================================


def test_archive_without_any_missing_mod_writes_nothing(
    folders: dict[str, Path], tmp_path: Path
) -> None:
    archive = write_archive(tmp_path / "other.zip", {"other/other.tp2": TP2})

    with pytest.raises(ArchiveImportError) as refusal:
        importer(folders).import_archive(archive, ALPHA, [ALPHA, BETA])

    assert refusal.value.failure is ArchiveImportFailure.NO_MISSING_MOD
    assert not any(folders["custom"].iterdir())
    assert not any(folders["downloads"].iterdir())
    assert staging_is_empty(folders)


def test_unreadable_archive_is_refused_with_its_extraction_failure(
    folders: dict[str, Path], tmp_path: Path
) -> None:
    archive = tmp_path / "broken.tgz"
    archive.write_bytes(b"not an archive")

    with pytest.raises(ArchiveImportError) as refusal:
        importer(folders).import_archive(archive, ALPHA, [ALPHA])

    assert refusal.value.failure is ArchiveImportFailure.EXTRACTION_REFUSED
    assert refusal.value.extraction_failure is not None
    assert not any(folders["downloads"].iterdir())


def test_cancelled_import_writes_no_definition(
    folders: dict[str, Path], tmp_path: Path
) -> None:
    archive = write_archive(tmp_path / "alpha.zip", {"alpha/alpha.tp2": TP2})

    with pytest.raises(ArchiveImportCancelled):
        importer(folders).import_archive(archive, ALPHA, [ALPHA], is_cancelled=lambda: True)

    assert not any(folders["custom"].iterdir())
    assert staging_is_empty(folders)


# ========================================
# Download folder
# ========================================


def test_archive_never_replaces_another_file_of_the_download_folder(
    folders: dict[str, Path], tmp_path: Path
) -> None:
    archive = write_archive(tmp_path / "alpha.zip", {"alpha/alpha.tp2": TP2})
    (folders["downloads"] / "alpha.zip").write_bytes(b"another archive")

    importer(folders).import_archive(archive, ALPHA, [ALPHA])

    assert (folders["downloads"] / "alpha.zip").read_bytes() == b"another archive"
    assert (folders["downloads"] / "alpha_2.zip").read_bytes() == archive.read_bytes()
    assert read_json(folders["custom"] / "alpha.json")["files"][0]["filename"] == "alpha_2.zip"


def test_identical_archive_of_the_download_folder_is_reused(
    folders: dict[str, Path],
) -> None:
    archive = write_archive(folders["downloads"] / "alpha.zip", {"alpha/alpha.tp2": TP2})

    importer(folders).import_archive(archive, ALPHA, [ALPHA])

    assert sorted(path.name for path in folders["downloads"].iterdir()) == ["alpha.zip"]


# ========================================
# Missing mods of a plan
# ========================================


def unresolved(sequence: int, mod_name: str, reason: UnresolvedReason) -> UnresolvedEntry:
    tp2 = f"{mod_name.upper()}/SETUP-{mod_name.upper()}.TP2"
    entry = WeiDULogEntry(mod_name, mod_name.upper(), tp2, "0", "0", f"~{tp2}~ #0 #0", 1)
    return UnresolvedEntry(sequence, entry, reason)


def test_missing_mods_are_the_unknown_ones_absent_from_the_catalogue_or_custom() -> None:
    catalogue = ModCatalogue(
        [
            Mod({"id": "official", "links": {}, "components": {}}),
            Mod({"id": "mine", "links": {}, "components": {}, "custom": True}),
        ]
    )
    plan = QuickInstallPlan(
        unresolved=[
            unresolved(1, "absent", UnresolvedReason.UNKNOWN_MOD),
            unresolved(0, "absent", UnresolvedReason.UNKNOWN_MOD),
            unresolved(1, "official", UnresolvedReason.UNKNOWN_COMPONENT),
            unresolved(1, "mine", UnresolvedReason.UNKNOWN_COMPONENT),
            unresolved(1, "elsewhere", UnresolvedReason.OUT_OF_SEQUENCE),
        ]
    )

    missing = missing_mods(plan, TRILOGY, catalogue)

    assert missing == {
        "absent": MissingMod("ABSENT", ("bg2ee", "sod")),
        "mine": MissingMod("MINE", ("bg2ee",)),
    }
