"""Parser of WeiDU TP2 files: version, languages, components and their translations."""

from __future__ import annotations

from dataclasses import replace
import logging
from pathlib import Path
import re

from core.ComponentRequirement import (
    ComponentRequirement,
    ComponentTarget,
    RequirementKind,
    normalize_tp2_name,
)
from core.File import TEXT_ENCODINGS, safe_read
from core.tp2.ComponentParser import ComponentParser
from core.tp2.IncludeReader import IncludeReader
from core.tp2.LanguageParser import LanguageParser
from core.tp2.Tokenizer import Tp2Text, strip_comments
from core.tp2.Tp2Models import Component, MucComponent, Tp2ParseError, WeiDUTp2

logger = logging.getLogger(__name__)

RE_VERSION_KEYWORD = re.compile(r"\bVERSION\b")
RE_VERSION = re.compile(r'VERSION\s+[~"]?v?([0-9][0-9A-Za-z.\-_]*)[~"]?')
RE_TRA_TRANSLATION = re.compile(
    r"""
    @\s*(?P<id>-?\d+)
    \s*=\s*
    (?:
        ~~~~~(?P<text_tilde5>.*?)~~~~~
      |
        ~(?P<text_tilde>.*?)~
      |
        "(?P<text_quote>.*?)"
    )
    """,
    re.DOTALL | re.VERBOSE,
)

# Legacy Chinese TRA files are in GBK or Big5, which cp1252 and latin-1 would
# turn into mojibake without error: these codecs are tried before latin-1.
# gb18030 is a superset of GBK.
LANGUAGE_TEXT_ENCODINGS: dict[str, tuple[str, ...]] = {
    "zh_CN": ("utf-8-sig", "gb18030", "latin-1"),
    "zh_TW": ("utf-8-sig", "big5", "latin-1"),
}


class WeiDUTp2Parser:
    """Parses WeiDU TP2 files, from disk or from a string."""

    def __init__(self, base_dir: Path) -> None:
        """Initialize parser with base directory.

        Args:
            base_dir: Directory relative paths of TP2 files are given from,
                and TRA files are looked for in when not found in the game folder
        """
        self.base_dir = Path(base_dir).resolve()
        if not self.base_dir.is_dir():
            raise ValueError(f"Base directory does not exist: {self.base_dir}")

        logger.info(f"Initialized TP2 parser with base_dir: {self.base_dir}")

    def parse_file(self, path: str | Path, supported_games: set[str] | None = None) -> WeiDUTp2:
        """Parse a TP2 file from disk.

        Args:
            path: Path to TP2 file (absolute or relative to base_dir)
            supported_games: Games of the mod, every Enhanced Edition when None

        Returns:
            Parsed WeiDUTp2 object

        Raises:
            Tp2ParseError: If the file does not exist, cannot be read or parsed
        """
        file_path = Path(path)
        if not file_path.is_absolute():
            file_path = self.base_dir / file_path

        file_path = file_path.resolve()

        if not file_path.exists():
            raise Tp2ParseError(f"TP2 file not found: {file_path}")

        logger.info(f"Parsing TP2 file: {file_path}")

        try:
            content = safe_read(file_path)
        except OSError as e:
            logger.error(f"Failed to read TP2 file: {file_path}", exc_info=True)
            raise Tp2ParseError(f"Error reading {file_path}: {e}") from e

        return self.parse_string(content, file_path.stem, supported_games, file_path.parent)

    def parse_string(
        self,
        tp2_content: str,
        tp2_name: str,
        supported_games: set[str] | None = None,
        parent: str | Path | None = None,
    ) -> WeiDUTp2:
        """Parse TP2 content from a string.

        Args:
            tp2_content: Raw TP2 file content
            tp2_name: Name of the mod
            supported_games: Games of the mod, every Enhanced Edition when None
            parent: Folder of the TP2, from which included and TRA files are
                found; None when the TP2 was not read from disk

        Returns:
            Parsed WeiDUTp2 object

        Raises:
            Tp2ParseError: If parsing fails
        """
        try:
            tp2_text = Tp2Text.from_content(tp2_content)
            include_reader = IncludeReader(Path(parent) if parent else None, tp2_name)

            tp2 = WeiDUTp2()
            tp2.name = tp2_name

            self._extract_version(tp2_text, tp2)
            self._extract_languages(tp2_text, tp2, include_reader)
            self._parse_components(tp2_text, tp2, supported_games, include_reader)
            self._resolve_own_labels(tp2)
            self._build_translations(tp2, include_reader)

            logger.info(
                f"Successfully parsed TP2: version={tp2.version}, "
                f"languages={len(tp2.languages)}, components={len(tp2.components)}"
            )

            return tp2

        except Exception as e:
            logger.error(f"Failed to parse TP2 {tp2_name}", exc_info=True)
            raise Tp2ParseError(f"Error parsing {tp2_name}: {e}") from e

    @staticmethod
    def _extract_version(tp2_text: Tp2Text, tp2: WeiDUTp2) -> None:
        """Extract the first VERSION declaration of the TP2 code."""
        for keyword in RE_VERSION_KEYWORD.finditer(tp2_text.code):
            match = RE_VERSION.match(tp2_text.text, keyword.start())
            if match:
                tp2.version = match.group(1)
                return

        logger.warning("No VERSION declaration found in TP2")

    @staticmethod
    def _extract_languages(
        tp2_text: Tp2Text, tp2: WeiDUTp2, include_reader: IncludeReader
    ) -> None:
        """Extract LANGUAGE declarations from TP2 content."""
        parser = LanguageParser()
        tp2.languages = parser.extract_languages(tp2_text, include_reader.variables)

        if not tp2.languages:
            logger.warning("No LANGUAGE declarations found in TP2")

    @staticmethod
    def _parse_components(
        tp2_text: Tp2Text,
        tp2: WeiDUTp2,
        supported_games: set[str] | None,
        include_reader: IncludeReader,
    ) -> None:
        """Read the component blocks of the TP2, grouping the choices of each MUC."""
        parser = ComponentParser(supported_games, include_reader)
        prelude, blocks = parser.split_components(tp2_text)
        context = parser.read_prelude(prelude, include_reader.variables)

        logger.info(f"Extracted {len(blocks)} component blocks")

        deprecated_count = 0
        prev_designated = "-1"
        muc_groups: dict[str, MucComponent] = {}

        for block in blocks:
            try:
                parsed_block = parser.parse_block(block, context)

                if parsed_block is None:
                    logger.warning("Failed to parse component block")
                    continue

                header = parsed_block.header

                if header.designated is not None:
                    designated = header.designated
                else:
                    designated = str(int(prev_designated) + 1)

                prev_designated = designated

                if header.deprecated:
                    deprecated_count += 1
                    logger.debug("Skipping deprecated component block")
                    continue

                for reason in parsed_block.skipped_requirements:
                    logger.warning("%s:%s: Skipping %s", tp2.name, designated, reason)

                component = Component(
                    designated=str(designated),
                    text_ref=header.text_ref,
                    text=header.text,
                    label=header.label,
                    games=header.games,
                    requirements=parsed_block.requirements,
                    orders=header.orders,
                    no_log_record=header.no_log_record,
                )

                if header.subcomponent_ref or header.subcomponent_text:
                    subcomponent_key = (
                        f"ref_{header.subcomponent_ref}"
                        if header.subcomponent_ref
                        else f"text_{header.subcomponent_text}"
                    )

                    if subcomponent_key not in muc_groups:
                        muc = MucComponent(
                            designated=f"choice_{len(muc_groups)}",
                            text_ref=header.subcomponent_ref,
                            text=header.subcomponent_text,
                            games=header.games,
                        )
                        tp2.components.append(muc)
                        muc_groups[subcomponent_key] = muc

                    # The first choice restricts the whole group; the others may add their games
                    muc = muc_groups[subcomponent_key]
                    if muc.games is not None and component.games:
                        muc.games = parser.game_parser.component_games(
                            frozenset(muc.games).union(component.games)
                        )

                    if component not in muc.components:
                        muc.components.append(component)
                else:
                    tp2.components.append(component)

            except Exception as e:
                logger.error("Error parsing component: %s", e, exc_info=True)
                continue

        logger.info(f"Parsed {len(tp2.components)} top-level components")
        if deprecated_count > 0:
            logger.info(f"Skipped {deprecated_count} deprecated component(s)")

    @classmethod
    def _resolve_own_labels(cls, tp2: WeiDUTp2) -> None:
        """Name by their number the targets that a label of the mod itself designates.

        A requirement whose label no component declares is skipped. A target
        of another mod keeps its label, for the catalogue to resolve.
        """
        own_tp2 = normalize_tp2_name(tp2.name or "")
        components = tp2.installable_components()
        numbers: dict[str, str] = {}
        for component in components:
            if component.label is not None:
                numbers.setdefault(component.label, component.designated)

        for component in components:
            requirements = []
            for requirement in component.requirements:
                alternatives = cls._resolve_alternatives(requirement, own_tp2, numbers)
                if alternatives is None:
                    labels = [
                        target.label for target in requirement.alternatives if target.label
                    ]
                    logger.warning(
                        "%s:%s: Skipping %s requirement on a label no component declares: %s",
                        tp2.name,
                        component.designated,
                        requirement.kind.name.lower(),
                        ", ".join(labels),
                    )
                    continue
                requirements.append(replace(requirement, alternatives=alternatives))
            component.requirements = cls._without_repeated_optional(requirements)

    @staticmethod
    def _resolve_alternatives(
        requirement: ComponentRequirement, own_tp2: str, numbers: dict[str, str]
    ) -> tuple[ComponentTarget, ...] | None:
        """Return the alternatives of a requirement, those of the mod named by their number.

        Returns:
            The alternatives, or None if one names a label no component declares
        """
        alternatives = []
        for target in requirement.alternatives:
            if target.label is None or target.tp2 != own_tp2:
                alternatives.append(target)
            elif target.label in numbers:
                alternatives.append(target.with_component(numbers[target.label]))
            else:
                return None
        return tuple(alternatives)

    @staticmethod
    def _without_repeated_optional(
        requirements: list[ComponentRequirement],
    ) -> list[ComponentRequirement]:
        """Drop the optional requirements a label made identical to another requirement.

        A target named by its label in one place and by its number in another
        is only known to be the same once the labels are resolved.
        """
        named_targets = {
            target
            for requirement in requirements
            if requirement.kind != RequirementKind.OPTIONAL
            for target in requirement.alternatives
        }
        kept: list[ComponentRequirement] = []
        for requirement in requirements:
            if requirement.kind == RequirementKind.OPTIONAL and (
                requirement.alternatives[0] in named_targets or requirement in kept
            ):
                continue
            kept.append(requirement)
        return kept

    def _extract_tra_translations(
        self, tra_files: list[str], language_code: str, include_reader: IncludeReader
    ) -> dict[str, str]:
        """Extract translations from TRA files.

        Args:
            tra_files: TRA file paths, relative to the game folder
            language_code: Language of the files, which selects their encodings
            include_reader: Finds the files in the game folder

        Returns:
            Dictionary mapping reference ID to translated text
        """
        translations: dict[str, str] = {}
        encodings = LANGUAGE_TEXT_ENCODINGS.get(language_code, TEXT_ENCODINGS)

        for tra_file in tra_files:
            tra_path = include_reader.find(tra_file) or (self.base_dir / tra_file).resolve()

            try:
                content = strip_comments(safe_read(tra_path, encodings))
                for match in RE_TRA_TRANSLATION.finditer(content):
                    text = next(
                        match.group(group)
                        for group in ("text_tilde5", "text_tilde", "text_quote")
                        if match.group(group) is not None
                    )
                    translations[match.group("id")] = text.strip()

            except Exception as e:
                logger.error("Error reading TRA file %s: %s", tra_path, e, exc_info=True)

        return translations

    def _build_translations(self, tp2: WeiDUTp2, include_reader: IncludeReader) -> None:
        """Build translation dictionary for all languages."""
        languages = tp2.preferred_languages()
        translations: dict[str, dict[str, str]] = {
            lang.language_code: self._extract_tra_translations(
                lang.tra_files, lang.language_code, include_reader
            )
            for lang in languages
        }

        fallback_langs = [code for code in ["en_US", "fr_FR", "de_DE"] if code in translations]

        for lang in languages:
            lang_code = lang.language_code
            lang_codes = [lang_code] + fallback_langs
            components: dict[str, str] = {}

            for component in tp2.components:
                self._process_component(component, components, lang_codes, translations)

            if components:
                tp2.component_translations[lang_code] = components

        # Without LANGUAGE, WeiDU shows the literal labels as they are
        if not tp2.languages:
            for component in tp2.components:
                self._process_component(component, tp2.untranslated_component_labels, [], {})

        self._translate_requirements(tp2, fallback_langs, translations)

        tp2.translations = translations

    def _translate_requirements(
        self,
        tp2: WeiDUTp2,
        fallback_langs: list[str],
        translations: dict[str, dict[str, str]],
    ) -> None:
        """Give each requirement its message in every language of the mod.

        A message is looked up like a component label: in the language, then
        in the fallback languages, then the literal text. A message found in
        no language is logged, its rule gets the generic description.
        """
        language_codes = [lang.language_code for lang in tp2.preferred_languages()]

        for component in tp2.installable_components():
            requirements = []
            for requirement in component.requirements:
                messages = tuple(
                    (code, text)
                    for code in language_codes
                    if (
                        text := self._resolve_text(
                            requirement.text_ref,
                            requirement.text,
                            [code] + fallback_langs,
                            translations,
                        )
                    )
                )
                if requirement.text_ref is not None and not messages:
                    logger.warning(
                        "%s:%s: No translation of the message @%s of a %s requirement",
                        tp2.name,
                        component.designated,
                        requirement.text_ref,
                        requirement.kind.name.lower(),
                    )
                requirements.append(replace(requirement, messages=messages))
            component.requirements = requirements

    def _process_component(
        self,
        comp: Component,
        components: dict[str, str],
        lang_codes: list[str],
        translations: dict[str, dict[str, str]],
    ) -> None:
        """Add the labels of comp and of its choices to components, see _resolve_text."""
        text = self._resolve_text(comp.text_ref, comp.text, lang_codes, translations)
        if text is not None:
            components[comp.designated] = text

        if isinstance(comp, MucComponent):
            for sub_comp in comp.components:
                self._process_component(sub_comp, components, lang_codes, translations)

    @staticmethod
    def _resolve_text(
        text_ref: str | None,
        text: str | None,
        lang_codes: list[str],
        translations: dict[str, dict[str, str]],
    ) -> str | None:
        """Return the translation of text_ref in the first language that has it, else text.

        Args:
            text_ref: Reference to the translation string ID
            text: Literal text, used when no language translates text_ref
            lang_codes: Ordered list of language codes for fallback
            translations: Dictionary of all translations
        """
        if text_ref is not None:
            for code in lang_codes:
                value = translations.get(code, {}).get(text_ref)
                if value:
                    return value

        return text
