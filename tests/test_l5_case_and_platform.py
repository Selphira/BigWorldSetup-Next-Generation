"""L5: files found with their case on disk, and programs run as the platform runs them.

On a case-sensitive file system (Linux), only the spelling on disk names an
existing file: these scenarios hold there as on Windows, where any spelling does.
"""

import os
from pathlib import Path
import stat

import pytest

from constants import EXTRACT_DIR
import core.ArchiveExtractor as archive_extractor
from core.DirectoryMerger import merge_directories
from core.ExtractionManifest import ExtractionManifest
from core.ExtractionModels import ExtractionInfo
from core.ExtractionPipeline import ExtractionPipeline
from core.GameManager import GameManager
from core.GameModels import GameDefinition
from core.mod_definition.IniSource import IniSource
from core.PathCase import resolve_case, resolve_case_or_keep
import core.Platform as platform_module
from core.Platform import make_executable
import core.WeiDUInstallerEngine as engine_module
from core.WeiDUInstallerEngine import WeiDUInstallerEngine
from core.WeiDULogParser import weidu_log_path
from tests.test_l5_extraction import make_mod

POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="execution permission is POSIX only")


def _write(path: Path, content: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


# ============================================================================
# Real case on disk
# ============================================================================


def test_path_named_in_lowercase_reaches_the_file_of_the_archive(tmp_path: Path) -> None:
    _write(tmp_path / "EET" / "Tra" / "Setup.TRA", "archive")

    found = resolve_case(tmp_path, "eet/tra/setup.tra")

    assert found is not None
    assert found.read_text(encoding="utf-8") == "archive"


def test_missing_path_is_none_or_kept_as_given(tmp_path: Path) -> None:
    assert resolve_case(tmp_path, "eet/eet.tp2") is None
    assert resolve_case_or_keep(tmp_path, "WeiDU.log") == tmp_path / "WeiDU.log"


def test_weidu_log_written_in_lowercase_is_read(tmp_path: Path) -> None:
    _write(tmp_path / "weidu.log", "// Log of Currently Installed WeiDU Mods")

    assert weidu_log_path(tmp_path).read_text(encoding="utf-8").startswith("// Log")


def test_mod_folder_of_the_archive_joins_the_one_already_there(tmp_path: Path) -> None:
    source, destination = tmp_path / "source", tmp_path / "game"
    _write(source / "Override" / "new.itm", "new")
    _write(destination / "override" / "old.itm", "old")

    result = merge_directories(source, destination)

    assert result.success
    assert [entry.name for entry in destination.iterdir()] == ["override"]
    assert sorted(entry.name for entry in (destination / "override").iterdir()) == [
        "new.itm",
        "old.itm",
    ]


def test_discarded_preparation_removes_the_mod_folder_whatever_its_case(
    tmp_path: Path,
) -> None:
    game = tmp_path / "game"
    _write(game / "DEMO" / "demo.tp2")
    _write(game / "other" / "keep.txt")
    manifest = _write(ExtractionManifest.path_for(game, "demo"), "{}")
    info = ExtractionInfo(
        "demo_seq0", "demo", "Demo", "demo", tmp_path / "demo.zip", game, make_mod(), manifest
    )

    ExtractionPipeline.discard_preparation(info)

    assert sorted(entry.name for entry in game.iterdir() if entry.is_dir()) == [
        EXTRACT_DIR,
        "other",
    ]


def test_ini_of_a_mod_is_found_whatever_its_case(tmp_path: Path) -> None:
    _write(tmp_path / "MyMod" / "MyMod.ini", "[Metadata]\nName = My Mod\n")

    found = IniSource(tmp_path).find_ini_file("mymod")

    assert found is not None
    assert found.read_text(encoding="utf-8").startswith("[Metadata]")


# ============================================================================
# Programs of the platform
# ============================================================================


@pytest.fixture
def posix_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run as on Linux: programs have no extension."""
    monkeypatch.setattr(platform_module, "IS_WINDOWS", False)
    monkeypatch.setattr(engine_module, "EXECUTABLE_SUFFIX", "")
    monkeypatch.setattr(engine_module, "WEIDU_EXE_NAME", "weidu")


@pytest.mark.usefixtures("posix_platform")
def test_weidu_of_the_linux_archive_is_found_and_copied_without_extension(
    tmp_path: Path,
) -> None:
    weidu = _write(tmp_path / EXTRACT_DIR / "weidu64" / "WeiDU-Linux" / "weidu", "binary")
    engine = WeiDUInstallerEngine(tmp_path)

    assert engine.locate_weidu()
    assert engine.weidu_exe == weidu
    assert engine.setup_exe("eet") == tmp_path / "setup-eet"


@pytest.mark.usefixtures("posix_platform")
def test_linux_executable_of_the_game_is_the_one_launched(tmp_path: Path) -> None:
    games = GameManager(tmp_path)
    game = GameDefinition.from_dict(
        {
            "id": "bg2ee",
            "name": "BG2EE",
            "sequences": [
                {
                    "game": "bg2ee",
                    "required_files": [
                        {"files": ["chitin.key"]},
                        {"files": ["Baldur.exe", "BaldursGateII"], "operator": "any"},
                    ],
                }
            ],
        }
    )
    games.games = {"bg2ee": game}
    _write(tmp_path / "chitin.key")
    executable = _write(tmp_path / "BaldursGateII", "binary")
    executable.chmod(executable.stat().st_mode | stat.S_IXUSR)

    assert games.find_executable(game, tmp_path) == executable


@POSIX_ONLY
def test_program_extracted_without_permission_becomes_executable(tmp_path: Path) -> None:
    program = _write(tmp_path / "weidu", "binary")
    program.chmod(0o644)

    make_executable(program)

    assert os.access(program, os.X_OK)


def test_7zip_of_the_system_is_used_when_none_is_shipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed = _write(tmp_path / "bin" / "7zz", "binary")
    monkeypatch.setattr(archive_extractor, "SEVEN_Z_PATH", tmp_path / "tools" / "7zz")
    monkeypatch.setattr(
        archive_extractor.shutil,
        "which",
        lambda name: str(installed) if name == "7zz" else None,
    )
    archive_extractor._seven_zip.cache_clear()

    try:
        assert archive_extractor._seven_zip() == installed
    finally:
        archive_extractor._seven_zip.cache_clear()
