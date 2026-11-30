"""Contents and comparison rules for a backup tree."""

from dataclasses import dataclass
from typing import TypedDict

from constants import BACKUP_USER_DIRECTORIES


class FileEntry(TypedDict):
    size: int
    sha256: str


class TreeManifest(TypedDict):
    files: dict[str, FileEntry]
    directories: list[str]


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
                if self.is_user_path(path) == user_paths
            },
            directories=[
                path for path in self.directories if self.is_user_path(path) == user_paths
            ],
        )

    @staticmethod
    def is_user_path(path: str) -> bool:
        return path.split("/", 1)[0].lower() in BACKUP_USER_DIRECTORIES
