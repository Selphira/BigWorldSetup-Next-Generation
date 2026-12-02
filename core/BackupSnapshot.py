"""Verified directory snapshots and restoration manifest composition."""

from dataclasses import dataclass
import hashlib
from pathlib import Path
from typing import Iterator

from constants import BACKUP_MANIFEST_VERSION, BACKUP_USER_DIRECTORIES
from core.BackupManifest import BackupManifest, FileEntry, TreeManifest
from core.ByteProgress import ByteProgress
from core.PathSafety import PathSafety, TreeEntry
from core.TranslationManager import tr

BACKUP_SNAPSHOT_CONTRACT = "full_snapshot_preserve_user_directories"
# Bytes read per step while hashing a file
BACKUP_HASH_CHUNK_BYTES = 1024 * 1024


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
        return sum(
            size for path, (size, _) in self.files.items() if BackupManifest.is_user_path(path)
        )


class BackupSnapshot:
    """Inspect and verify the contents of one filesystem tree."""

    MANIFEST_VERSION: int = BACKUP_MANIFEST_VERSION
    SNAPSHOT_CONTRACT: str = BACKUP_SNAPSHOT_CONTRACT
    USER_DIRECTORIES: frozenset[str] = BACKUP_USER_DIRECTORIES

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
