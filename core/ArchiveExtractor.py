"""Extract mod archives into a staging directory without trusting their content.

Every archive is listed before anything is written: entries leaving the
destination, special files and archives exceeding the size or entry quotas are
refused, and links are left out of the extraction. The written tree is checked
again afterwards, refusing any link still written, which also covers
self-extracting executables run through an explicit recipe.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from functools import cache
import logging
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import stat
import subprocess
import tarfile
import zipfile

from constants import SEVEN_Z_PATH
from core.PathSafety import PathSafety, UnsafePathError
from core.Platform import IS_WINDOWS, make_executable

# Extraction safety limits, checked against the archive listing before writing
EXTRACT_MAX_UNPACKED_BYTES = 16 * 1024**3
EXTRACT_MAX_ENTRIES = 250_000
EXTRACT_DISK_MARGIN_BYTES = 512 * 1024**2
EXTRACT_TOOL_TIMEOUT_SECONDS = 900

# Placeholder replaced by the staging directory in a mod's extraction recipe
EXTRACT_RECIPE_DESTINATION = "{destination}"

# Archives an extracted archive may hold, extracted in turn when it lacks the mod's TP2
NESTED_ARCHIVE_EXTENSIONS = (".zip", ".7z", ".rar")
# Resource forks added by macOS archivers, mirroring real files under "._" names
MACOS_METADATA_DIR = "__MACOSX"


logger = logging.getLogger(__name__)

# Keep 7-Zip and recipe executables from opening a console window on Windows
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# 7-Zip reports a plain executable (not an archive) with this type
_SEVEN_Z_EXECUTABLE_TYPE = "PE"
_SEVEN_Z_LISTING_SEPARATOR = "----------"
# Characters 7-Zip reads as wildcards in an exclusion: a name holding one cannot be excluded alone
_SEVEN_Z_WILDCARDS = frozenset("*?")
_TOOL_OUTPUT_TAIL = 500
# 7-Zip commands looked for in the PATH when the application ships none (run from the sources)
_SEVEN_Z_COMMANDS = ("7zz", "7z")
# Folder where the 7-Zip installer for Windows puts it, without adding it to the PATH
_SEVEN_Z_WINDOWS_INSTALL = (
    Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "7-Zip" / "7z.exe"
)


# ============================================================================
# Extraction Result
# ============================================================================


class ExtractionFailure(str, Enum):
    """Reason why an archive was not extracted."""

    UNSUPPORTED = "unsupported"
    UNREADABLE = "unreadable"
    UNSAFE_PATH = "unsafe_path"
    LINK = "link"
    QUOTA = "quota"
    DISK_SPACE = "disk_space"
    TOOL = "tool"
    NOT_AN_ARCHIVE = "not_an_archive"


@dataclass(frozen=True)
class ExtractionResult:
    """Outcome of an extraction; truthy only on success.

    Attributes:
        failure: Reason of the failure, None on success
        detail: Offending entry or tool output
    """

    failure: ExtractionFailure | None = None
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.failure is None

    def __bool__(self) -> bool:
        return self.ok


@dataclass(frozen=True)
class ArchiveEntry:
    """Member of an archive as declared by its listing."""

    name: str
    size: int = 0
    is_dir: bool = False
    is_link: bool = False
    is_special: bool = False


@dataclass(frozen=True)
class ExtractionLimits:
    """Quotas applied to the declared and the written content."""

    max_bytes: int = EXTRACT_MAX_UNPACKED_BYTES
    max_entries: int = EXTRACT_MAX_ENTRIES
    disk_margin: int = EXTRACT_DISK_MARGIN_BYTES


@dataclass
class _SevenZipListing:
    types: list[str] = field(default_factory=list)
    entries: list[ArchiveEntry] = field(default_factory=list)


class _Refusal(Exception):
    """Stops an extraction at the first refused step; becomes its failed result."""

    def __init__(self, failure: ExtractionFailure, detail: str = "") -> None:
        super().__init__(f"{failure.value} {detail}")
        self.failure = failure
        self.detail = detail


# ============================================================================
# Extraction
# ============================================================================


def extract_archive(
    archive_path: Path,
    destination: Path,
    limits: ExtractionLimits,
    recipe: tuple[str, ...] | None = None,
) -> ExtractionResult:
    """Extract an archive into an empty destination directory.

    Args:
        archive_path: Path to archive file
        destination: Target extraction directory
        limits: Quotas of the declared and the written content
        recipe: Arguments of a self-extracting executable declared by the
            mod, the only way an executable is ever run

    Returns:
        Typed result, truthy when every entry was written safely
    """
    try:
        destination.mkdir(parents=True, exist_ok=True)
        skipped_links = _extract_by_format(archive_path, destination, limits, recipe)
        if skipped_links:
            logger.warning(
                "Links left out of the extraction of %s: %s",
                archive_path.name,
                ", ".join(skipped_links),
            )
        _verify_tree(destination, limits)
    except _Refusal as refusal:
        result = ExtractionResult(refusal.failure, refusal.detail)
    except (OSError, zipfile.BadZipFile, tarfile.TarError, EOFError) as error:
        result = ExtractionResult(ExtractionFailure.UNREADABLE, str(error))
    else:
        return ExtractionResult()

    logger.error(
        "Extraction refused for %s: %s %s", archive_path, result.failure.value, result.detail
    )
    return result


def extract_nested_archives(destination: Path, limits: ExtractionLimits) -> ExtractionResult:
    """Extract the archives an extracted archive holds, one level deep.

    Some repositories only hold the archive of their mod. Each nested
    archive is extracted, with the same checks, into a new folder beside
    it named after it, then removed. Executables are never run and the
    macOS metadata folders are ignored.

    Args:
        destination: Directory holding an extracted archive
        limits: Quotas of each nested archive

    Returns:
        The first refused extraction, or a successful result
    """
    nested_archives = [
        path
        for path in destination.rglob("*")
        if path.is_file()
        and path.name.lower().endswith(NESTED_ARCHIVE_EXTENSIONS)
        and MACOS_METADATA_DIR not in path.relative_to(destination).parts
    ]
    for archive_path in nested_archives:
        logger.info("Extracting nested archive %s", archive_path.relative_to(destination))
        result = extract_archive(archive_path, _free_folder(archive_path), limits)
        if not result:
            return result
        archive_path.unlink()
    return ExtractionResult()


def _extract_by_format(
    archive_path: Path,
    destination: Path,
    limits: ExtractionLimits,
    recipe: tuple[str, ...] | None,
) -> tuple[str, ...]:
    """Extract with the reader of the archive format; return the links left out."""
    name = archive_path.name.lower()
    if name.endswith((".tar.gz", ".tgz", ".tar")):
        return _extract_tar(archive_path, destination, limits)
    if name.endswith(".zip") and zipfile.is_zipfile(archive_path):
        return _extract_zip(archive_path, destination, limits)
    if name.endswith((".zip", ".7z", ".rar")):
        return _extract_listed_7z(archive_path, destination, limits, _list_7z(archive_path))
    if name.endswith(".exe"):
        return _extract_exe(archive_path, destination, limits, recipe)
    raise _Refusal(ExtractionFailure.UNSUPPORTED, archive_path.suffix)


def list_archive_files(archive_path: Path) -> tuple[str, ...] | None:
    """Names of the files an archive holds, read from its listing without extracting it.

    Args:
        archive_path: Path to archive file

    Returns:
        POSIX names relative to the archive root, None when the archive cannot
        be listed, such as an executable only its extraction recipe reads
    """
    try:
        entries = _list_by_format(archive_path)
    except (_Refusal, OSError, zipfile.BadZipFile, tarfile.TarError, EOFError) as error:
        logger.warning("Cannot list %s: %s", archive_path.name, error)
        return None

    return tuple(
        entry.name.replace("\\", "/")
        for entry in entries
        if not (entry.is_dir or entry.is_link or entry.is_special)
    )


def _list_by_format(archive_path: Path) -> list[ArchiveEntry]:
    """Entries of an archive, from the listing of the reader of its format."""
    name = archive_path.name.lower()
    if name.endswith((".tar.gz", ".tgz", ".tar")):
        with tarfile.open(archive_path, "r:*") as archive:
            return [_tar_entry(member) for member in archive.getmembers()]
    if name.endswith(".zip") and zipfile.is_zipfile(archive_path):
        with zipfile.ZipFile(archive_path, "r") as archive:
            return [_zip_entry(member) for member in archive.infolist()]
    if not name.endswith((".zip", ".7z", ".rar", ".exe")):
        raise _Refusal(ExtractionFailure.UNSUPPORTED, archive_path.suffix)

    listing = _list_7z(archive_path)
    if listing.types == [_SEVEN_Z_EXECUTABLE_TYPE]:
        raise _Refusal(ExtractionFailure.NOT_AN_ARCHIVE, archive_path.name)
    return listing.entries


def _free_folder(archive_path: Path) -> Path:
    """Return a folder beside an archive, named after it, that no entry uses yet."""
    candidate = archive_path.with_name(archive_path.stem)
    index = 1
    while candidate.exists():
        index += 1
        candidate = archive_path.with_name(f"{archive_path.stem}_{index}")
    return candidate


# ============================================================================
# Entry checks
# ============================================================================


def is_unsafe_name(name: str) -> bool:
    """Tell whether an archive member could be written outside the destination."""
    if not name or "\x00" in name:
        return True
    windows = PureWindowsPath(name)
    if windows.drive or windows.root:
        return True
    parts = PurePosixPath(name.replace("\\", "/")).parts
    if parts and parts[0] == "/":
        return True
    # ':' would also address an NTFS alternate data stream
    return any(part == ".." or ":" in part for part in parts)


def _check_entries(
    entries: list[ArchiveEntry], destination: Path, limits: ExtractionLimits
) -> tuple[str, ...]:
    """Refuse a listing before anything is written; return the links to leave out.

    A link is never written, so it cannot lead outside the destination.
    """
    total = 0
    skipped_links = []
    for entry in entries:
        if entry.is_special or is_unsafe_name(entry.name):
            raise _Refusal(ExtractionFailure.UNSAFE_PATH, entry.name)
        if entry.is_link:
            skipped_links.append(entry.name)
            continue
        total += max(entry.size, 0)

    if len(entries) > limits.max_entries:
        raise _Refusal(ExtractionFailure.QUOTA, str(len(entries)))
    if total > limits.max_bytes:
        raise _Refusal(ExtractionFailure.QUOTA, str(total))

    free = shutil.disk_usage(destination).free
    if total + limits.disk_margin > free:
        raise _Refusal(ExtractionFailure.DISK_SPACE, str(total))
    return tuple(skipped_links)


def _verify_tree(destination: Path, limits: ExtractionLimits) -> None:
    """Check what was actually written: real entries only, within the quotas.

    The read-only attribute an archive may carry is cleared on the way, so
    the extracted files can be moved, overwritten and removed afterwards.
    """
    root = destination.resolve()
    entries = size = 0
    try:
        for entry in PathSafety.walk_regular(destination):
            # Links are refused before the walk descends; only a directory could
            # still lead elsewhere, a file inside a confined directory cannot.
            if entry.is_dir and not entry.path.resolve().is_relative_to(root):
                raise _Refusal(ExtractionFailure.UNSAFE_PATH, str(entry.path))
            _make_writable(entry.path)

            entries += 1
            size += entry.size
            if entries > limits.max_entries or size > limits.max_bytes:
                raise _Refusal(ExtractionFailure.QUOTA, str(destination))

    except UnsafePathError as error:
        if error.is_link:
            raise _Refusal(
                ExtractionFailure.LINK, str(error.path.relative_to(destination))
            ) from error
        raise _Refusal(ExtractionFailure.UNSAFE_PATH, str(error.path)) from error


def _make_writable(path: Path) -> None:
    """Clear the read-only attribute restored from the archive (7-Zip keeps it)."""
    mode = path.stat().st_mode
    if not mode & stat.S_IWRITE:
        path.chmod(mode | stat.S_IWRITE)


# ============================================================================
# Formats
# ============================================================================


def _extract_zip(
    archive_path: Path, destination: Path, limits: ExtractionLimits
) -> tuple[str, ...]:
    with zipfile.ZipFile(archive_path, "r") as archive:
        members = archive.infolist()
        entries = [_zip_entry(member) for member in members]
        skipped_links = _check_entries(entries, destination, limits)
        archive.extractall(
            destination,
            members=[
                member
                for member, entry in zip(members, entries, strict=True)
                if not entry.is_link
            ],
        )
    return skipped_links


def _zip_entry(member: zipfile.ZipInfo) -> ArchiveEntry:
    mode = member.external_attr >> 16
    return ArchiveEntry(
        name=member.filename,
        size=member.file_size,
        is_dir=member.is_dir(),
        is_link=stat.S_ISLNK(mode),
        is_special=any(
            check(mode) for check in (stat.S_ISCHR, stat.S_ISBLK, stat.S_ISFIFO, stat.S_ISSOCK)
        ),
    )


def _extract_tar(
    archive_path: Path, destination: Path, limits: ExtractionLimits
) -> tuple[str, ...]:
    with tarfile.open(archive_path, "r:*") as archive:
        members = archive.getmembers()
        entries = [_tar_entry(member) for member in members]
        skipped_links = _check_entries(entries, destination, limits)
        archive.extractall(
            destination,
            members=[
                member
                for member, entry in zip(members, entries, strict=True)
                if not entry.is_link
            ],
            filter="data",
        )
    return skipped_links


def _tar_entry(member: tarfile.TarInfo) -> ArchiveEntry:
    return ArchiveEntry(
        name=member.name,
        size=member.size,
        is_dir=member.isdir(),
        is_link=member.issym() or member.islnk(),
        is_special=not (member.isfile() or member.isdir() or member.issym()),
    )


def _extract_listed_7z(
    archive_path: Path,
    destination: Path,
    limits: ExtractionLimits,
    listing: _SevenZipListing,
) -> tuple[str, ...]:
    skipped_links = _check_entries(listing.entries, destination, limits)

    # A wildcard exclusion could also leave out the regular files it matches
    for link in skipped_links:
        if _SEVEN_Z_WILDCARDS.intersection(link):
            raise _Refusal(ExtractionFailure.LINK, link)
    exclusions = [f"-x!{link}" for link in skipped_links]

    _run_7z(
        ["x", "-y", f"-o{destination}", *exclusions, "--", str(archive_path)],
        ExtractionFailure.TOOL,
    )
    return skipped_links


def _extract_exe(
    archive_path: Path,
    destination: Path,
    limits: ExtractionLimits,
    recipe: tuple[str, ...] | None,
) -> tuple[str, ...]:
    """Read a self-extracting archive with 7-Zip; never run it without a recipe."""
    try:
        listing = _list_7z(archive_path)
    except _Refusal as refusal:
        if refusal.failure is ExtractionFailure.TOOL and not recipe:
            raise
    else:
        if _SEVEN_Z_EXECUTABLE_TYPE not in listing.types or len(listing.types) > 1:
            try:
                return _extract_listed_7z(archive_path, destination, limits, listing)
            except _Refusal as refusal:
                if refusal.failure is not ExtractionFailure.TOOL:
                    raise
        shutil.rmtree(destination, ignore_errors=True)
        destination.mkdir(parents=True, exist_ok=True)

    if not recipe:
        raise _Refusal(ExtractionFailure.NOT_AN_ARCHIVE, archive_path.name)
    _run_recipe(archive_path, destination, recipe)
    return ()


def _run_recipe(archive_path: Path, destination: Path, recipe: tuple[str, ...]) -> None:
    arguments = [arg.replace(EXTRACT_RECIPE_DESTINATION, str(destination)) for arg in recipe]
    logger.info("Running extraction recipe of %s: %s", archive_path.name, arguments)
    _run([str(archive_path), *arguments], ExtractionFailure.TOOL, cwd=destination)


# ============================================================================
# 7-Zip
# ============================================================================


def _list_7z(archive_path: Path) -> _SevenZipListing:
    output = _run_7z(["l", "-slt", "--", str(archive_path)], ExtractionFailure.UNREADABLE)
    return parse_7z_listing(output)


def parse_7z_listing(output: str) -> _SevenZipListing:
    """Parse the technical listing (`7z l -slt`) of an archive."""
    lines = output.replace("\r\n", "\n").split("\n")
    try:
        separator = lines.index(_SEVEN_Z_LISTING_SEPARATOR)
    except ValueError:
        separator = len(lines)

    listing = _SevenZipListing()
    for line in lines[:separator]:
        key, _, value = line.partition(" = ")
        if key.strip() == "Type" and value.strip():
            listing.types.append(value.strip())

    block: dict[str, str] = {}
    for line in [*lines[separator + 1 :], ""]:
        if line.strip():
            key, _, value = line.partition("=")
            block[key.strip()] = value.strip()
            continue
        if block.get("Path"):
            listing.entries.append(_seven_zip_entry(block))
        block = {}
    return listing


def _seven_zip_entry(block: dict[str, str]) -> ArchiveEntry:
    attributes = block.get("Attributes", "").split()
    windows_flags = attributes[0] if attributes else ""
    unix_mode = next((token for token in attributes if len(token) == 10), "")
    size = block.get("Size", "")
    return ArchiveEntry(
        name=block["Path"],
        size=int(size) if size.isdigit() else 0,
        is_dir=block.get("Folder") == "+" or "D" in windows_flags,
        is_link=bool(block.get("Symbolic Link") or block.get("Hard Link"))
        or unix_mode.startswith("l"),
        is_special=unix_mode[:1] in {"c", "b", "p", "s"},
    )


def _run_7z(arguments: list[str], failure: ExtractionFailure) -> str:
    return _run([str(_seven_zip()), "-sccUTF-8", *arguments], failure)


@cache
def _seven_zip() -> Path:
    """7-Zip shipped with the application, else the one installed on the system.

    When none is found, the shipped path is kept: running it fails as a missing tool.
    """
    if SEVEN_Z_PATH.is_file():
        try:
            make_executable(SEVEN_Z_PATH)
        except OSError as error:
            logger.warning("Cannot make %s executable: %s", SEVEN_Z_PATH, error)
        return SEVEN_Z_PATH

    installed = next(filter(None, map(shutil.which, _SEVEN_Z_COMMANDS)), None)
    if installed is not None:
        return Path(installed)
    if IS_WINDOWS and _SEVEN_Z_WINDOWS_INSTALL.is_file():
        return _SEVEN_Z_WINDOWS_INSTALL

    logger.warning("7-Zip not found: neither %s nor any in the PATH", SEVEN_Z_PATH)
    return SEVEN_Z_PATH


def _run(command: list[str], failure: ExtractionFailure, cwd: Path | None = None) -> str:
    """Run a tool without shell, console window or standard input; return its output.

    Raises:
        _Refusal: TOOL when the tool cannot run, `failure` when it exits in error
    """
    try:
        completed = subprocess.run(
            command,
            cwd=cwd,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=EXTRACT_TOOL_TIMEOUT_SECONDS,
            creationflags=_NO_WINDOW,
            check=False,
        )
    except FileNotFoundError as error:
        raise _Refusal(ExtractionFailure.TOOL, command[0]) from error
    except subprocess.TimeoutExpired as error:
        raise _Refusal(ExtractionFailure.TOOL, f"timeout: {command[0]}") from error

    if completed.returncode != 0:
        output = (completed.stderr or completed.stdout or "").strip()
        raise _Refusal(
            failure, output[-_TOOL_OUTPUT_TAIL:] or f"exit code {completed.returncode}"
        )
    return completed.stdout
