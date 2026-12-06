import logging
import os
from pathlib import Path
import shutil

from constants import TP2_EXTENSION, WEIDU_SETUP_PREFIX

logger = logging.getLogger(__name__)

# Prefix of the temporary name a mod folder bears while it is moved to its final place
NORMALIZING_PREFIX = "_normalizing_"


class StructureValidator:
    """Validates and normalizes extracted mod directory structures.

    WeiDU mods require a specific directory structure:
    - game_dir/setup-{mod}.exe (or .tp2)
    - game_dir/{mod}/{mod}.tp2 (or setup-{mod}.tp2)

    This validator detects and fixes common extraction issues like:
    - Extra nested directories from archive structure
    - Misplaced mod directories
    - Missing parallel files (setup executables, readme, etc.)
    """

    # Possible TP2 locations in order of preference and reliability
    TP2_SEARCH_PATTERNS: list[str] = [
        f"{{game_dir}}/{{tp2}}{TP2_EXTENSION}",  # Rare: TP2 in root
        f"{{game_dir}}/{WEIDU_SETUP_PREFIX}{{tp2}}{TP2_EXTENSION}",  # Setup TP2 in root
        f"{{game_dir}}/{{tp2}}/{{tp2}}{TP2_EXTENSION}",  # Standard: TP2 in mod folder
        f"{{game_dir}}/{{tp2}}/{WEIDU_SETUP_PREFIX}{{tp2}}{TP2_EXTENSION}",  # Setup TP2 in folder
    ]

    @staticmethod
    def validate_structure(game_dir: Path, tp2_name: str) -> tuple[bool, Path | None]:
        """Whether the mod's TP2 is at one of the expected locations, and its path."""
        for pattern in StructureValidator.TP2_SEARCH_PATTERNS:
            tp2_path = Path(pattern.format(game_dir=game_dir, tp2=tp2_name))
            if tp2_path.is_file():
                return True, tp2_path

        logger.warning(f"No valid TP2 found for mod '{tp2_name}' in {game_dir}")
        return False, None

    @staticmethod
    def normalize_structure(temp_dir: Path, tp2_name: str | None = None) -> bool:
        """Normalize extracted mod structure inside the temp directory.

        After normalization, structure will be either:
        - temp_dir/setup-{tp2_name}.tp2
        - temp_dir/{tp2_name}/setup-{tp2_name}.tp2
        """
        if not tp2_name:
            logger.info(f"Flattening directory structure: {temp_dir}")
            StructureValidator.flatten_single_child_directories(temp_dir)
            return True

        tp2_path = StructureValidator.find_tp2(temp_dir, tp2_name)
        if tp2_path is None:
            logger.error(f"TP2 not found for '{tp2_name}' in {temp_dir}")
            return False

        tp2_dir = tp2_path.parent

        if tp2_dir in (temp_dir, temp_dir / tp2_name):
            return True

        logger.info(f"Normalizing mod structure: {tp2_name}")

        try:
            if tp2_dir.name.lower() == tp2_name.lower():
                # The mod folder leaves its parents under a free name: on a case-insensitive
                # file system, a parent may already answer to the final one (Mod/Mod/mod.tp2)
                moved_dir = StructureValidator._free_path(temp_dir, tp2_name)
                shutil.move(str(tp2_dir), str(moved_dir))
                intermediate = tp2_dir.parent
            else:
                moved_dir = None
                target = temp_dir if (tp2_dir / tp2_name).is_dir() else temp_dir / tp2_name
                target.mkdir(exist_ok=True)
                for item in list(tp2_dir.iterdir()):
                    if not (dest := target / item.name).exists():
                        shutil.move(str(item), str(dest))
                intermediate = tp2_dir

            # Move remaining siblings then delete intermediate, never the root itself
            # (a mod folder named with another case, on a case-sensitive file system)
            if intermediate != temp_dir:
                for item in list(intermediate.iterdir()):
                    if not (dest := temp_dir / item.name).exists():
                        shutil.move(str(item), str(dest))
                shutil.rmtree(str(intermediate), ignore_errors=True)

            if moved_dir is not None:
                StructureValidator._settle_mod_dir(moved_dir, temp_dir / tp2_name)

        except Exception as e:
            logger.error(
                f"Failed to normalize mod structure for '{tp2_name}': {e}", exc_info=True
            )
            return False

        return True

    @staticmethod
    def _free_path(directory: Path, name: str) -> Path:
        """Return a path of the directory that no entry uses, derived from a name."""
        candidate = directory / f"{NORMALIZING_PREFIX}{name}"
        index = 1
        while candidate.exists():
            index += 1
            candidate = directory / f"{NORMALIZING_PREFIX}{name}_{index}"
        return candidate

    @staticmethod
    def _settle_mod_dir(moved_dir: Path, mod_dir: Path) -> None:
        """Give the moved mod folder its final name, or merge it into the folder holding it.

        The final folder only remains when the archive also keeps other files
        there: those already present are kept, as when flattening.
        """
        if not mod_dir.exists():
            moved_dir.rename(mod_dir)
            return

        for item in list(moved_dir.iterdir()):
            if not (dest := mod_dir / item.name).exists():
                shutil.move(str(item), str(dest))
        shutil.rmtree(str(moved_dir), ignore_errors=True)

    @staticmethod
    def find_tp2(temp_dir: Path, tp2_name: str) -> Path | None:
        """Return the preferred TP2 for a mod, walking the tree only once.

        A plain ``{tp2}.tp2`` wins over ``setup-{tp2}.tp2``. Within a name,
        a TP2 in a folder named after the mod wins: a copy the author left
        in a subfolder of the mod (``Mod/tisee/mod.tp2``) is not its
        installer. Then the deepest path wins and the first one walked
        breaks ties. Names are compared like the platform compares paths,
        as ``rglob`` does.
        """
        mod_folder = os.path.normcase(tp2_name)
        candidate_names = [
            os.path.normcase(f"{name}{TP2_EXTENSION}")
            for name in (tp2_name, f"{WEIDU_SETUP_PREFIX}{tp2_name}")
        ]
        best_paths: list[Path | None] = [None] * len(candidate_names)
        best_keys: list[tuple[bool, int]] = [(False, 0)] * len(candidate_names)

        for path in temp_dir.rglob(f"*{TP2_EXTENSION}"):
            name = os.path.normcase(path.name)
            if name not in candidate_names:
                continue

            rank = candidate_names.index(name)
            key = (os.path.normcase(path.parent.name) == mod_folder, len(path.parts))
            if best_paths[rank] is None or key > best_keys[rank]:
                best_paths[rank], best_keys[rank] = path, key

        return next((path for path in best_paths if path is not None), None)

    @staticmethod
    def flatten_single_child_directories(root_dir: Path) -> None:
        """Move up the content of a directory holding a single subdirectory and no file.

        Repeated while it applies: archives often wrap their content in a root folder.
        """
        root_dir = Path(root_dir)

        if not root_dir.is_dir():
            logger.warning(f"Cannot flatten non-directory: {root_dir}")
            return

        iteration_count = 0
        max_iterations = 100  # Prevent infinite loops

        while iteration_count < max_iterations:
            iteration_count += 1

            try:
                entries = list(root_dir.iterdir())
            except PermissionError as e:
                logger.error(f"Permission denied accessing {root_dir}: {e}")
                break

            subdirs = [e for e in entries if e.is_dir()]
            files = [e for e in entries if e.is_file()]

            # Stop if multiple items or any files exist
            if len(files) > 0 or len(subdirs) != 1:
                logger.debug(
                    f"Flattening stopped at {root_dir}: {len(files)} files, {len(subdirs)} dirs"
                )
                break

            single_subdir = subdirs[0]
            logger.debug(f"Flattening: moving contents of {single_subdir.name} up to parent")

            try:
                for item in single_subdir.iterdir():
                    target = root_dir / item.name
                    if target.exists():
                        logger.warning(
                            f"Conflict during flattening: {target} already exists, skipping"
                        )
                        continue
                    shutil.move(str(item), str(root_dir))

                single_subdir.rmdir()

            except (PermissionError, OSError) as e:
                logger.error(f"Error moving contents from {single_subdir}: {e}")
                break

        if iteration_count >= max_iterations:
            logger.warning(f"Flattening stopped: max iterations reached for {root_dir}")
