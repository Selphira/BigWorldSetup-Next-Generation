"""
WeiDU Log Parser - Parse and extract information from WeiDU.log files.

This module provides utilities to read and interpret WeiDU.log files,
which contain the installation history of Infinity Engine mods.
WeiDU.log format follows a specific structure that this parser handles.
"""

from dataclasses import dataclass
import logging
from pathlib import Path
import re
from typing import Generator

from constants import TP2_EXTENSION, WEIDU_LOG_NAME, WEIDU_SETUP_PREFIX
from core.ComponentRequirement import normalize_tp2_name
from core.File import safe_read
from core.PathCase import resolve_case_or_keep

logger = logging.getLogger(__name__)

# WeiDU ends the description of an entry with ": <version>" when the mod declares one
VERSION_SEPARATOR = ": "


def weidu_log_path(game_dir: Path) -> Path:
    """WeiDU.log of a game folder, with the case WeiDU gave it, or its usual name when absent."""
    return resolve_case_or_keep(game_dir, WEIDU_LOG_NAME)


# ============================================================================
# Data Models
# ============================================================================


@dataclass(frozen=True, slots=True)
class WeiDULogEntry:
    """Single entry from a WeiDU.log file.

    Represents one installed mod component with all its metadata.

    Attributes:
        mod_name: Mod identifier (lowercase, extracted from the TP2 folder)
        tp2_stem: TP2 file name without extension nor setup prefix
        tp2_path: TP2 path as written in WeiDU.log, relative to the game folder
        component_number: Component number as string
        language: Language code for the installation
        full_line: Original line from WeiDU.log (for debugging)
        line_number: Line number in the file (1-based)
        description: Comment WeiDU wrote after the entry, empty when absent
    """

    mod_name: str
    tp2_stem: str
    tp2_path: str
    component_number: str
    language: str
    full_line: str
    line_number: int
    description: str = ""

    @property
    def version(self) -> str:
        """Mod version written at the end of the description, empty when none is recorded.

        A component name may itself contain the separator: only a suffix holding a
        digit is taken for a version.
        """
        _, separator, version = self.description.rpartition(VERSION_SEPARATOR)
        version = version.strip()
        if not separator or not any(character.isdigit() for character in version):
            return ""
        return version

    @property
    def component_name(self) -> str:
        """Component name written in the description, without the mod version."""
        if not self.version:
            return self.description.strip()
        return self.description.rpartition(VERSION_SEPARATOR)[0].strip()

    @property
    def component_id(self) -> str:
        """Get component ID in format 'mod:component'.

        Returns:
            Component identifier string
        """
        return f"{self.mod_name}:{self.component_number}"

    @property
    def weidu_identity(self) -> tuple[str, str, str]:
        """Get the (TP2, component, language) triple WeiDU uses for this entry."""
        return self.tp2_stem, self.component_number, self.language

    def __str__(self) -> str:
        """String representation for logging."""
        return f"[{self.line_number}] {self.component_id} (lang:{self.language})"


@dataclass
class WeiDULogResult:
    """Result of parsing a WeiDU.log file.

    Contains all successfully parsed entries and any errors encountered.

    Attributes:
        entries: List of successfully parsed log entries in order
        file_path: Path to the parsed file
    """

    entries: list[WeiDULogEntry]
    file_path: Path

    def get_component_ids(self) -> list[str]:
        """Get list of component IDs in installation order.

        Returns:
            List of component IDs in format 'mod:component'
        """
        return [entry.component_id.removeprefix(WEIDU_SETUP_PREFIX) for entry in self.entries]


# ============================================================================
# WeiDU Log Parser
# ============================================================================


class WeiDULogParser:
    """Parser for WeiDU.log files.

    WeiDU.log format:
    - Comment lines start with '//'
    - Installation entries: ~MOD/FILE.TP2~ #language #component // Description
    - Entries are in chronological installation order

    Example log entry:
        ~ASCENSION/ASCENSION.TP2~ #0 #0 // Ascension v1.41 (Gebhardt Barthel)
    """

    # Regex pattern to match WeiDU.log entries
    # Format: ~MOD/FILE.TP2~ #lang #comp // Description
    ENTRY_PATTERN = re.compile(
        r"~(?P<tp2_path>[^~]+(?i:\.tp2))~\s+"  # TP2 path between tildes
        r"#(?P<language>\d+)\s+"  # Language number
        r"#(?P<component>\d+)"  # Component number
        r"(?:\s+//\s*(?P<description>.*))?$"  # Optional description
    )

    def parse_file(self, file_path: str | Path, strict: bool = False) -> WeiDULogResult:
        """Parse a WeiDU.log file.

        Lines that are not WeiDU entries are skipped in both modes.

        Args:
            file_path: Path to WeiDU.log file
            strict: Propagate the error when the log cannot be read, instead of
                logging it and returning an empty result

        Returns:
            Parse result with entries in installation order

        Raises:
            FileNotFoundError: In strict mode, if the file doesn't exist
            ValueError: In strict mode, if the path is not a file
            OSError: In strict mode, if the file can't be read
        """
        path = Path(file_path)
        entries = []

        logger.info(f"Parsing WeiDU.log: {path}")

        try:
            for entry in self.iter_entries(path):
                entries.append(entry)
        except Exception as e:
            if strict:
                raise
            logger.error(f"Error during parsing: {e}")

        result = WeiDULogResult(entries, path)

        logger.info("Parsed %d entries", len(entries))

        return result

    def _parse_line(self, line: str, line_num: int) -> WeiDULogEntry | None:
        """Parse a single line from WeiDU.log.

        Args:
            line: Line content
            line_num: Line number (1-based)

        Returns:
            Parsed entry or None if line doesn't match pattern
        """
        match = self.ENTRY_PATTERN.match(line)
        if not match:
            return None

        # Extract TP2 path and get mod name
        tp2_path = match.group("tp2_path")
        mod_name = self._extract_mod_name(tp2_path)

        if not mod_name:
            logger.debug(f"Could not extract mod name from: {tp2_path}")
            return None

        return WeiDULogEntry(
            mod_name=mod_name,
            tp2_stem=self._extract_tp2_stem(tp2_path),
            tp2_path=tp2_path.strip(),
            component_number=match.group("component"),
            language=match.group("language"),
            full_line=line,
            line_number=line_num,
            description=(match.group("description") or "").strip(),
        )

    @staticmethod
    def _extract_mod_name(tp2_path: str) -> str:
        """Extract mod name from TP2 path.

        Args:
            tp2_path: Path from WeiDU.log (e.g., "ASCENSION/ASCENSION.TP2")

        Returns:
            Mod name in lowercase or empty string if invalid
        """
        # Remove any leading/trailing whitespace
        tp2_path = tp2_path.strip()

        # Split by forward or backward slash
        parts = re.split(r"[/\\]", tp2_path)

        if len(parts) < 2:
            # Invalid format, try to extract filename
            if parts:
                filename = parts[0]
                return filename.lower().removesuffix(TP2_EXTENSION)
            return ""

        # First part is typically the mod folder
        mod_folder = parts[0]

        # Normalize to lowercase
        return mod_folder.lower()

    @staticmethod
    def _extract_tp2_stem(tp2_path: str) -> str:
        """Extract the TP2 file name used by WeiDU to identify a component.

        Args:
            tp2_path: Path from WeiDU.log (e.g., "STRATAGEMS/SETUP-STRATAGEMS.TP2")

        Returns:
            Lowercase file name without extension nor setup prefix
        """
        return normalize_tp2_name(tp2_path)

    def installed_identities(self, file_path: str | Path) -> list[tuple[str, str, str]]:
        """List the (TP2, component, language) triples recorded in WeiDU.log.

        Args:
            file_path: Path to WeiDU.log file

        Returns:
            Identities in installation order, empty when the log does not exist
        """
        path = Path(file_path)
        if not path.is_file():
            return []
        return [entry.weidu_identity for entry in self._parse_content(safe_read(path))]

    def logged_identities(self, folder: Path) -> set[tuple[str, str, str]]:
        """(TP2, component, language) triples recorded in the WeiDU.log of a game folder."""
        return set(self.installed_identities(weidu_log_path(folder)))

    def iter_entries(self, file_path: str | Path) -> Generator[WeiDULogEntry, None, None]:
        """Iterate over entries in WeiDU.log.

        The whole file is read and decoded before the first entry is yielded;
        only the parsed entries are produced lazily.

        Args:
            file_path: Path to WeiDU.log file

        Yields:
            WeiDULogEntry objects in order

        Raises:
            FileNotFoundError: If file doesn't exist
            ValueError: If the path is not a file
            OSError: If the file can't be read
        """
        path = Path(file_path)
        if not path.is_file():
            if not path.exists():
                raise FileNotFoundError(f"WeiDU.log not found: {path}")
            raise ValueError(f"Path is not a file: {path}")

        yield from self._parse_content(safe_read(path))

    def _parse_content(self, content: str) -> Generator[WeiDULogEntry, None, None]:
        """Entries of a decoded WeiDU.log; lines that are not entries are skipped."""
        for line_num, line in enumerate(content.splitlines(), start=1):
            line = line.strip()

            # Skip empty lines and comments
            if not line or line.startswith("//"):
                continue

            try:
                entry = self._parse_line(line, line_num)
                if entry:
                    yield entry
            except Exception as e:
                logger.debug(f"Skipping line {line_num}: {e}")
                continue
