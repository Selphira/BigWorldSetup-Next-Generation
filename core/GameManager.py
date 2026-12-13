import logging
from pathlib import Path

from core.atomic_io import read_json
from core.GameModels import GameDefinition
from core.PathCase import resolve_case
from core.Platform import is_program
from core.validators.FolderRelationshipValidator import FolderRelationshipValidator

logger = logging.getLogger(__name__)


class GameManager:
    """Loads all game definitions from the games/*.json of the catalogue

    Provides access to:
    - Game list
    - Sequence definitions
    - Basic validation helpers
    """

    def __init__(self, games_dir: Path) -> None:
        self.games: dict[str, GameDefinition] = {}
        self.games_dir = games_dir

    # ----------------------------------------------------------------------
    # PUBLIC API
    # ----------------------------------------------------------------------

    def load_games(self) -> None:
        """Load all JSON definitions from the games directory"""
        if not self.games_dir.exists():
            raise RuntimeError(f"Game directory not found: {self.games_dir}")

        for file in self.games_dir.glob("*.json"):
            try:
                game_def = self._load_game_file(file)
                self.games[game_def.id] = game_def
                logger.info(f"Loaded game: {game_def.id}")
            except Exception as e:
                logger.error(f"Failed to load game file {file.name}: {e}")

    def get(self, game_id: str) -> GameDefinition | None:
        """Return GameDefinition or None."""
        return self.games.get(game_id)

    def get_all(self):
        """Return all loaded games."""
        return list(self.games.values())

    def folder_of(self, game_code: str, game_folders: dict[str, str]) -> Path | None:
        """First configured folder matching one of the game's folder keys.

        None when the game is unknown or has no configured folder.
        """
        game = self.get(game_code)
        if not game:
            return None

        folder_keys = game.get_folder_keys()
        for folder_key, path in game_folders.items():
            if folder_key in folder_keys:
                return Path(path)
        return None

    def folders_of(self, game_code: str, game_folders: dict[str, str]) -> list[Path]:
        """Configured folders of a game, in the order of its folder keys.

        One per folder key (two for EET); empty when the game is unknown or has
        none configured.
        """
        game = self.get(game_code)
        if not game:
            return []

        return [
            Path(game_folders[folder_key])
            for folder_key in game.get_folder_keys()
            if game_folders.get(folder_key)
        ]

    def executable_of(self, game_code: str | None, game_folders: dict[str, str]) -> Path | None:
        """Executable launching a game once installed, from the folder of its last sequence.

        None when the game, its folder or its executable cannot be found.
        """
        game = self.get(game_code)
        if game is None:
            return None
        folder = self.folder_of(game.sequences[-1].game, game_folders)
        if folder is None:
            return None
        return self.find_executable(game, folder)

    def is_ready(
        self,
        game_code: str | None,
        game_folders: dict[str, str],
        download_folder: str | None,
        backup_folder: str | None,
    ) -> bool:
        """Whether a game and all its folders are configured, exist and do not overlap."""
        game_def = self.get(game_code)
        if not game_def:
            return False

        folders = [backup_folder, download_folder]
        for sequence_game in game_def.sequence_games():
            game = self.get(sequence_game)
            if not game:
                return False
            for folder_key in game.get_folder_keys():
                path = game_folders.get(folder_key)
                if not path:
                    return False
                folders.append(path)

        if not all(path and Path(path).exists() for path in folders):
            return False
        return FolderRelationshipValidator().validate(folders)[0]

    def find_executable(self, game: GameDefinition, folder: Path) -> Path | None:
        """Executable of the game installed last, among the files its folder must hold.

        Args:
            game: Selected game
            folder: Game folder of its last sequence

        Returns:
            The first required executable present in the folder, None when there is none
        """
        sequence = game.sequences[-1]
        referenced = self.get(sequence.game) or game
        rule = referenced.sequences[0].validation
        for group in rule.required_files if rule else ():
            for name in group.files:
                path = resolve_case(folder, name)
                if path is not None and is_program(path):
                    return path
        return None

    # ----------------------------------------------------------------------
    # INTERNALS
    # ----------------------------------------------------------------------

    @staticmethod
    def _load_game_file(path: Path) -> GameDefinition:
        """Parse one JSON file and return a GameDefinition instance."""
        return GameDefinition.from_dict(read_json(path))
