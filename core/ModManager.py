"""
Mod manager reading the catalogue from a localized cache.

The cache holds one JSON file per supported language, built in a background
thread from the mod definitions. It is fresh when its fingerprint, the SHA-256
of the cache format and of the paths and contents of the definitions, matches
the current ones: an added, removed or replaced file is detected whatever its
modification date. The fingerprint is computed once per preparation and handed
to the build.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from functools import partial
import hashlib
import json
import logging
from pathlib import Path
from typing import Any, cast

from PySide6.QtCore import QObject, QThread, Signal

from constants import CACHE_DIR, CUSTOM_MODS_DIR
from core.atomic_io import read_json, read_json_or, write_json_atomic
from core.ComponentReference import ComponentReference, IndexManager, ReferenceIndexes
from core.Mod import Mod, MucComponent, SubComponent
from core.ProgressEmitter import ProgressEmitter
from core.TranslationManager import SUPPORTED_LANGUAGES, get_translator, tr

# Caches are written "<prefix>_<language>.json" in CACHE_DIR, then the fingerprint
# of their sources once every language is written. Raise the format version when
# the content of a cache changes.
MOD_CACHE_PREFIX = "mods"
MOD_CACHE_FINGERPRINT_FILE = f"{MOD_CACHE_PREFIX}.fingerprint.json"
MOD_CACHE_FORMAT_VERSION = 2

# Build progress (%) reached once sources are loaded, before localization
MOD_CACHE_LOCALIZATION_PROGRESS = 20


logger = logging.getLogger(__name__)


def list_json_files(directory: Path) -> list[Path]:
    """Return the JSON files of a directory, or nothing if it does not exist."""
    return list(directory.glob("*.json")) if directory.exists() else []


def select_mod_files(mods_dir: Path, custom_mods_dir: Path) -> list[tuple[Path, bool]]:
    """Return the file of each mod and whether it is custom.

    A mod defined in both directories is read from its most recently modified file.
    """
    official_files = {path.stem: path for path in list_json_files(mods_dir)}
    custom_files = {path.stem: path for path in list_json_files(custom_mods_dir)}
    conflicting_ids = official_files.keys() & custom_files.keys()

    if conflicting_ids:
        logger.info(
            f"Found {len(conflicting_ids)} mod conflicts, resolving by modification time"
        )

    result = []
    for mod_id, custom_path in custom_files.items():
        if mod_id in conflicting_ids:
            official_path = official_files[mod_id]
            if custom_path.stat().st_mtime >= official_path.stat().st_mtime:
                result.append((custom_path, True))
                logger.info(f"Conflict resolved: using custom version of '{mod_id}' (newer)")
            else:
                result.append((official_path, False))
                logger.info(f"Conflict resolved: using official version of '{mod_id}' (newer)")
        else:
            result.append((custom_path, True))

    for mod_id, official_path in official_files.items():
        if mod_id not in conflicting_ids:
            result.append((official_path, False))

    logger.info(
        f"Merged {len(result)} mods ({len(custom_files)} custom, {len(official_files)} official, "
        f"{len(conflicting_ids)} conflicts)"
    )

    return result


def mod_cache_path(cache_dir: Path, language: str) -> Path:
    """Return the cache file of a language."""
    return cache_dir / f"{MOD_CACHE_PREFIX}_{language}.json"


def source_fingerprint(source_files: list[Path]) -> str:
    """Return the SHA-256 of the cache format and of the paths and contents of the sources.

    Raises:
        OSError: If a source file cannot be read
    """
    digest = hashlib.sha256(f"format:{MOD_CACHE_FORMAT_VERSION}\0".encode())
    for source_file in sorted(source_files):
        digest.update(source_file.as_posix().encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(source_file.read_bytes()).digest())

    return digest.hexdigest()


def fallback_translations(translations: dict[str, Any], language: str) -> list[Any]:
    """
    Return the translations in fallback order: target language first, then the others.

    Args:
        translations: Translations indexed by language code
        language: Target language code

    Returns:
        Translations of the languages present, in the order they are tried
    """
    ordered = [translations[language]] if language in translations else []
    ordered.extend(text for code, text in translations.items() if code != language)
    return ordered


def first_text(texts_by_priority: Iterable[str]) -> str:
    """Return the first non-empty text, or an empty string when none provides it."""
    return next((text for text in texts_by_priority if text), "")


class CacheBuildError(Exception):
    """Expected end of a cache build without a usable cache: no valid source, or stopped."""


@dataclass(frozen=True)
class CacheBuildResult:
    """Outcome of a successful cache build.

    Attributes:
        diagnostics: Sources skipped because they could not be read, one message each
    """

    diagnostics: tuple[str, ...] = ()


class CacheBuilderThread(QThread):
    """
    Thread writing the mod cache of each language, then the sources fingerprint.

    A build ends with exactly one of `build_succeeded` and `build_failed`, sent
    as the last action of the thread.
    """

    progress = Signal(int)  # Progress 0-100
    status_changed = Signal(str)  # Status message
    build_succeeded = Signal(object)  # CacheBuildResult
    build_failed = Signal(str)  # Error message

    def __init__(
        self, mods_dir: Path, custom_mods_dir: Path, cache_dir: Path, languages: list[str]
    ) -> None:
        """
        Initialize cache builder thread.

        Args:
            mods_dir: Directory containing mod JSON files
            custom_mods_dir: Directory containing custom mod JSON files
            cache_dir: Directory for cache output
            languages: Languages to build cache for
        """
        super().__init__()
        self.mods_dir = mods_dir
        self.custom_mods_dir = custom_mods_dir
        self.cache_dir = cache_dir
        self.languages = languages
        # Written once every language cache is; None leaves the caches stale
        self.sources_fingerprint: str | None = None
        self._diagnostics: list[str] = []
        self._should_stop = False
        self._progress = ProgressEmitter(self.progress.emit)
        self._total_steps = 1
        self._current_step = 0

    def run(self) -> None:
        """Build cache for all languages and publish the single outcome of the build."""
        try:
            result = self._build()
        except CacheBuildError as e:
            logger.error(f"Mod cache not generated: {e}")
            self.build_failed.emit(str(e))
            return
        except Exception as e:
            logger.exception(f"Error during mod cache generation: {e}")
            self.build_failed.emit(f"Error during mod cache generation: {e}")
            return

        self.build_succeeded.emit(result)

    def stop(self) -> None:
        """Request thread to stop gracefully."""
        self._should_stop = True

    def _build(self) -> CacheBuildResult:
        """Write every language cache, then the fingerprint that makes them fresh."""
        self._diagnostics = []
        self._progress.restart()
        mods = self._load_mods()
        self._raise_if_stopped()

        self._progress.force(MOD_CACHE_LOCALIZATION_PROGRESS)
        self._total_steps = max(len(self.languages) * len(mods), 1)
        self._current_step = 0

        for language in self.languages:
            self._write_language_cache(mods, language)

        self._write_fingerprint()

        self.status_changed.emit(tr("app.cache_generated_successfully"))
        self._progress.force(100)
        return CacheBuildResult(tuple(self._diagnostics))

    def _load_mods(self) -> list[dict[str, Any]]:
        """
        Load official and custom mods, reporting loading progress.

        Raises:
            CacheBuildError: If no mod file is found or none is valid
        """
        self.status_changed.emit(tr("app.searching_mod_files"))

        source_files = select_mod_files(self.mods_dir, self.custom_mods_dir)

        if not source_files:
            raise CacheBuildError(
                f"No JSON files found in {self.mods_dir} or {self.custom_mods_dir}"
            )

        self.status_changed.emit(tr("app.loading_count_mods", count=len(source_files)))

        mods_data = []
        for i, (file_path, is_custom) in enumerate(source_files):
            self._raise_if_stopped()

            try:
                mods_data.append(
                    {"id": file_path.stem, "custom": is_custom, **read_json(file_path)}
                )
            except Exception as e:
                # The build goes on without the unreadable source
                self._diagnostics.append(f"Error loading {file_path.name}: {e}")
                continue

            self._progress.report(
                int((i + 1) / len(source_files) * MOD_CACHE_LOCALIZATION_PROGRESS)
            )

        if not mods_data:
            raise CacheBuildError("No valid mods found")

        return mods_data

    def _raise_if_stopped(self) -> None:
        if self._should_stop:
            raise CacheBuildError("Mod cache build stopped")

    # ========================================
    # LOCALIZATION
    # ========================================

    def _write_language_cache(self, mods: list[dict[str, Any]], language: str) -> None:
        """Localize all mods for a language and write its cache."""
        self._raise_if_stopped()
        self.status_changed.emit(tr("app.generating_cache_for_lang", lang=language))

        localized_mods = []
        for mod in mods:
            self._raise_if_stopped()
            localized_mods.append(self._localize_mod(mod, language))
            self._advance_progress()

        cache_path = mod_cache_path(self.cache_dir, language)
        write_json_atomic(cache_path, localized_mods)
        logger.info(f"Mod cache generated for {language}: {cache_path}")

    def _write_fingerprint(self) -> None:
        """Mark the written caches as built from the fingerprinted sources."""
        if self.sources_fingerprint is None:
            return

        fingerprint_path = self.cache_dir / MOD_CACHE_FINGERPRINT_FILE
        write_json_atomic(fingerprint_path, {"sources": self.sources_fingerprint})

    def _advance_progress(self) -> None:
        """Report progress after one localized mod."""
        self._current_step += 1
        start = MOD_CACHE_LOCALIZATION_PROGRESS
        self._progress.report(
            start + int(self._current_step / self._total_steps * (100 - start))
        )

    @staticmethod
    def _localize_mod(mod: dict[str, Any], target_lang: str) -> dict[str, Any]:
        """
        Create localized version of mod for target language.

        Applies fallback system:
        target_language → other languages → empty key, except for the local
        name, which is only taken from the target language

        Args:
            mod: Mod data dictionary
            target_lang: Target language code

        Returns:
            Localized mod dictionary
        """
        result = mod.copy()
        result.pop("translations", None)

        # A local name has no fallback to other languages: Mod falls back on the mod name
        target_texts = mod.get("translations", {}).get(target_lang)
        if isinstance(target_texts, dict) and target_texts.get("name"):
            result["local_name"] = target_texts["name"]

        # Fallback order is computed once per mod and language, then shared by every key
        translations = fallback_translations(mod.get("translations", {}), target_lang)
        description = first_text(texts.get("description", "") for texts in translations)
        component_texts = [texts.get("components", {}) for texts in translations]

        def resolve_component_text(key: str) -> str:
            """Find best translation for a component key."""
            return first_text(texts.get(key, "") for texts in component_texts)

        localized_components = {}

        for comp_key, comp_data in mod.get("components", {}).items():
            comp_type = comp_data.get("type", "std")

            # Main component text
            localized_components[comp_key] = resolve_component_text(comp_key)

            # MUC components (mutually exclusive choices)
            if comp_type == "muc":
                for sub_key in comp_data.get("components", []):
                    localized_components[sub_key] = resolve_component_text(sub_key)

            # SUB components (with prompts)
            elif comp_type == "sub":
                for prompt_key, prompt_data in comp_data.get("prompts", {}).items():
                    # Prompt text
                    full_key = f"{comp_key}.{prompt_key}"
                    localized_components[full_key] = resolve_component_text(full_key)

                    # Option texts
                    for option in prompt_data.get("options", []):
                        full_key = f"{comp_key}.{prompt_key}.{option}"
                        localized_components[full_key] = resolve_component_text(full_key)

        result["translations"] = {
            "description": description,
            "components": localized_components,
        }

        return result


class ModManager(QObject):
    """
    Centralized mod manager.

    Responsibilities:
    - Loading mods from cache
    - Managing multilingual cache
    - Providing access to localized data
    - Filtering and searching mods

    Signals:
        cache_ready: The cache is loaded
        cache_building: A cache build starts
        cache_error: Error message; the cache could not be built or loaded
        build_progress: Progress 0-100 of the running build
        build_status: Status message of the running build
    """

    cache_ready = Signal(bool)
    cache_building = Signal()
    cache_error = Signal(str)
    build_progress = Signal(int)
    build_status = Signal(str)

    def __init__(
        self,
        mods_dir: Path,
        custom_mods_dir: Path = CUSTOM_MODS_DIR,
        cache_dir: Path = CACHE_DIR,
    ) -> None:
        """
        Initialize mod manager.

        Args:
            mods_dir: Directory containing mod source files
            custom_mods_dir: Directory containing custom mods
            cache_dir: Directory for cache storage
        """
        super().__init__()
        self.mods_dir = mods_dir
        self.custom_mods_dir = custom_mods_dir
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.current_language = get_translator().current_language

        # Kept until the thread has ended, so that it is never destroyed while running
        self.builder_thread: CacheBuilderThread | None = None

        self.mods_data: dict[str, Mod] = {}
        self.revision: int = 0

        self.custom_mods_dir.mkdir(parents=True, exist_ok=True)

    # ========================================
    # CACHE MANAGEMENT
    # ========================================

    def prepare_cache(self) -> None:
        """
        Load the cache, building it first when stale or unreadable.

        Always ends with `cache_ready` or `cache_error`, possibly before returning.
        """
        fingerprint = self._current_fingerprint()

        if not self._needs_rebuild(fingerprint):
            if self.load_cache():
                logger.info("Mod cache loaded from existing cache")
                self.cache_ready.emit(True)
                return

            logger.warning("Mod cache unreadable, rebuilding it")

        try:
            started = self._start_build(fingerprint)
        except Exception as e:
            logger.exception("Unable to start mod cache build")
            self.cache_error.emit(str(e))
            return

        if not started:
            self.cache_error.emit("Mod cache build not started")

    def needs_cache_rebuild(self) -> bool:
        """Check if cache needs to be rebuilt."""
        return self._needs_rebuild(self._current_fingerprint())

    def load_cache(self) -> bool:
        """Load cache for current language."""
        return self._load_language(self.current_language)

    def reload_for_language(self, language: str) -> bool:
        """Reload cache for a new language, which becomes current only once loaded."""
        if not any(code == language for code, _ in SUPPORTED_LANGUAGES):
            logger.warning(f"Unsupported language: {language}")
            return False

        if self.current_language == language:
            return True

        if not self._load_language(language):
            return False

        self.current_language = language
        return True

    def _start_build(self, fingerprint: str | None) -> bool:
        """Start a build whose caches become fresh for the given sources fingerprint."""
        if self.builder_thread is not None and self.builder_thread.isRunning():
            logger.warning("Mod cache build already in progress")
            return False

        # Caches being rewritten match no sources until the build completes
        self._fingerprint_file().unlink(missing_ok=True)
        self.cache_building.emit()

        builder = CacheBuilderThread(
            self.mods_dir,
            self.custom_mods_dir,
            self.cache_dir,
            [code for code, _ in SUPPORTED_LANGUAGES],
        )
        builder.sources_fingerprint = fingerprint
        builder.build_succeeded.connect(self._on_cache_build_succeeded)
        builder.build_failed.connect(self._on_cache_build_failed)
        builder.progress.connect(self.build_progress)
        builder.status_changed.connect(self.build_status)
        builder.finished.connect(partial(self._on_builder_thread_finished, builder))

        self.builder_thread = builder
        builder.start()

        logger.info("Mod cache build thread started")
        return True

    # ========================================
    # FRESHNESS
    # ========================================

    def _needs_rebuild(self, fingerprint: str | None) -> bool:
        """Tell whether the cache must be rebuilt; no mod source at all always requires it."""
        if not self._source_files():
            logger.warning("No source files found")
            return True

        return self._is_cache_stale(fingerprint)

    def _source_files(self) -> list[Path]:
        return [path for path, _ in select_mod_files(self.mods_dir, self.custom_mods_dir)]

    def _source_fingerprint(self) -> str:
        """
        Return the fingerprint of the mod definitions.

        Raises:
            OSError: If a source file cannot be read
        """
        return source_fingerprint(self._source_files())

    def _current_fingerprint(self) -> str | None:
        """Return the fingerprint of the current sources, None if unreadable.

        Taken before a build reads the sources: a source changed during the
        build makes the cache stale afterwards.
        """
        try:
            return self._source_fingerprint()
        except OSError as e:
            logger.error(f"Error reading mod cache sources: {e}")
            return None

    def _stored_fingerprint(self) -> str | None:
        """Return the fingerprint of the sources of the last complete build, None if unknown."""
        stored = read_json_or(self._fingerprint_file(), None, "cache fingerprint")
        fingerprint = stored.get("sources") if isinstance(stored, dict) else None
        return fingerprint if isinstance(fingerprint, str) else None

    def _is_cache_stale(self, current_fingerprint: str | None) -> bool:
        """Tell whether a language cache is missing or was built from other sources."""
        for cache_file in self._cache_files():
            if not cache_file.exists():
                logger.info(f"Cache missing: {cache_file}")
                return True

        stored_fingerprint = self._stored_fingerprint()
        if stored_fingerprint is None:
            logger.info("Mod cache has no source fingerprint")
            return True

        if current_fingerprint != stored_fingerprint:
            logger.info("Mod cache sources changed")
            return True

        return False

    def _fingerprint_file(self) -> Path:
        return self.cache_dir / MOD_CACHE_FINGERPRINT_FILE

    def _cache_file(self, language: str) -> Path:
        """Return the cache file of a language."""
        return mod_cache_path(self.cache_dir, language)

    def _cache_files(self) -> list[Path]:
        """Return the cache files of all supported languages."""
        return [self._cache_file(code) for code, _ in SUPPORTED_LANGUAGES]

    # ========================================
    # BUILD OUTCOME
    # ========================================

    def _on_cache_build_succeeded(self, result: CacheBuildResult) -> None:
        """Load the built cache; the build may have skipped unreadable sources."""
        self._end_build_run()

        for diagnostic in result.diagnostics:
            logger.warning(f"Mod cache source skipped: {diagnostic}")

        if self.load_cache():
            logger.info("Mod cache loaded successfully after build")
            self.cache_ready.emit(True)
            return

        error_msg = "Error loading mod cache after build"
        logger.error(error_msg)
        self.cache_error.emit(error_msg)

    def _on_cache_build_failed(self, error_message: str) -> None:
        self._end_build_run()

        logger.error(f"Mod cache build error: {error_message}")
        self.cache_error.emit(error_message)

    def _end_build_run(self) -> None:
        """Wait for the builder to return from `run()`, which ends right after its outcome.

        A slot of `cache_ready` or `cache_error` may then start the next build at once.
        """
        if self.builder_thread is not None:
            self.builder_thread.wait()

    def _on_builder_thread_finished(self, builder: CacheBuilderThread) -> None:
        """Release an ended builder, unless a newer build already replaced it."""
        # The connection holds the builder: dropping it lets the builder be freed
        builder.finished.disconnect()
        if self.builder_thread is builder:
            self.builder_thread = None

    # ========================================
    # CATALOGUE LOADING
    # ========================================

    @staticmethod
    def _register_components(
        mod_data: dict[str, Any], mods: dict[str, Mod], indexes: ReferenceIndexes
    ) -> None:
        """Register a mod, its components and their parent-child links."""
        mod = Mod(mod_data)
        mods[mod.id.lower()] = mod

        mod_ref = indexes.register_mod(mod)

        comp_refs = []
        for component in mod.get_components():
            comp_ref = indexes.register_component(component)
            comp_refs.append(comp_ref)

            if component.is_muc():
                component = cast(MucComponent, component)
                children_refs = []
                for muc_component in component.components.values():
                    muc_comp_ref = indexes.register_component(muc_component)
                    children_refs.append(muc_comp_ref)
                indexes.register_parent_child(comp_ref, children_refs)
            elif component.is_sub():
                component = cast(SubComponent, component)
                prompt_children_refs = []
                for prompt_key, prompt in component.prompts.items():
                    option_children_refs = []
                    prompt_ref = ComponentReference.for_component(
                        mod.id, f"{component.key}.{prompt_key}"
                    )
                    prompt_children_refs.append(prompt_ref)

                    for option in prompt.options:
                        option_children_refs.append(
                            ComponentReference.for_component(
                                mod.id, f"{component.key}.{prompt_key}.{option}"
                            )
                        )
                    indexes.register_parent_child(prompt_ref, option_children_refs)

                comp_ref = indexes.register_component(component)
                indexes.register_parent_child(comp_ref, prompt_children_refs)

        indexes.register_parent_child(mod_ref, comp_refs)

    def _load_language(self, language: str) -> bool:
        """Load and publish the catalogue of a language; a failure keeps the loaded one."""
        cache_file = self._cache_file(language)

        try:
            mods_json = read_json(cache_file)

            # The catalogue is rebuilt aside and substituted once complete: a
            # failed load keeps the previous one, a removed mod leaves no reference
            mods: dict[str, Mod] = {}
            catalogue_indexes = ReferenceIndexes()
            for data in mods_json:
                self._register_components(data, mods, catalogue_indexes)

        except FileNotFoundError:
            logger.error(f"Cache file not found: {cache_file}")
            return False
        except json.JSONDecodeError as e:
            logger.error(f"Invalid JSON in cache: {e}")
            return False
        except Exception as e:
            logger.exception(f"Error loading cache: {e}")
            return False

        indexes = IndexManager.get_indexes()
        indexes.replace_catalogue(catalogue_indexes)
        self.mods_data.clear()
        self.mods_data.update(mods)
        self.revision += 1

        logger.info(f"Loaded {len(self.mods_data)} mods for {language}")
        logger.info(f"Mod/Component index populated: {len(indexes.mod_component_index)}")
        logger.info(f"Children index populated: {len(indexes.children_index)} ")
        logger.info(f"Parent index populated: {len(indexes.parent_index)} ")
        return True

    # ========================================
    # MOD ACCESS
    # ========================================

    def get_all_mods(self) -> dict[str, Mod]:
        """Return all mods (returns reference, do not modify)."""
        return self.mods_data

    def get_mod_by_id(self, mod_id: str) -> Mod | None:
        """
        Find mod by ID.

        Args:
            mod_id: Mod identifier

        Returns:
            Mod instance or None
        """
        return self.mods_data.get(mod_id.lower())

    def get_authors(self, game: str) -> list[str]:
        """Authors of the mods supporting a game, sorted regardless of case."""
        authors = {
            author
            for mod in self.mods_data.values()
            if mod.supports_game(game)
            for author in mod.authors
        }
        return sorted(authors, key=lambda author: (author.casefold(), author))

    # ========================================
    # ADD CUSTOM MOD
    # ========================================

    def add_mod(self, mod_id: str) -> bool:
        """Add or replace a single mod without full cache rebuild.

        A replaced mod is removed whole first: none of its former components
        or links survives. A failure keeps the catalogue unchanged.
        """
        mod_file = self.custom_mods_dir / f"{mod_id}.json"

        try:
            mod_data = read_json(mod_file)
            mod_data["id"] = mod_id

            localized_mod_data = CacheBuilderThread._localize_mod(
                mod_data, self.current_language
            )

            added_mods: dict[str, Mod] = {}
            mod_indexes = ReferenceIndexes()
            self._register_components(localized_mod_data, added_mods, mod_indexes)

        except FileNotFoundError:
            logger.error(f"Mod file not found: {mod_file}")
            return False
        except Exception as e:
            logger.error(f"Error adding mod {mod_id}: {e}", exc_info=True)
            return False

        indexes = IndexManager.get_indexes()
        indexes.remove_mod(mod_id)
        indexes.add_catalogue(mod_indexes)
        self.mods_data.update(added_mods)
        self.revision += 1

        logger.info(f"Successfully added mod: {mod_id}")
        return True
