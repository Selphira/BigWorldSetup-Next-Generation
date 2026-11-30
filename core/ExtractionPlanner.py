"""Plan the archive extractions that an installation order needs."""

from __future__ import annotations

from collections.abc import Callable
import logging
from pathlib import Path

from constants import EXTRACT_DIR, WEIDU_MOD_ID
from core.ArchiveExtractor import ExtractionInfo
from core.ExtractionManifest import ExtractionManifest
from core.GameModels import GameDefinition, GameSequence
from core.Mod import Mod, ModLookup

logger = logging.getLogger(__name__)


class ExtractionPlanner:
    """List one extraction per archive and sequence, in installation order.

    Archives are prepared in the order their mods are installed, so that a mod
    sharing files with an earlier one (override folder) overwrites them as its
    installation would. A provided mod is prepared by extracting its provider's
    archive, even when the provider itself is not selected in the sequence.
    """

    def __init__(
        self,
        catalogue: ModLookup,
        custom_archive: Callable[[str], Path | None],
        download_dir: Path,
        platform: str,
    ) -> None:
        """
        Args:
            catalogue: Mods of the catalogue
            custom_archive: Archive chosen by the user for a mod, if any
            download_dir: Folder of the downloaded archives
            platform: Platform whose archive is extracted
        """
        self._catalogue = catalogue
        self._custom_archive = custom_archive
        self._download_dir = download_dir
        self._platform = platform

    def plan(
        self,
        game: GameDefinition,
        game_dirs: dict[int, Path],
        install_order: dict[int, list[str]],
    ) -> dict[str, ExtractionInfo]:
        """Extractions of every sequence having a game folder, by extraction identifier.

        Args:
            game: Definition of the selected game
            game_dirs: Game folder of each sequence
            install_order: Ordered references of each sequence
        """
        extractions: dict[str, ExtractionInfo] = {}
        for seq_idx in sorted(install_order):
            if seq_idx not in game_dirs:
                logger.warning(f"No game folder for sequence {seq_idx}")
                continue

            references = [f"{WEIDU_MOD_ID}:0", *install_order[seq_idx]]
            self._plan_sequence(game, seq_idx, game_dirs[seq_idx], references, extractions)

        logger.info(f"Extractions planned: {len(extractions)}")
        return extractions

    def archive_path(self, mod: Mod) -> Path | None:
        """Archive of a mod: the one chosen by the user, else its downloaded file."""
        custom_path = self._custom_archive(mod.id)
        if custom_path:
            return custom_path

        mod_file = mod.get_file_for_platform(self._platform) if mod.has_file() else None
        return self._download_dir / mod_file.filename if mod_file else None

    def _plan_sequence(
        self,
        game: GameDefinition,
        seq_idx: int,
        game_dir: Path,
        references: list[str],
        extractions: dict[str, ExtractionInfo],
    ) -> None:
        sequence = game.sequences[seq_idx]
        planned = self._planned_components(references)
        mod_ids = dict.fromkeys(
            reference.split(":")[0] for reference in references if reference
        )

        for mod_id in mod_ids:
            mod = self._catalogue.get_mod_by_id(mod_id)
            if not mod:
                logger.warning(f"Mod not found: {mod_id}")
                continue
            if not sequence.is_mod_allowed(mod_id):
                logger.debug(f"Mod {mod_id} not allowed in sequence {seq_idx}")
                continue

            owner = mod.archive_owner(self._catalogue)
            if owner is None:
                continue

            extraction_id = f"{owner.id}_seq{seq_idx}"
            extraction = extractions.get(extraction_id)
            if extraction is None:
                name = self._display_name(owner, game, sequence, seq_idx)
                extraction = self._create_extraction(owner, extraction_id, name, game_dir)
                if extraction is None:
                    continue
                extractions[extraction_id] = extraction

            if mod.tp2 and planned.get(mod_id):
                extraction.planned_components.setdefault(mod.tp2, set()).update(planned[mod_id])

    def _create_extraction(
        self, mod: Mod, extraction_id: str, display_name: str, game_dir: Path
    ) -> ExtractionInfo | None:
        """Extraction of a mod archive into a game folder; None without any archive."""
        archive_path = self.archive_path(mod)
        if archive_path is None:
            return None

        # A mod without TP2 is not installed by WeiDU: it keeps a folder of its own
        destination_path = game_dir if mod.tp2 else game_dir / EXTRACT_DIR / mod.id

        return ExtractionInfo(
            extraction_id=extraction_id,
            mod_id=mod.id,
            mod_name=display_name,
            tp2_name=mod.tp2,
            archive_path=archive_path,
            destination_path=destination_path,
            mod=mod,
            manifest_path=ExtractionManifest.path_for(game_dir, mod.id),
        )

    @staticmethod
    def _display_name(
        mod: Mod, game: GameDefinition, sequence: GameSequence, seq_idx: int
    ) -> str:
        if not game.has_multiple_sequences:
            return mod.local_name
        return f"{mod.local_name} ({sequence.game or f'Sequence {seq_idx + 1}'})"

    @staticmethod
    def _planned_components(references: list[str]) -> dict[str, set[str]]:
        """Group the planned WeiDU component numbers by mod."""
        planned: dict[str, set[str]] = {}
        for reference in references:
            mod_id, _, component = reference.partition(":")
            number = component.split(".", 1)[0]
            if number.isdigit():
                planned.setdefault(mod_id, set()).add(number)
        return planned
