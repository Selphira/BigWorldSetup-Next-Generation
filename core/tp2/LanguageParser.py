"""LANGUAGE declarations of a TP2."""

from __future__ import annotations

import logging
import re

from core.tp2.Tokenizer import Tokenizer, TokenType, Tp2Text, expand_known_variables
from core.tp2.Tp2Models import LanguageDeclaration

logger = logging.getLogger(__name__)


class LanguageParser:
    """Extracts and parses LANGUAGE declarations from TP2 content."""

    LANGUAGE_START = re.compile(r"^\s*LANGUAGE\b", re.MULTILINE)
    BEGIN_START = re.compile(r"^\s*BEGIN\b", re.MULTILINE)

    def __init__(self):
        self.tokenizer = Tokenizer()

    def extract_languages(
        self, tp2_text: Tp2Text, variables: dict[str, str]
    ) -> list[LanguageDeclaration]:
        """Extract all LANGUAGE declarations from TP2 content.

        Args:
            tp2_text: TP2 content, whose code is searched for LANGUAGE
            variables: Variables WeiDU defines for every TP2, which the TRA
                paths may reference (%MOD_FOLDER%, %WEIDU_OS%)

        Returns:
            List of LanguageDeclaration objects
        """
        text, code = tp2_text.text, tp2_text.code
        language_positions = [match.start() for match in self.LANGUAGE_START.finditer(code)]

        if not language_positions:
            return []

        languages = []

        for i, lang_start in enumerate(language_positions):
            # Determine end position (next LANGUAGE or BEGIN, or EOF)
            if i + 1 < len(language_positions):
                lang_end = language_positions[i + 1]
            else:
                begin_match = self.BEGIN_START.search(code, lang_start)
                lang_end = begin_match.start() if begin_match else len(text)

            # Extract block content (skip "LANGUAGE" keyword itself)
            block_text = text[lang_start:lang_end]
            block_content = re.sub(r"^\s*LANGUAGE\s*", "", block_text)

            lang_decl = self._parse_block(block_content, variables, len(languages))
            if lang_decl:
                languages.append(lang_decl)

        return languages

    def _parse_block(
        self, block_content: str, variables: dict[str, str], index: int
    ) -> LanguageDeclaration | None:
        """Parse a single LANGUAGE block.

        Args:
            block_content: Content after LANGUAGE keyword
            variables: Variables the TRA paths may reference
            index: Position in language declaration order

        Returns:
            LanguageDeclaration or None if invalid
        """
        tokens = self.tokenizer.tokenize(block_content)

        values = []
        for token in tokens:
            if token.type in [TokenType.STRING_LITERAL, TokenType.IDENTIFIER]:
                values.append(token.value)
            else:
                break

        # Need at least display_name and language_code
        if len(values) < 2:
            logger.warning("Invalid LANGUAGE block (need ≥2 values): %s...", block_content[:50])
            return None

        return LanguageDeclaration(
            display_name=values[0],
            language_code=values[1],
            tra_files=[expand_known_variables(tra_file, variables) for tra_file in values[2:]],
            index=index,
        )
