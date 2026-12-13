"""Backup trees: manifests, verified snapshots and the journal of one restoration."""

from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
import hashlib
from pathlib import Path
from typing import TypedDict

from constants import BACKUP_MANIFEST_VERSION, BACKUP_USER_DIRECTORIES, RESTORE_JOURNAL_FILE
from core.atomic_io import write_json_atomic
from core.ByteProgress import ByteProgress
from core.PathSafety import PathSafety, TreeEntry
from core.TranslationManager import tr

BACKUP_SNAPSHOT_CONTRACT = "full_snapshot_preserve_user_directories"
# Bytes read per step while hashing a file
BACKUP_HASH_CHUNK_BYTES = 1024 * 1024


# ========================================
# Manifests
# ========================================


class FileEntry(TypedDict):
    size: int
    sha256: str


class TreeManifest(TypedDict):
    files: dict[str, FileEntry]
    directories: list[str]


def is_user_path(path: str) -> bool:
    """Tell whether a relative path lies in saves or portraits, kept from the current game."""
    return path.split("/", 1)[0].lower() in BACKUP_USER_DIRECTORIES


@dataclass
class BackupManifest:
    files: dict[str, FileEntry]
    directories: list[str]

    @property
    def byte_size(self) -> int:
        return sum(entry["size"] for entry in self.files.values())

    @classmethod
    def from_dict(cls, data: TreeManifest) -> "BackupManifest":
        return cls(files=data["files"], directories=data["directories"])

    def to_dict(self) -> TreeManifest:
        return {"files": self.files, "directories": self.directories}

    def with_current_user_files(self, current: "BackupManifest") -> "BackupManifest":
        """Keep current user files, including deletions since the backup."""
        game_files = self.without_user_files()
        user_files = current.user_files()

        return BackupManifest(
            files={**game_files.files, **user_files.files},
            directories=sorted(game_files.directories + user_files.directories),
        )

    def without_user_files(self) -> "BackupManifest":
        """Keep only the game files, which a restoration takes from the backup."""
        return self._filtered(user_paths=False)

    def user_files(self) -> "BackupManifest":
        """Keep only saves and portraits, which a restoration takes from the current game."""
        return self._filtered(user_paths=True)

    def _filtered(self, *, user_paths: bool) -> "BackupManifest":
        return BackupManifest(
            files={
                path: entry
                for path, entry in self.files.items()
                if is_user_path(path) == user_paths
            },
            directories=[path for path in self.directories if is_user_path(path) == user_paths],
        )


# ========================================
# Snapshots
# ========================================


@dataclass(frozen=True)
class TreeSignature:
    """Sizes and modification times of a tree: a cheap check that it did not change.

    Taken before a tree is hashed, it detects any later write without reading the
    files again, since a write updates the modification time.
    """

    files: dict[str, tuple[int, int]]  # relative path -> (size, mtime in ns)
    directories: tuple[str, ...]

    @property
    def byte_size(self) -> int:
        return sum(size for size, _ in self.files.values())

    @property
    def user_byte_size(self) -> int:
        return sum(size for path, (size, _) in self.files.items() if is_user_path(path))


class BackupSnapshot:
    """Inspect and verify the contents of one filesystem tree."""

    def __init__(self, root: Path, progress: ByteProgress | None = None) -> None:
        self._root: Path = root
        self._progress: ByteProgress | None = progress

    def inventory(self) -> TreeManifest:
        """Hash all regular files; reject links, junctions and special files."""
        files: dict[str, FileEntry] = {}
        directories: list[str] = []
        buffer = bytearray(BACKUP_HASH_CHUNK_BYTES)
        for entry in self._entries():
            if entry.is_dir:
                directories.append(entry.relative)
            else:
                digest = self._hash_file(entry.path, buffer)
                files[entry.relative] = {"size": entry.size, "sha256": digest}
        return {"files": files, "directories": sorted(directories)}

    def verify(self, expected: TreeManifest) -> None:
        if self.inventory() != expected:
            raise RuntimeError(tr("backup_manager.error.integrity_mismatch"))

    def signature(self) -> TreeSignature:
        """Record sizes and modification times without reading file contents."""
        files: dict[str, tuple[int, int]] = {}
        directories: list[str] = []
        for entry in self._entries():
            if entry.is_dir:
                directories.append(entry.relative)
            else:
                files[entry.relative] = (entry.size, entry.mtime_ns)
        return TreeSignature(files=files, directories=tuple(sorted(directories)))

    def verify_unchanged(self, signature: TreeSignature) -> None:
        if self.signature() != signature:
            raise RuntimeError(tr("backup_manager.error.integrity_mismatch"))

    def _entries(self) -> Iterator[TreeEntry]:
        """Walk the tree after checking its root and the chain of its parents."""
        PathSafety.reject_links(self._root)
        if not self._root.is_dir():
            raise RuntimeError(tr("backup_manager.error.game_files_missing"))
        return PathSafety.walk_regular(self._root)

    def _hash_file(self, path: Path, buffer: bytearray) -> str:
        """Hash a file chunk by chunk so that large files advance the progress."""
        digest = hashlib.sha256()
        view = memoryview(buffer)
        with path.open("rb", buffering=0) as stream:
            while read_size := stream.readinto(buffer):
                digest.update(view[:read_size])
                if self._progress is not None:
                    self._progress.advance(read_size)
        return digest.hexdigest()


# ========================================
# Restoration journal
# ========================================


class RestorePhase(StrEnum):
    PREPARING = "preparing"
    PREPARED = "prepared"
    ORIGINAL_SAVED = "original_saved"
    COMPLETE = "complete"
    ROLLED_BACK = "rolled_back"


# Phases of an interrupted restoration, which recover_restore can undo
OPEN_RESTORE_PHASES = frozenset(
    {RestorePhase.PREPARING, RestorePhase.PREPARED, RestorePhase.ORIGINAL_SAVED}
)


@dataclass
class RestoreTransaction:
    backup_id: str
    game_dir: Path
    backup_files_dir: Path
    directory: Path
    current_manifest: BackupManifest
    current_signature: TreeSignature  # checked before moving the game aside
    backup_manifest: BackupManifest
    restored_manifest: BackupManifest

    @property
    def prepared_game_dir(self) -> Path:
        return self.directory / "staged"

    @property
    def recovery_dir(self) -> Path:
        return self.directory / "original"

    def save_phase(self, phase: RestorePhase) -> None:
        """Persist a phase without changing the existing journal format."""
        journal: dict[str, object] = {
            "version": BACKUP_MANIFEST_VERSION,
            "phase": phase.value,
            "target": str(self.game_dir),
            "backup_id": self.backup_id,
            "original": self.current_manifest.to_dict(),
        }
        if phase != RestorePhase.PREPARING:
            journal["restored"] = self.restored_manifest.to_dict()

        write_json_atomic(self.directory / RESTORE_JOURNAL_FILE, journal)
