"""Full verified game snapshots with recoverable restoration transactions."""

from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
import logging
from pathlib import Path
import shutil
import tempfile
from typing import Iterator
from uuid import uuid4

from constants import (
    BACKUP_MANIFEST_VERSION,
    BACKUP_USER_DIRECTORIES,
    RESTORE_JOURNAL_FILE,
    WEIDU_LOG_NAME,
)
from core.atomic_io import read_json, read_json_object, write_json_atomic
from core.BackupInfo import BackupInfo
from core.BackupSnapshot import (
    BACKUP_SNAPSHOT_CONTRACT,
    OPEN_RESTORE_PHASES,
    BackupManifest,
    BackupSnapshot,
    RestorePhase,
    RestoreTransaction,
    TreeSignature,
)
from core.ByteProgress import ByteProgress, ProgressCallback
from core.PathSafety import PathSafety, UnsafePathError
from core.TranslationManager import tr
from core.WeiDULogParser import WeiDULogParser

# Free space required before writing, as a multiple of the bytes to write
BACKUP_SPACE_MARGIN = 1.5
BACKUP_MANIFEST_FILE = "manifest.json"
# Prefix of the restoration folders created beside the game folder
RESTORE_DIR_PREFIX = ".bws_restore_"


logger = logging.getLogger(__name__)


class BackupError(RuntimeError):
    """Refused or failed backup operation, whose message is ready to show."""

    def __init__(self, message: str, recovery_dir: Path | None = None) -> None:
        super().__init__(message)
        # Restoration folder kept to recover the game, when the failure left one
        self.recovery_dir: Path | None = recovery_dir


class _UnreadableBackup(BackupError):
    """The backup metadata cannot be located or loaded at all."""


@dataclass(frozen=True)
class _StoredBackup:
    """Metadata and manifest read once and checked against each other."""

    info: BackupInfo
    manifest: BackupManifest
    game_files_dir: Path


@dataclass(frozen=True)
class PendingRestore:
    """Restoration interrupted before its end, which recover_restore can undo.

    `journal_error` is set when its journal cannot be read: nothing tells then
    whether the game was moved, and only the user can check the folder.
    """

    directory: Path
    game_dir: Path
    journal_error: str | None = None


class BackupManager:
    """Manages game backups: creation, restoration, validation.

    Public operations raise BackupError, whose message is shown as is.
    """

    # Directory and file structure
    METADATA_FILE = "backup_metadata.json"
    GAME_FILES_DIR = "game_files"
    REMOVED_DIR_PREFIX = "removed"

    def __init__(self) -> None:
        self._backup_root: Path | None = None

    def set_backup_root(self, backup_root: Path | str) -> None:
        self._backup_root = Path(backup_root)

    # ========================================
    # Public API
    # ========================================

    def create_backup(
        self,
        game_code: str,
        game_name: str,
        game_path: Path,
        progress_callback: ProgressCallback,
        *,
        custom_name: str = "",
        notes: str = "",
    ) -> BackupInfo:
        """Create a backup of a game directory.

        Args:
            game_code: Game code
            game_name: Game name
            game_path: Game directory to back up
            progress_callback: Receives the progress message, current and total
            custom_name: Name given by the user, the backup ID being shown when empty
            notes: User notes

        Returns:
            The created backup
        """
        if not self._backup_root:
            raise BackupError(tr("backup_manager.error.no_backup_directory"))
        if not game_path.exists():
            raise BackupError(
                tr("backup_manager.error.game_directory_not_found", path=str(game_path))
            )

        candidate: Path | None = None
        try:
            self._check_paths(game_path)
            self._backup_root.mkdir(parents=True, exist_ok=True)
            progress = ByteProgress(progress_callback)
            progress.show(tr("backup_manager.progress.analyzing_files"))

            # Taken before hashing, the signature reveals any write made during the copy.
            source = BackupSnapshot(game_path, progress)
            source_signature = source.signature()
            if not source_signature.files:
                raise BackupError(tr("backup_manager.error.no_files_to_backup"))

            game_bytes = source_signature.byte_size
            self._check_free_space(game_bytes)
            # Every byte is hashed, copied, then hashed again in the copy.
            progress.expect(game_bytes * 3)

            expected = source.inventory()
            expected_manifest = BackupManifest.from_dict(expected)

            backup_id = self._generate_backup_id(game_code)
            backup_dir = self.backup_directory(backup_id)
            candidate = Path(tempfile.mkdtemp(prefix=".candidate_", dir=self._backup_root))
            game_files_dir = candidate / self.GAME_FILES_DIR

            game_files_dir.mkdir()
            self._copy_files(expected_manifest, game_path, game_files_dir, progress)

            progress.show(tr("backup_manager.progress.verifying_copy"))
            BackupSnapshot(game_files_dir, progress).verify(expected)
            source.verify_unchanged(source_signature)

            write_json_atomic(
                candidate / BACKUP_MANIFEST_FILE,
                {
                    "version": BACKUP_MANIFEST_VERSION,
                    "contract": BACKUP_SNAPSHOT_CONTRACT,
                    "game_code": game_code,
                    "game_path": str(game_path.resolve()),
                    "tree": expected,
                },
            )

            backup_info = BackupInfo(
                backup_id=backup_id,
                game_code=game_code,
                game_name=game_name,
                game_path=game_path.resolve(),
                creation_date=datetime.now(),
                total_size=expected_manifest.byte_size,
                file_count=len(expected_manifest.files),
                is_modded=self.is_game_modded(game_path),
                custom_name=custom_name,
                notes=notes,
            )

            write_json_atomic(candidate / self.METADATA_FILE, backup_info.to_dict())
            candidate.rename(backup_dir)
            progress.complete(tr("backup_manager.progress.backup_complete"))
            logger.info("Backup created: %s", backup_id)
            return backup_info

        except RuntimeError as error:
            # Path, space and integrity checks raise translated messages
            logger.exception("Backup creation failed")
            raise BackupError(str(error)) from error
        except Exception as error:
            logger.exception("Backup creation failed")
            raise BackupError(
                tr("backup_manager.error.backup_creation_failed", error=str(error))
            ) from error
        finally:
            # Once renamed, the candidate is the backup: only an abandoned one remains here
            if candidate is not None and candidate.exists():
                self._discard_candidate(candidate)

    def restore_backup(
        self,
        backup_id: str,
        game_path: Path,
        progress_callback: ProgressCallback,
    ) -> Path:
        """Restore a backup to a game directory.

        Returns:
            The restoration folder, which keeps the replaced game files

        Raises:
            BackupError: Carries the restoration folder when the failure left one
        """
        transaction: RestoreTransaction | None = None
        progress = ByteProgress(progress_callback)

        try:
            transaction = self._prepare_restore(backup_id, game_path, progress)
            transaction.save_phase(RestorePhase.PREPARING)

            self._copy_backup_for_restore(transaction, progress)
            self._preserve_current_user_files(transaction, progress)
            prepared_signature = self._verify_prepared_game(transaction, progress)

            self._save_current_game(transaction)
            self._activate_prepared_game(transaction)
            self._verify_restored_game(transaction, prepared_signature)

        except Exception as error:
            raise self._restore_error(transaction, error) from error

        progress.complete(tr("backup_manager.progress.restoration_complete"))
        logger.info("Backup restored: %s; recovery: %s", backup_id, transaction.directory)
        return transaction.directory

    def pending_restores(self, game_dirs: Iterable[Path]) -> list[PendingRestore]:
        """Restorations left open beside these game folders, oldest folder name first.

        Those whose journal cannot be read are listed too, with their error.
        """
        pending: dict[Path, PendingRestore] = {}
        for game_dir in {Path(game_dir).resolve() for game_dir in game_dirs}:
            if not game_dir.parent.is_dir():
                continue

            for directory in game_dir.parent.glob(f"{RESTORE_DIR_PREFIX}*"):
                try:
                    journal = read_json_object(directory / RESTORE_JOURNAL_FILE)
                except FileNotFoundError:
                    # Written before any move: without it the game was never moved
                    continue
                except (OSError, ValueError) as error:
                    logger.error("Unreadable restoration journal in %s: %s", directory, error)
                    pending[directory] = PendingRestore(directory, game_dir, str(error))
                    continue
                if (
                    journal.get("phase") in OPEN_RESTORE_PHASES
                    and Path(journal.get("target", "")) == game_dir
                ):
                    pending[directory] = PendingRestore(directory, game_dir)

        return sorted(pending.values(), key=lambda restore: restore.directory)

    def recover_restore(self, transaction: Path) -> None:
        """Restore the pre-operation tree from a journal, retaining all recovery data."""
        try:
            PathSafety.reject_links(transaction)
            journal = read_json(transaction / RESTORE_JOURNAL_FILE)
            game_dir = Path(journal["target"])
            recovery_dir = transaction / "original"
            rollback_dir = transaction / f"rollback_{uuid4().hex}"
            original_manifest = BackupManifest.from_dict(journal["original"])

            if (
                journal["version"] != BACKUP_MANIFEST_VERSION
                or not game_dir.is_absolute()
                or transaction.resolve().parent != game_dir.parent.resolve()
                or not transaction.name.startswith(RESTORE_DIR_PREFIX)
            ):
                raise RuntimeError(tr("backup_manager.error.unsafe_path"))
            PathSafety.independent_paths(game_dir, transaction)

            if recovery_dir.exists():
                BackupSnapshot(recovery_dir).verify(original_manifest.to_dict())
                self._check_space(game_dir.parent, original_manifest.byte_size)

                shutil.copytree(recovery_dir, rollback_dir)
                BackupSnapshot(rollback_dir).verify(original_manifest.to_dict())

                if game_dir.exists():
                    BackupSnapshot(game_dir).inventory()
                    game_dir.rename(transaction / f"interrupted_{uuid4().hex}")

                rollback_dir.rename(game_dir)

            # Never moved aside, or put back: the game must match its state before the restore
            BackupSnapshot(game_dir).verify(original_manifest.to_dict())

            journal["phase"] = RestorePhase.ROLLED_BACK.value
            write_json_atomic(transaction / RESTORE_JOURNAL_FILE, journal)

        except Exception as error:
            logger.exception("Recovery failed: %s", transaction)
            raise BackupError(
                tr("backup_manager.error.restore_failed", error=str(error))
            ) from error

    def delete_backup(self, backup_id: str) -> None:
        backup_dir = self.backup_directory(backup_id)
        if not backup_dir.exists():
            raise BackupError(tr("backup_manager.error.backup_not_found", id=backup_id))

        try:
            shutil.rmtree(backup_dir)
        except OSError as error:
            logger.error("Failed to delete backup %s: %s", backup_id, error)
            raise BackupError(
                tr("backup_manager.error.delete_failed", error=str(error))
            ) from error

        logger.info("Backup deleted: %s", backup_id)

    @staticmethod
    def delete_replaced_files(replaced_dir: Path) -> None:
        """Delete the game files a completed restoration moved aside.

        Raises:
            OSError: The files could not all be deleted
        """
        shutil.rmtree(replaced_dir)
        logger.info("Deleted the game files replaced by a restoration: %s", replaced_dir)

    def list_backups(self, game_codes: list[str] | None = None) -> list[BackupInfo]:
        """List all complete backups, optionally filtered by game codes."""
        backups = []

        if not self._backup_root or not self._backup_root.exists():
            return backups

        for directory in self._backup_root.iterdir():
            # Skip non-directories and removed file directories
            if (
                directory.name.startswith(".")
                or not directory.is_dir()
                or directory.name.startswith(f"{self.REMOVED_DIR_PREFIX}_")
            ):
                continue

            info = self.load_backup_info(directory.name)
            if not info:
                continue

            if game_codes and info.game_code not in game_codes:
                continue

            backups.append(info)

        return sorted(backups, key=lambda b: b.creation_date, reverse=True)

    def load_backup_info(self, backup_id: str) -> BackupInfo | None:
        """Metadata of a complete backup; None when it is unreadable or has no manifest."""
        try:
            backup_dir = self.backup_directory(backup_id)
            if not (backup_dir / BACKUP_MANIFEST_FILE).exists():
                return None
            metadata = read_json(backup_dir / self.METADATA_FILE)
            return self._backup_info(backup_id, metadata)

        except FileNotFoundError:
            return None
        except Exception as e:
            logger.error("Failed to load backup metadata for %s: %s", backup_id, e)
            return None

    def validate_backup(self, backup_id: str) -> None:
        """Verify snapshot identity, file paths, sizes, hashes and empty directories."""
        try:
            backup = self._read_backup(backup_id)
            BackupSnapshot(backup.game_files_dir).verify(backup.manifest.to_dict())

        except BackupError:
            raise
        except Exception as e:
            logger.error("Failed to validate backup %s: %s", backup_id, e)
            raise BackupError(tr("backup_manager.error.validation_failed", error=str(e))) from e

    def is_game_modded(self, game_path: Path) -> bool:
        """Check if a game has mods installed by examining WeiDU.log."""
        try:
            return any(WeiDULogParser().iter_entries(game_path / WEIDU_LOG_NAME))
        except FileNotFoundError:
            return False

    def update_backup_metadata(
        self,
        backup_id: str,
        custom_name: str | None = None,
        notes: str | None = None,
    ) -> None:
        backup_info = self.load_backup_info(backup_id)
        if not backup_info:
            raise BackupError(tr("backup_manager.error.backup_not_found", id=backup_id))

        if custom_name is not None:
            backup_info.custom_name = custom_name
        if notes is not None:
            backup_info.notes = notes

        try:
            self._save_metadata(backup_info)
        except OSError as e:
            logger.error("Failed to update backup metadata for %s: %s", backup_id, e)
            raise BackupError(
                tr("backup_manager.error.metadata_update_failed", error=str(e))
            ) from e

    def calculate_backup_size(self, game_path: Path) -> int:
        """Calculate total size of files to be backed up in bytes."""
        return BackupSnapshot(game_path).signature().byte_size

    def get_free_space(self) -> int:
        """Get free space in backup directory in bytes."""
        return shutil.disk_usage(self._backup_root).free if self._backup_root else 0

    def backup_directory(self, backup_id: str) -> Path:
        """Folder of a backup, refused when its identifier or a link leads out of the root."""
        if not self._backup_root:
            raise BackupError(tr("backup_manager.error.no_backup_directory"))

        unsafe_path = BackupError(tr("backup_manager.error.unsafe_path"))
        if (
            not backup_id
            or backup_id in {".", ".."}
            or any(char in backup_id for char in "/\\:")
            or backup_id.startswith(".")
            or backup_id.endswith((".", " "))
        ):
            raise unsafe_path

        destination = self._backup_root / backup_id
        try:
            PathSafety.reject_links(destination)
        except UnsafePathError as error:
            raise unsafe_path from error
        if destination.resolve().parent != self._backup_root.resolve():
            raise unsafe_path
        return destination

    # ========================================
    # Restoration steps
    # ========================================

    def _prepare_restore(
        self, backup_id: str, game_path: Path, progress: ByteProgress
    ) -> RestoreTransaction:
        self._check_paths(game_path)

        game_dir = game_path.resolve()
        with self._backup_refusals(backup_id):
            backup = self._read_backup(backup_id)
        if game_dir != backup.info.game_path.resolve():
            raise RuntimeError(tr("backup_manager.error.different_target"))

        # Taken before hashing, the signature reveals any later write to the game.
        backup_manifest = backup.manifest
        current_signature = BackupSnapshot(game_dir).signature()
        self._check_space(
            game_dir.parent, backup_manifest.byte_size + current_signature.byte_size
        )
        progress.expect(self._restore_byte_count(backup_manifest, current_signature))

        # The manifest verified here is the one restored: it is not read again.
        progress.show(tr("backup_manager.progress.verifying_backup"))
        with self._backup_refusals(backup_id):
            BackupSnapshot(backup.game_files_dir, progress).verify(backup_manifest.to_dict())

        progress.show(tr("backup_manager.progress.analyzing_files"))
        current_manifest = BackupManifest.from_dict(
            BackupSnapshot(game_dir, progress).inventory()
        )
        restored_manifest = backup_manifest.with_current_user_files(current_manifest)

        # Staging beside the game keeps both renames on the same volume.
        transaction_dir = Path(tempfile.mkdtemp(prefix=RESTORE_DIR_PREFIX, dir=game_dir.parent))
        return RestoreTransaction(
            backup_id=backup_id,
            game_dir=game_dir,
            backup_files_dir=backup.game_files_dir,
            directory=transaction_dir,
            current_manifest=current_manifest,
            current_signature=current_signature,
            backup_manifest=backup_manifest,
            restored_manifest=restored_manifest,
        )

    @staticmethod
    def _restore_byte_count(
        backup_manifest: BackupManifest, current_signature: TreeSignature
    ) -> int:
        """Bytes hashed and copied by a restoration, the scale of its progress."""
        restored_bytes = (
            backup_manifest.without_user_files().byte_size + current_signature.user_byte_size
        )
        verified_bytes = backup_manifest.byte_size + current_signature.byte_size
        # The restored tree is copied once, then hashed once in its staging folder.
        return verified_bytes + restored_bytes * 2

    def _copy_backup_for_restore(
        self, transaction: RestoreTransaction, progress: ByteProgress
    ) -> None:
        """Copy the backup game files; user directories come from the current game."""
        prepared_dir = transaction.prepared_game_dir

        progress.show(tr("backup_manager.progress.restoring_backup"))
        prepared_dir.mkdir()
        self._copy_files(
            transaction.backup_manifest.without_user_files(),
            transaction.backup_files_dir,
            prepared_dir,
            progress,
        )

    def _preserve_current_user_files(
        self, transaction: RestoreTransaction, progress: ByteProgress
    ) -> None:
        prepared_dir = transaction.prepared_game_dir

        # Whole user directories are copied so that deleted saves do not reappear.
        for item in transaction.game_dir.iterdir():
            if item.name.lower() in BACKUP_USER_DIRECTORIES:
                progress.show(tr("backup_manager.progress.copying_file", file=item.name))
                self._transfer(item, prepared_dir / item.name, move=False)

        progress.advance(transaction.current_manifest.user_files().byte_size)

    def _verify_prepared_game(
        self, transaction: RestoreTransaction, progress: ByteProgress
    ) -> TreeSignature:
        """Hash the staged game once and check the current game was not modified.

        Returns:
            The staged game signature, enough to check it after its rename
        """
        prepared = BackupSnapshot(transaction.prepared_game_dir, progress)
        prepared_signature = prepared.signature()

        progress.show(tr("backup_manager.progress.verifying_copy"))
        prepared.verify(transaction.restored_manifest.to_dict())
        BackupSnapshot(transaction.game_dir).verify_unchanged(transaction.current_signature)

        transaction.save_phase(RestorePhase.PREPARED)
        return prepared_signature

    def _save_current_game(self, transaction: RestoreTransaction) -> None:
        try:
            transaction.game_dir.rename(transaction.recovery_dir)
        except PermissionError as error:
            raise PermissionError(
                tr(
                    "backup_manager.error.original_move_denied",
                    game=str(transaction.game_dir),
                    error=str(error),
                )
            ) from error
        transaction.save_phase(RestorePhase.ORIGINAL_SAVED)

    def _activate_prepared_game(self, transaction: RestoreTransaction) -> None:
        transaction.prepared_game_dir.rename(transaction.game_dir)
        # Recorded at once: a crash during the check below must not offer to
        # undo a restoration whose game is already in place.
        transaction.save_phase(RestorePhase.COMPLETE)

    def _verify_restored_game(
        self, transaction: RestoreTransaction, prepared_signature: TreeSignature
    ) -> None:
        # The rename moves the hashed tree without rewriting it: sizes and dates suffice.
        try:
            BackupSnapshot(transaction.game_dir).verify_unchanged(prepared_signature)
        except Exception:
            # Open again, so that the next start offers to undo it
            transaction.save_phase(RestorePhase.ORIGINAL_SAVED)
            raise

    def _restore_error(
        self, transaction: RestoreTransaction | None, error: Exception
    ) -> BackupError:
        """Describe the failure, what became of the game folder and what to do next."""
        recovery_dir = transaction.directory if transaction else None
        logger.exception("Restore failed; recovery directory: %s", recovery_dir)
        message = tr("backup_manager.error.restore_failed", error=str(error))

        # The game folder is only altered once it has been moved aside as a whole.
        if transaction is not None and transaction.recovery_dir.exists():
            message += "\n\n" + tr(
                "backup_manager.error.restore_game_moved",
                game=str(transaction.game_dir),
                original=str(transaction.recovery_dir),
            )
        else:
            message += "\n\n" + tr("backup_manager.error.restore_game_untouched")

        if recovery_dir is not None:
            message += "\n\n" + tr(
                "backup_manager.error.recovery_available", path=str(recovery_dir)
            )

        return BackupError(message, recovery_dir)

    # ========================================
    # Filesystem and metadata helpers
    # ========================================

    def _check_paths(self, game_path: Path) -> None:
        if not self._backup_root:
            raise RuntimeError(tr("backup_manager.error.no_backup_directory"))
        PathSafety.independent_paths(game_path, self._backup_root)
        if game_path.resolve() == Path(game_path.resolve().anchor):
            raise RuntimeError(tr("backup_manager.error.unsafe_path"))

    def _generate_backup_id(self, game_code: str) -> str:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        return f"{game_code}_{timestamp}_{uuid4().hex}"

    @staticmethod
    def _discard_candidate(candidate: Path) -> None:
        """Remove an unfinished backup copy without hiding the creation result."""
        try:
            shutil.rmtree(candidate)
        except OSError as e:
            logger.warning("Could not remove unfinished backup %s: %s", candidate, e)

    def _transfer(self, source: Path, destination: Path, *, move: bool) -> None:
        """Copy whole trees or files; shutil.move handles cross-volume transfers."""
        PathSafety.reject_links(source)
        PathSafety.reject_links(destination)
        if move:
            shutil.move(str(source), str(destination))
        elif source.is_dir():
            shutil.copytree(source, destination)
        else:
            shutil.copy2(source, destination)

    def _copy_files(
        self,
        manifest: BackupManifest,
        source_root: Path,
        destination_root: Path,
        progress: ByteProgress,
    ) -> None:
        """Recreate the directories and copy the files listed by a verified manifest.

        Every source is checked again just before its copy, since the tree may have
        changed since it was inventoried; the caller verifies the copy afterwards.
        """
        PathSafety.reject_links(source_root)
        for relative in manifest.directories:
            (destination_root / relative).mkdir(parents=True, exist_ok=True)

        for relative, entry in manifest.files.items():
            source_path = source_root / relative
            PathSafety.reject_links_below(source_root, relative)
            if not source_path.is_file():
                raise RuntimeError(tr("backup_manager.error.unsafe_path"))

            progress.show(tr("backup_manager.progress.copying_file", file=source_path.name))
            shutil.copy2(source_path, destination_root / relative)
            progress.advance(entry["size"])

    @contextmanager
    def _backup_refusals(self, backup_id: str) -> Iterator[None]:
        """Turn a failed backup check into the refusal shown before a restoration."""
        try:
            yield

        except _UnreadableBackup as error:
            raise RuntimeError(tr("backup_manager.error.invalid_backup")) from error

        except BackupError:
            raise

        except Exception as error:
            logger.error("Failed to validate backup %s: %s", backup_id, error)
            raise RuntimeError(
                tr("backup_manager.error.validation_failed", error=str(error))
            ) from error

    def _read_backup(self, backup_id: str) -> _StoredBackup:
        """Read metadata and manifest once and check them against each other.

        The stored files are not hashed here: the caller verifies them against the
        returned manifest. Raises _UnreadableBackup when the metadata cannot be
        loaded, BackupError for the other refusals reported as is, and any
        other error for inconsistent metadata.
        """
        if not self._backup_root:
            raise BackupError(tr("backup_manager.error.no_backup_directory"))

        try:
            backup_dir = self.backup_directory(backup_id)
        except BackupError as error:
            raise _UnreadableBackup(
                tr("backup_manager.error.validation_failed", error=str(error))
            ) from error

        # Missing files are told apart only on failure; invalid metadata is
        # refused only once the game files are known to be present.
        metadata: object = None
        try:
            metadata = read_json(backup_dir / self.METADATA_FILE)
        except (FileNotFoundError, NotADirectoryError) as error:
            if not backup_dir.exists():
                raise _UnreadableBackup(
                    tr("backup_manager.error.backup_directory_not_found")
                ) from error
            raise _UnreadableBackup(tr("backup_manager.error.metadata_missing")) from error
        except (OSError, ValueError) as error:
            logger.error("Failed to load backup metadata for %s: %s", backup_id, error)

        game_files_dir = backup_dir / self.GAME_FILES_DIR
        if not game_files_dir.exists():
            raise BackupError(tr("backup_manager.error.game_files_missing"))

        backup_info = self._backup_info(backup_id, metadata)
        if not backup_info:
            raise _UnreadableBackup(tr("backup_manager.error.invalid_metadata"))

        try:
            manifest_data = read_json(backup_dir / BACKUP_MANIFEST_FILE)
        except FileNotFoundError as error:
            raise RuntimeError(tr("backup_manager.error.invalid_backup")) from error
        manifest = BackupManifest.from_dict(manifest_data["tree"])
        if (
            manifest_data["version"] != BACKUP_MANIFEST_VERSION
            or manifest_data["contract"] != BACKUP_SNAPSHOT_CONTRACT
            or manifest_data["game_code"] != backup_info.game_code
            or Path(manifest_data["game_path"]) != backup_info.game_path.resolve()
            or backup_info.file_count != len(manifest.files)
            or backup_info.total_size != manifest.byte_size
        ):
            raise RuntimeError(tr("backup_manager.error.invalid_metadata"))

        return _StoredBackup(backup_info, manifest, game_files_dir)

    @staticmethod
    def _backup_info(backup_id: str, metadata: object) -> BackupInfo | None:
        """Metadata of this backup; None when unreadable or describing another one."""
        if metadata is None:
            return None
        try:
            info = BackupInfo.from_dict(metadata)
        except Exception as error:
            logger.error("Invalid metadata for backup %s: %s", backup_id, error)
            return None
        return info if info.backup_id == backup_id else None

    def _save_metadata(self, backup_info: BackupInfo) -> None:
        backup_dir = self.backup_directory(backup_info.backup_id)
        write_json_atomic(backup_dir / self.METADATA_FILE, backup_info.to_dict())

    def _check_free_space(self, required_bytes: int) -> None:
        if not self._backup_root:
            raise RuntimeError(tr("backup_manager.error.no_backup_directory"))
        self._check_space(self._backup_root, required_bytes)

    @staticmethod
    def _check_space(path: Path, required_bytes: int) -> None:
        if shutil.disk_usage(path).free < required_bytes * BACKUP_SPACE_MARGIN:
            raise RuntimeError(tr("backup_manager.error.insufficient_disk_space"))
