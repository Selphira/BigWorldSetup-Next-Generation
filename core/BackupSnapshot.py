"""Verified directory snapshots and restoration manifest composition."""

from dataclasses import dataclass
import hashlib
from pathlib import Path
from typing import Iterator

from constants import (
    BACKUP_HASH_CHUNK_SIZE,
    BACKUP_MANIFEST_VERSION,
    BACKUP_SNAPSHOT_CONTRACT,
    BACKUP_USER_DIRECTORIES,
)
from core.BackupManifest import BackupManifest, FileEntry, TreeManifest
from core.ByteProgress import ByteProgress
from core.PathSafety import PathSafety
from core.TranslationManager import tr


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
        buffer = bytearray(BACKUP_HASH_CHUNK_SIZE)
        for path, relative in self._entries():
            if path.is_dir():
                directories.append(relative)
            else:
                digest = self._hash_file(path, buffer)
                files[relative] = {"size": path.stat().st_size, "sha256": digest}
        return {"files": files, "directories": sorted(directories)}

    def verify(self, expected: TreeManifest) -> None:
        if self.inventory() != expected:
            raise RuntimeError(tr("backup_manager.error.integrity_mismatch"))

    def signature(self) -> TreeSignature:
        """Record sizes and modification times without reading file contents."""
        files: dict[str, tuple[int, int]] = {}
        directories: list[str] = []
        for path, relative in self._entries():
            if path.is_dir():
                directories.append(relative)
            else:
                status = path.stat()
                files[relative] = (status.st_size, status.st_mtime_ns)
        return TreeSignature(files=files, directories=tuple(sorted(directories)))

    def verify_unchanged(self, signature: TreeSignature) -> None:
        if self.signature() != signature:
            raise RuntimeError(tr("backup_manager.error.integrity_mismatch"))

    @staticmethod
    def byte_size(manifest: TreeManifest) -> int:
        return BackupManifest.from_dict(manifest).byte_size

    @classmethod
    def restored_manifest(cls, snapshot: TreeManifest, current: TreeManifest) -> TreeManifest:
        """Replace user directories entirely, preserving current additions and deletions."""

        backup_manifest = BackupManifest.from_dict(snapshot)
        current_manifest = BackupManifest.from_dict(current)
        return backup_manifest.with_current_user_files(current_manifest).to_dict()

    def _entries(self) -> Iterator[tuple[Path, str]]:
        """Yield every directory and regular file with its relative POSIX path."""
        root = self._root
        PathSafety.reject_links(root)
        if not root.is_dir():
            raise RuntimeError(tr("backup_manager.error.game_files_missing"))

        # Top-down, every directory is checked before its content: each entry only
        # needs its own check, its parents being the root chain or checked entries.
        for directory, folders, names in root.walk(
            follow_symlinks=False, on_error=PathSafety.raise_walk_error
        ):
            for name in sorted(folders + names):
                path = directory / name
                PathSafety.reject_link(path)
                if not path.is_dir() and not path.is_file():
                    raise RuntimeError(tr("backup_manager.error.unsafe_path"))
                yield path, path.relative_to(root).as_posix()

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
