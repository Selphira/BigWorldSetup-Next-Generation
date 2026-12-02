"""LCC data source - fetch and process data from lcc-docs repository."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import re
from typing import Any
from urllib.error import HTTPError, URLError
import urllib.request

from constants import TP2_EXTENSION
from util.mod_sync.constants import MOD_SYNC_LCC_CACHE_DIR

# Minimal delay between two downloads of the LCC pages
MOD_SYNC_LCC_REFRESH_INTERVAL_HOURS = 24.0

# Identifier of the mods LCC lists without TP2: the folder and generated TP2 bear it
NON_WEIDU_MOD_PREFIX = "bws-nwd-"


logger = logging.getLogger(__name__)


class LCCSource:
    """Fetches and caches data from lcc-docs repository.

    A file is downloaded again once its cache is older than the refresh
    interval; the cache still serves when the download fails.
    """

    BASE_URL = "https://raw.githubusercontent.com/RiwsPy/lcc-docs/main/db/"

    # Statuses of entries no longer describing a mod of their own (lcc-docs README):
    # incompatible with the current games, or absorbed by another mod
    EXCLUDED_STATUSES = frozenset({"obsolete", "unreleased", "embed", "hidden"})
    # An archived mod (no longer maintained) is kept only when it is stable
    ARCHIVED_STATUS = "archived"
    STABLE_STATUS = "stable"

    FILES = {
        "default": "mods.json",
        "fr": "mods_fr.json",
        "en": "mods_en.json",
        "cn": "mods_cn.json",
    }

    LANGUAGE_CODES = {
        "fr": "fr_FR",
        "en": "en_US",
        "cn": "zh_CN",
    }

    # Language of the texts of the default file, which its own file does not repeat
    DEFAULT_FILE_LANGUAGE = "fr"

    CATEGORY_MAP = {
        "Patch non officiel": "patch",
        "Utilitaire": "util",
        "Conversion": "conv",
        "Interface": "ui",
        "Cosmétique": "cosm",
        "Portrait et son": "portrait",
        "Quête": "quest",
        "PNJ recrutable": "npc",
        "PNJ One Day": "npc1d",
        "PNJ (autre)": "npcx",
        "Forgeron et marchand": "smith",
        "Sort et objet": "spell",
        "Kit": "kit",
        "Gameplay": "gameplay",
        "Script et tactique": "tactic",
        "Personnalisation du groupe": "party",
    }

    def __init__(
        self,
        cache_dir: Path = MOD_SYNC_LCC_CACHE_DIR,
        refresh_interval: timedelta = timedelta(hours=MOD_SYNC_LCC_REFRESH_INTERVAL_HOURS),
    ):
        """Initialize LCC source.

        Args:
            cache_dir: Directory for caching downloaded data
            refresh_interval: Age from which a cached file is downloaded again
        """
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(exist_ok=True, parents=True)
        self.refresh_interval = refresh_interval
        self.data: dict[str, list[dict]] = {}
        self.tp2_index: dict[str, dict] = {}
        # Entries of each language file, indexed by their LCC id
        self.id_indexes: dict[str, dict[str, dict]] = {}

    def fetch_all(self, on_file: Callable[[bool, int, int], None] | None = None) -> bool:
        """Fetch all LCC data from all language files.

        Args:
            on_file: Told before each file whether it is downloaded rather than
                read from the cache, with the count of files read and the total

        Returns:
            True if successful, False otherwise
        """
        logger.info("Fetching LCC data...")
        success = True

        for index, (lang, filename) in enumerate(self.FILES.items()):
            if on_file is not None:
                downloaded = not self._is_fresh(self.cache_dir / filename)
                on_file(downloaded, index, len(self.FILES))
            data = self._load_file(filename)
            if data is None:
                logger.error(f"No LCC data for {lang}")
                success = False
            else:
                self.data[lang] = data
                logger.debug(f"Loaded {len(data)} mods for {lang}")

        self._build_id_indexes()

        # Build indexes from default language
        if "default" in self.data:
            self._build_tp2_index()
            logger.info(f"Built indexes: {len(self.tp2_index)} tp2 entries")

        return success

    def _load_file(self, filename: str) -> list[dict] | None:
        """Entries of an LCC file: downloaded once its cache is stale, cached otherwise."""
        cache_file = self.cache_dir / filename
        if self._is_fresh(cache_file):
            logger.debug(f"Loading {filename} from cache: {cache_file}")
            return self._read_cache(cache_file)

        data = self._download_json(self.BASE_URL + filename)
        if data is None:
            # A stale cache is better than no data at all
            logger.warning(f"Download of {filename} failed: the cache is used if any")
            return self._read_cache(cache_file)

        self._write_cache(cache_file, data)
        return data

    def _is_fresh(self, cache_file: Path) -> bool:
        """Whether the cached file was written within the refresh interval."""
        if not cache_file.is_file():
            return False
        written_at = datetime.fromtimestamp(cache_file.stat().st_mtime)
        return datetime.now() - written_at < self.refresh_interval

    @staticmethod
    def _read_cache(cache_file: Path) -> list[dict] | None:
        if not cache_file.is_file():
            return None
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"Error reading cache {cache_file}: {e}")
            return None

    @staticmethod
    def _write_cache(cache_file: Path, data: list[dict]) -> None:
        try:
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            logger.debug(f"Saved cache: {cache_file}")
        except Exception as e:
            logger.warning(f"Could not save cache {cache_file}: {e}")

    def _download_json(self, url: str) -> list[dict] | None:
        """Download JSON file from URL.

        Args:
            url: URL to download from

        Returns:
            Parsed JSON data or None if error
        """
        try:
            with urllib.request.urlopen(url, timeout=10) as response:
                data = response.read()
                return json.loads(data.decode("utf-8"))
        except (URLError, HTTPError) as e:
            logger.error(f"Network error downloading {url}: {e}")
            return None
        except json.JSONDecodeError as e:
            logger.error(f"Invalid JSON from {url}: {e}")
            return None
        except Exception as e:
            logger.error(f"Error downloading {url}: {e}")
            return None

    def _build_tp2_index(self) -> None:
        """Build tp2 -> mod_data index for fast lookup.

        Entries without a usable mod of their own are left out: they would
        otherwise replace the maintained entry sharing their tp2.
        """
        for mod_data in self.data["default"]:
            if reason := self._exclusion_reason(mod_data.get("status") or []):
                logger.debug(f"LCC entry {mod_data.get('id')} skipped: {reason}")
                continue

            tp2 = mod_data.get("tp2", "").lower()
            if tp2 and tp2 not in ("", "n/a", "non-weidu"):
                # Handle multiple tp2 names separated by semicolon
                for part in tp2.split(";"):
                    part = part.strip()
                    if part:
                        self.tp2_index[part] = mod_data
            else:
                mod_id = mod_data.get("id")
                self.tp2_index[f"{NON_WEIDU_MOD_PREFIX}{mod_id}"] = mod_data

    @classmethod
    def _exclusion_reason(cls, statuses: list[str]) -> str | None:
        """Return why an entry with these statuses is left out, or None to keep it."""
        if excluded := cls.EXCLUDED_STATUSES.intersection(statuses):
            return ", ".join(sorted(excluded))
        if cls.ARCHIVED_STATUS in statuses and cls.STABLE_STATUS not in statuses:
            return f"{cls.ARCHIVED_STATUS} without {cls.STABLE_STATUS}"
        return None

    def _build_id_indexes(self) -> None:
        """Index the entries of every language file by id, for translations and [[id]] references."""
        self.id_indexes = {
            lang: {
                str(mod_data["id"]): mod_data
                for mod_data in entries
                if mod_data.get("id") is not None
            }
            for lang, entries in self.data.items()
        }

    def get_all_mods(self) -> dict[str, dict]:
        """Get all mods indexed by tp2 name.

        Returns:
            Dictionary mapping tp2_name to compiled mod data
        """
        result = {}
        for tp2_name in self.tp2_index:
            mod_data = self.find_by_tp2(tp2_name)
            if mod_data:
                result[tp2_name] = mod_data
        return result

    def find_by_tp2(self, tp2_name: str) -> dict[str, Any] | None:
        """Find mod by tp2 name.

        Args:
            tp2_name: TP2 filename (with or without .tp2 extension)

        Returns:
            Dictionary with compiled mod data or None if not found
        """
        tp2_key = tp2_name.lower().removesuffix(TP2_EXTENSION)

        if tp2_key not in self.tp2_index:
            return None

        mod_data = self.tp2_index[tp2_key]

        if mod_data.get("status") == "hidden":
            return None

        games = self._extract_games(mod_data)

        if not {"bgee", "sod", "bg2ee", "eet", "iwdee", "pstee"} & set(games):
            return None

        # Compile result from mod_data
        is_weidu = not tp2_key.startswith(NON_WEIDU_MOD_PREFIX)
        result = {
            "name": mod_data.get("name", ""),
            "tp2": tp2_key if is_weidu else "",
            "safe": mod_data.get("safe"),
            "games": games,
            "categories": self._extract_categories(mod_data),
            "authors": mod_data.get("authors", []),
            "descriptions": {},
            "local_names": {},
        }
        if not is_weidu:
            result["weidu"] = False

        # Add links if present
        # FIXME: les urls sont dans urls et n'ont pas de catégorisation
        from urllib.parse import urlparse

        links = result.setdefault("links", {})

        urls = mod_data.get("urls", [])

        homepage = None
        forums: list[str] = []

        for url in urls:
            try:
                domain = urlparse(url).netloc.lower()
            except Exception:
                forums.append(url)
                continue

            if homepage is None and "github.com" in domain:
                homepage = url
            else:
                forums.append(url)

        if homepage:
            links["homepage"] = homepage

        links["forums"] = forums

        # Extract descriptions and local names from all languages
        for lang, lang_code in self.LANGUAGE_CODES.items():
            if lang not in self.data:
                continue

            translated_mod = self._find_mod_by_id(mod_data["id"], lang)
            if "description" in translated_mod:
                description = self._resolve_mod_references(translated_mod["description"], lang)
                result["descriptions"][lang_code] = description
            if local_name := translated_mod.get("local_name"):
                result["local_names"][lang_code] = local_name

        return result

    def _extract_games(self, mod_data: dict) -> list[str]:
        """Extract and normalize game list.

        Args:
            mod_data: Mod data from LCC

        Returns:
            List of lowercase game identifiers
        """
        games = mod_data.get("games", [])
        return [game.lower() for game in games if game]

    def _extract_categories(self, mod_data: dict) -> list[str]:
        """Extract and convert categories from French to codes.

        Args:
            mod_data: Mod data from LCC

        Returns:
            List of category codes
        """
        categories = mod_data.get("categories", [])
        return [
            self.CATEGORY_MAP.get(cat, "") for cat in categories if self.CATEGORY_MAP.get(cat)
        ]

    def _resolve_mod_references(self, description: str, lang: str) -> str:
        """Resolve [[id]] references in descriptions.

        Format: [[1234]] -> Mod Name

        Args:
            description: Text with potential [[id]] references
            lang: Language of the description

        Returns:
            Description with references resolved to mod names
        """
        pattern = r"\[\[(\d+)\]\]"
        description = description.replace("|", "\n")

        def replace_reference(match: re.Match) -> str:
            mod_id = match.group(1)

            mod_data = self.id_indexes.get("default", {}).get(mod_id)
            if mod_data is None:
                return f"[[{mod_id}]]"

            local_name = self._find_mod_by_id(mod_id, lang).get("local_name")
            return local_name or mod_data.get("name", f"Mod {mod_id}")

        return re.sub(pattern, replace_reference, description)

    def _find_mod_by_id(self, mod_id: int | str, lang: str) -> dict:
        """Find mod by ID in specific language.

        Args:
            mod_id: Mod identifier
            lang: Language code (fr, en, cn)

        Returns:
            Mod data in specified language, empty when the language file lacks it
        """
        mod_data = self.id_indexes.get(lang, {}).get(str(mod_id), {})
        if lang != self.DEFAULT_FILE_LANGUAGE:
            return mod_data

        # The texts of the default file, such as descriptions, complete its own language file
        return {**self.id_indexes.get("default", {}).get(str(mod_id), {}), **mod_data}
