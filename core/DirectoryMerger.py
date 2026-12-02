from dataclasses import dataclass, field
import errno
import logging
import os
from pathlib import Path
import shutil
import stat
import uuid

# Siblings created by DirectoryMerger while it replaces a destination item
MERGE_TEMPORARY_PREFIX = ".bws-ng-merge-"


logger = logging.getLogger(__name__)


@dataclass
class MergeResult:
    """Result of a directory merge operation.

    Attributes:
        moved_files: Number of files placed at the destination
        moved_dirs: Number of directories moved or merged
        skipped: Number of non-regular items left in the source
        errors: List of (path, error_message) tuples
        overwritten_paths: Destinations replaced, so that every collision is traceable
    """

    moved_files: int = 0
    moved_dirs: int = 0
    skipped: int = 0
    errors: list[tuple[Path, str]] = field(default_factory=list)
    overwritten_paths: list[Path] = field(default_factory=list)

    @property
    def success(self) -> bool:
        """Check if merge completed without errors."""
        return not self.errors

    def __str__(self) -> str:
        return (
            f"MergeResult(moved={self.moved_files + self.moved_dirs}, skipped={self.skipped}, "
            f"overwritten={len(self.overwritten_paths)}, errors={len(self.errors)})"
        )


class DirectoryMerger:
    """Merge a directory into another, overwriting files without asking.

    Directories are merged recursively; every replaced file is listed in
    `MergeResult.overwritten_paths`. An item of another type at the destination
    is a failure that leaves both sides untouched.
    """

    def merge_directories(self, source: Path, destination: Path) -> MergeResult:
        """Merge source into destination, then remove source if nothing failed.

        Raises:
            ValueError: If source doesn't exist or isn't a directory
        """
        if not source.exists():
            raise ValueError(f"Source directory does not exist: {source}")
        if not source.is_dir():
            raise ValueError(f"Source is not a directory: {source}")

        destination.mkdir(parents=True, exist_ok=True)
        logger.info(f"Merging {source} -> {destination}")

        result = MergeResult()
        try:
            self._merge_recursive(source, destination, result)
            if result.success:
                self._remove_source(source)
        except Exception as e:
            logger.error(f"Unexpected error during merge: {e}", exc_info=True)
            result.errors.append((source, str(e)))

        logger.info(f"Merge completed: {result}")
        return result

    @staticmethod
    def _remove_source(source: Path) -> None:
        """Remove the emptied source; a leftover does not undo a completed merge."""
        try:
            shutil.rmtree(source)
            logger.info(f"Removed source directory: {source}")
        except OSError as e:
            logger.error(f"Failed to remove source directory {source}: {e}")

    # ========================================================================
    # Merge Traversal
    # ========================================================================

    def _merge_recursive(self, source: Path, destination: Path, result: MergeResult) -> None:
        try:
            with os.scandir(source) as listing:
                entries = list(listing)
        except PermissionError as e:
            logger.error(f"Cannot read source directory {source}: {e}")
            result.errors.append((source, f"Permission denied: {e}"))
            return

        for entry in entries:
            item = Path(entry.path)
            dest_item = destination / entry.name

            try:
                if entry.is_file():
                    self._merge_file(item, dest_item, result)
                elif entry.is_dir():
                    self._merge_directory(item, dest_item, result)
                else:
                    logger.warning(f"Skipping non-regular item: {item}")
                    result.skipped += 1
            except Exception as e:
                logger.error(f"Error merging {item}: {e}", exc_info=True)
                result.errors.append((item, str(e)))

    def _merge_file(self, source_file: Path, dest_file: Path, result: MergeResult) -> None:
        """Place a file; on OSError the destination is unchanged."""
        dest_mode = self._existing_mode(dest_file)
        if dest_mode is not None and stat.S_ISDIR(dest_mode):
            raise IsADirectoryError(f"A directory exists where a file is expected: {dest_file}")

        self._replace_file(source_file, dest_file)
        result.moved_files += 1
        if dest_mode is None:
            logger.debug(f"Moved file: {source_file.name}")
            return
        result.overwritten_paths.append(dest_file)
        logger.debug(f"Overwrote file: {dest_file}")

    def _merge_directory(self, source_dir: Path, dest_dir: Path, result: MergeResult) -> None:
        """Move or merge a directory; on OSError the destination is unchanged."""
        dest_mode = self._existing_mode(dest_dir)
        if dest_mode is None:
            shutil.move(str(source_dir), str(dest_dir))
            result.moved_dirs += 1
            logger.debug(f"Moved directory: {source_dir.name}")
            return

        if not stat.S_ISDIR(dest_mode):
            raise NotADirectoryError(f"A file exists where a directory is expected: {dest_dir}")

        self._merge_recursive(source_dir, dest_dir, result)
        result.moved_dirs += 1

    @staticmethod
    def _existing_mode(path: Path) -> int | None:
        """Mode of the item at path, None when there is none."""
        try:
            return path.stat().st_mode
        except OSError:
            return None

    # ========================================================================
    # Placement
    # ========================================================================

    @staticmethod
    def _replace_file(source_file: Path, dest_file: Path) -> None:
        """Move a file onto its destination without deleting the destination first.

        ``os.replace`` swaps the file atomically, so a failure leaves both the
        source and the existing destination untouched. When the destination is
        on another volume, the file is first copied next to it, and the source
        is only removed once the replacement is done.
        """
        try:
            os.replace(source_file, dest_file)
            return
        except OSError as error:
            if error.errno != errno.EXDEV:
                raise

        temporary_file = dest_file.with_name(
            f"{MERGE_TEMPORARY_PREFIX}{dest_file.name}-{uuid.uuid4().hex}"
        )
        try:
            shutil.copy2(source_file, temporary_file)
            os.replace(temporary_file, dest_file)
        except OSError:
            temporary_file.unlink(missing_ok=True)
            raise
        source_file.unlink()
