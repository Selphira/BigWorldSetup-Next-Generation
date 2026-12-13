"""Tokenizer of WeiDU code, and the text helpers the TP2 parsers share."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
import logging
import re

logger = logging.getLogger(__name__)


class TokenType(Enum):
    """Types of tokens in TP2 component declarations."""

    ACTION_IF = auto()
    AND = auto()
    BEGIN = auto()
    COPY_EXISTING = auto()
    DEPRECATED = auto()
    NO_LOG_RECORD = auto()
    DESIGNATED = auto()
    FORBID_COMPONENT = auto()
    FORBID_FILE = auto()
    FORCED_SUBCOMPONENT = auto()
    GAME_INCLUDES = auto()
    GAME_IS = auto()
    GROUP = auto()
    IDENTIFIER = auto()
    INCLUDE = auto()
    INSTALL_BY_DEFAULT = auto()
    LABEL = auto()
    LPAREN = auto()
    METADATA = auto()
    MOD_IS_INSTALLED = auto()
    NOT = auto()
    NUMBER = auto()
    OR = auto()
    PATCH_IF = auto()
    PATCH_INCLUDE = auto()
    PRINT = auto()
    REQUIRE_COMPONENT = auto()
    REQUIRE_FILE = auto()
    REQUIRE_PREDICATE = auto()
    RPAREN = auto()
    SPRINT = auto()  # OUTER_SPRINT, OUTER_TEXT_SPRINT, SPRINT, TEXT_SPRINT
    STRING_LITERAL = auto()  # ~text~ or "text"
    STRING_REF = auto()  # @123
    SUBCOMPONENT = auto()
    THEN = auto()
    EOF = auto()


@dataclass(slots=True)
class Token:
    """Represents a parsed token from TP2 content."""

    type: TokenType
    value: str
    line: int
    column: int
    delimiter: str = ""  # Delimiter of a string literal: ~, ", % or ~~~~~

    def __repr__(self) -> str:
        return f"Token({self.type.name}, {self.value!r}, L{self.line}:C{self.column})"

    def source_text(self) -> str:
        """Return the token as written in the TP2, delimiters included."""
        if self.type == TokenType.STRING_REF:
            return f"@{self.value}"
        return f"{self.delimiter}{self.value}{self.delimiter}"


class Tokenizer:
    """Tokenizes TP2 component blocks into a stream of tokens.

    Symbols the parsers do not use ("=", "<", "+", ...) are skipped, as is
    an unclosed string delimiter.
    """

    KEYWORDS = {
        "ACTION_IF": TokenType.ACTION_IF,
        "AND": TokenType.AND,
        "BEGIN": TokenType.BEGIN,
        "COPY_EXISTING": TokenType.COPY_EXISTING,
        "DEPRECATED": TokenType.DEPRECATED,
        "NO_LOG_RECORD": TokenType.NO_LOG_RECORD,
        "DESIGNATED": TokenType.DESIGNATED,
        "FORBID_COMPONENT": TokenType.FORBID_COMPONENT,
        "FORBID_FILE": TokenType.FORBID_FILE,
        "FORCED_SUBCOMPONENT": TokenType.FORCED_SUBCOMPONENT,
        "GAME_INCLUDES": TokenType.GAME_INCLUDES,
        "GAME_IS": TokenType.GAME_IS,
        "GROUP": TokenType.GROUP,
        "INCLUDE": TokenType.INCLUDE,
        "INSTALL_BY_DEFAULT": TokenType.INSTALL_BY_DEFAULT,
        "LABEL": TokenType.LABEL,
        "METADATA": TokenType.METADATA,
        "MOD_IS_INSTALLED": TokenType.MOD_IS_INSTALLED,
        "NOT": TokenType.NOT,
        "OR": TokenType.OR,
        "OUTER_SPRINT": TokenType.SPRINT,
        "OUTER_TEXT_SPRINT": TokenType.SPRINT,
        "PATCH_IF": TokenType.PATCH_IF,
        "PATCH_INCLUDE": TokenType.PATCH_INCLUDE,
        "PRINT": TokenType.PRINT,
        "REQUIRE_COMPONENT": TokenType.REQUIRE_COMPONENT,
        "REQUIRE_FILE": TokenType.REQUIRE_FILE,
        "REQUIRE_PREDICATE": TokenType.REQUIRE_PREDICATE,
        "SPRINT": TokenType.SPRINT,
        "SUBCOMPONENT": TokenType.SUBCOMPONENT,
        "TEXT_SPRINT": TokenType.SPRINT,
        "THEN": TokenType.THEN,
    }

    # A bare word may hold "#", "." and "-" (c#label, setup-mod.tp2); one
    # starting with digits is a word as soon as it holds a letter, "_" or "#"
    # (1pp.tp2), a number of its leading digits otherwise.
    TOKEN_PATTERN = re.compile(
        r"""
        ~~~~~(?P<long>.*?)~~~~~
      | ~(?P<tilde>[^~]*)~
      | "(?P<quote>[^"]*)"
      | %(?P<percent>[^%]*)%
      | @\s*(?P<reference>-?\d+)
      | (?P<or>\|\|?)
      | (?P<and>&&?)
      | (?P<digit_word>\d[\d.\-]*(?:[^\W\d]|\#)[\w.\-\#]*)
      | (?P<number>\d+)
      | (?P<word>[^\W\d][\w.\-\#]*)
      | (?P<lparen>\()
      | (?P<rparen>\))
      | (?P<not>!)
        """,
        re.DOTALL | re.VERBOSE,
    )
    STRING_DELIMITERS = {"long": "~~~~~", "tilde": "~", "quote": '"', "percent": "%"}
    SYMBOL_TYPES = {
        "or": TokenType.OR,
        "and": TokenType.AND,
        "digit_word": TokenType.IDENTIFIER,
        "number": TokenType.NUMBER,
        "lparen": TokenType.LPAREN,
        "rparen": TokenType.RPAREN,
        "not": TokenType.NOT,
    }

    def tokenize(self, text: str) -> list[Token]:
        """Tokenize TP2 text into a list of tokens, ended by an EOF token."""
        tokens: list[Token] = []
        line, line_start, scanned = 1, 0, 0

        for match in self.TOKEN_PATTERN.finditer(text):
            start = match.start()
            line, line_start = self._advance_lines(text, scanned, start, line, line_start)
            tokens.append(self._token(match, line, start - line_start))
            scanned = start

        line, line_start = self._advance_lines(text, scanned, len(text), line, line_start)
        tokens.append(Token(TokenType.EOF, "", line, len(text) - line_start))
        return tokens

    def _token(self, match: re.Match[str], line: int, column: int) -> Token:
        """Build the token of a match of TOKEN_PATTERN."""
        group = match.lastgroup
        if group in self.STRING_DELIMITERS:
            delimiter = self.STRING_DELIMITERS[group]
            return Token(TokenType.STRING_LITERAL, match[group], line, column, delimiter)
        if group == "reference":
            return Token(TokenType.STRING_REF, match[group], line, column)
        if group == "word":
            value = match[group]
            return Token(self.KEYWORDS.get(value, TokenType.IDENTIFIER), value, line, column)
        return Token(self.SYMBOL_TYPES[group], match[group], line, column)

    @staticmethod
    def _advance_lines(
        text: str, start: int, end: int, line: int, line_start: int
    ) -> tuple[int, int]:
        """Return the line and line start position after the newlines of text[start:end]."""
        newlines = text.count("\n", start, end)
        if newlines:
            line += newlines
            line_start = text.rfind("\n", start, end) + 1
        return line, line_start


# Strings first, with the delimiters of WeiDU, so that a comment marker
# inside one is kept; an unclosed string is code, an unclosed comment or
# inline file runs to the end.
RE_COMMENT_OR_STRING = re.compile(
    r"""
    ~~~~~.*?~~~~~ | ~[^~]*~ | "[^"]*" | %[^%]*%
  | (?P<comment>
        //[^\n]*
      | /\*.*?(?:\*/|\Z)
      | <<<<<<<<.*?(?:>>>>>>>>|\Z)
    )
    """,
    re.DOTALL | re.VERBOSE,
)
_BLOCK_COMMENT_CLOSED_LENGTH = len("/**/")
_INLINE_FILE_CLOSED_LENGTH = len("<<<<<<<<>>>>>>>>")


def strip_comments(text: str) -> str:
    """Remove C-style and C++-style comments, and inline files, from TP2 code."""
    pieces = []
    code_start = 0
    for match in RE_COMMENT_OR_STRING.finditer(text):
        comment = match.group("comment")
        if comment is None:
            continue
        _warn_unclosed(comment)
        pieces.append(text[code_start : match.start()])
        code_start = match.end()

    pieces.append(text[code_start:])
    return "".join(pieces)


def _warn_unclosed(comment: str) -> None:
    """Warn about a block comment or an inline file running to the end of the TP2."""
    if comment.startswith("/*") and not (
        len(comment) >= _BLOCK_COMMENT_CLOSED_LENGTH and comment.endswith("*/")
    ):
        logger.warning("Unclosed block comment in WeiDU file")
    elif comment.startswith("<<<<<<<<") and not (
        len(comment) >= _INLINE_FILE_CLOSED_LENGTH and comment.endswith(">>>>>>>>")
    ):
        logger.warning("Unclosed inline file block in WeiDU file")


RE_STRING_LITERAL = re.compile(r'~~~~~.*?~~~~~|~[^~]*~|"[^"]*"|%[^%]*%', re.DOTALL)
RE_NOT_NEWLINE = re.compile(r"[^\n]")


@dataclass(frozen=True, slots=True)
class Tp2Text:
    """TP2 content without its comments, and the same code to search keywords in.

    In code, the contents of strings are blanked, their delimiters and
    newlines kept: a keyword found there is not inside a string (a PRINT
    message, a patched text), and its position is the same in text.

    Attributes:
        text: Content without comments
        code: Text with blanked string contents
    """

    text: str
    code: str

    @classmethod
    def from_content(cls, content: str) -> Tp2Text:
        """Remove the comments of content and blank its strings."""
        text = strip_comments(content)
        return cls(text, RE_STRING_LITERAL.sub(_blank_string, text))


def _blank_string(match: re.Match[str]) -> str:
    """Blank the contents of a string literal, keeping its delimiters and newlines."""
    literal = match.group()
    delimiter_length = len("~~~~~") if literal.startswith("~~~~~") else 1
    contents = RE_NOT_NEWLINE.sub(" ", literal[delimiter_length:-delimiter_length])
    return f"{literal[:delimiter_length]}{contents}{literal[-delimiter_length:]}"


RE_VARIABLE_REFERENCE = re.compile(r'%([^%\s~"]+)%')


def expand_variables(text: str, variables: dict[str, str]) -> str | None:
    """Replace the %name% references of text by the values of the variables.

    Returns:
        The expanded text, or None if it references an unknown variable
    """
    if any(name not in variables for name in RE_VARIABLE_REFERENCE.findall(text)):
        return None
    return RE_VARIABLE_REFERENCE.sub(lambda match: variables[match.group(1)], text)


def expand_known_variables(text: str, variables: dict[str, str]) -> str:
    """Replace the %name% references of text to known variables, keeping the others."""
    return RE_VARIABLE_REFERENCE.sub(
        lambda match: variables.get(match.group(1), match.group(0)), text
    )


def argument_text(token: Token) -> str:
    """Return the text of a String argument, keeping a %variable% reference whole."""
    if token.delimiter == "%":
        return f"%{token.value}%"
    return token.value
