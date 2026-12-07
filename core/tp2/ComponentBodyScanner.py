"""Optional requirements read from the code of a component and its included files."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
from pathlib import Path

from core.ComponentRequirement import ComponentRequirement, RequirementKind
from core.tp2.IncludeReader import IncludeReader
from core.tp2.RequirementPredicateParser import read_component_target
from core.tp2.Tokenizer import Token, TokenType, argument_text, expand_variables

logger = logging.getLogger(__name__)

# Nested INCLUDE files followed before the deeper ones are skipped
TP2_INCLUDE_MAX_DEPTH = 8


@dataclass
class ComponentBody:
    """Requirements read from the code of a component.

    Attributes:
        requirements: Optional requirements, one per target, in order of appearance
        skipped: Reasons for the conditions and includes left out, each with its source
    """

    requirements: list[ComponentRequirement] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


# An included file, the chain it is reached through and the variables known on
# entering it; scanning it again with the same key gives the same result.
IncludeScanKey = tuple[Path, tuple[Path, ...], frozenset[tuple[str, str]]]


class ComponentBodyScanner:
    """Finds the components the code of a component tests, without parsing it.

    Only the conditions of ACTION_IF and PATCH_IF are read, up to their THEN
    or BEGIN; the rest of the code is skipped. Each MOD_IS_INSTALLED there
    gives an optional requirement whatever its negation or branch: the code
    adapts to the target when it is installed, and does without otherwise.

    The files of INCLUDE and PATCH_INCLUDE are scanned the same way, where
    they are included. Their paths are expanded with the text variables
    defined so far by OUTER_SPRINT and the like; a variable set by other
    means is unknown, and the paths using it are skipped.

    A file included again at the same place with the same variables is not
    scanned twice: some mods include their library at the top of each
    function, which multiplies at each level of inclusion.
    """

    CONDITION_KEYWORDS = frozenset({TokenType.ACTION_IF, TokenType.PATCH_IF})
    CONDITION_ENDS = frozenset({TokenType.THEN, TokenType.BEGIN, TokenType.EOF})
    INCLUDE_KEYWORDS = frozenset({TokenType.INCLUDE, TokenType.PATCH_INCLUDE})
    VARIABLE_ARGUMENT_TYPES = frozenset(
        {TokenType.STRING_LITERAL, TokenType.IDENTIFIER, TokenType.NUMBER}
    )
    # Optional keyword between the name and the value of a SPRINT.
    EVALUATE_KEYWORD = "EVAL"

    def __init__(self, include_reader: IncludeReader | None = None) -> None:
        self.include_reader = include_reader

    def scan(
        self, tokens: list[Token], start: int, variables: dict[str, str] | None = None
    ) -> ComponentBody:
        """Read the optional requirements of the body starting at start.

        Args:
            tokens: Tokens of the component block
            start: Index of the first token of the body
            variables: Text variables known before the body; those the body
                defines are added to a copy
        """
        body = ComponentBody()
        self._scan(tokens, start, dict(variables or {}), (), body, {})
        body.requirements = list(dict.fromkeys(body.requirements))
        return body

    def define_variables(self, tokens: list[Token], variables: dict[str, str]) -> None:
        """Add to variables the text variables the tokens and their included files define.

        The conditions read on the way are left out: they apply to every
        component, not to one.
        """
        ignored = ComponentBody()
        self._scan(tokens, 0, variables, (), ignored, {})
        for reason in ignored.skipped:
            logger.debug("Variables not read from %s", reason)

    def _scan(
        self,
        tokens: list[Token],
        start: int,
        variables: dict[str, str],
        include_chain: tuple[Path, ...],
        body: ComponentBody,
        scanned_includes: dict[IncludeScanKey, dict[str, str]],
    ) -> None:
        """Scan tokens reached through include_chain, defining variables as they come.

        scanned_includes maps each file already scanned to the variables known
        after it.
        """
        pos = start
        while pos < len(tokens):
            token_type = tokens[pos].type
            if token_type in self.CONDITION_KEYWORDS:
                end = self._condition_end(tokens, pos + 1)
                self._read_condition(
                    tokens[pos:end], variables, self._location(include_chain), body
                )
                pos = end
            elif token_type in self.INCLUDE_KEYWORDS:
                pos = self._follow_includes(
                    tokens, pos, variables, include_chain, body, scanned_includes
                )
            elif token_type == TokenType.SPRINT:
                pos = self._define_variable(tokens, pos + 1, variables)
            else:
                pos += 1

    def _condition_end(self, tokens: list[Token], pos: int) -> int:
        while tokens[pos].type not in self.CONDITION_ENDS:
            pos += 1
        return pos

    @staticmethod
    def _read_condition(
        condition: list[Token], variables: dict[str, str], location: str, body: ComponentBody
    ) -> None:
        """Add an optional requirement for each component the condition tests.

        A target tested several times is deduplicated once the body is scanned.
        """
        for pos, token in enumerate(condition):
            if token.type != TokenType.MOD_IS_INSTALLED:
                continue

            target, _ = read_component_target(condition, pos + 1, variables)
            if target is None:
                source = " ".join(item.source_text() for item in condition)
                body.skipped.append(f"unresolved MOD_IS_INSTALLED{location}: {source}")
                continue

            body.requirements.append(
                ComponentRequirement(
                    kind=RequirementKind.OPTIONAL,
                    alternatives=(target,),
                )
            )

    # ------------------------------------------------------------------
    # Included files
    # ------------------------------------------------------------------

    def _follow_includes(
        self,
        tokens: list[Token],
        pos: int,
        variables: dict[str, str],
        include_chain: tuple[Path, ...],
        body: ComponentBody,
        scanned_includes: dict[IncludeScanKey, dict[str, str]],
    ) -> int:
        """Scan in turn each file of the INCLUDE at pos.

        Returns:
            The position after the list of files
        """
        keyword = tokens[pos].value
        location = self._location(include_chain)
        pos += 1

        if tokens[pos].type != TokenType.STRING_LITERAL:
            body.skipped.append(f"unresolved {keyword}{location}: {tokens[pos].source_text()}")
            return pos

        while tokens[pos].type == TokenType.STRING_LITERAL:
            reason = self._follow_include(
                tokens[pos], variables, include_chain, body, scanned_includes
            )
            if reason is not None:
                body.skipped.append(
                    f"{reason} {keyword}{location}: {tokens[pos].source_text()}"
                )
            pos += 1

        return pos

    def _follow_include(
        self,
        path_token: Token,
        variables: dict[str, str],
        include_chain: tuple[Path, ...],
        body: ComponentBody,
        scanned_includes: dict[IncludeScanKey, dict[str, str]],
    ) -> str | None:
        """Scan the file path_token names.

        Returns:
            Why the file was not scanned, or None once it is
        """
        if self.include_reader is None:
            return "unresolved"
        if len(include_chain) >= TP2_INCLUDE_MAX_DEPTH:
            return "too deeply nested"

        path_text = expand_variables(argument_text(path_token), variables)
        path = self.include_reader.find(path_text) if path_text is not None else None
        if path is None:
            return "unresolved"
        if path in include_chain:
            return "cyclic"

        # Its requirements are already in body: only its variables are needed
        scan_key = (path, include_chain, frozenset(variables.items()))
        if scan_key in scanned_includes:
            variables.clear()
            variables.update(scanned_includes[scan_key])
            return None

        try:
            tokens = self.include_reader.read_tokens(path)
        except OSError as error:
            logger.debug("Cannot read included file %s: %s", path, error)
            return "unreadable"

        self._scan(tokens, 0, variables, include_chain + (path,), body, scanned_includes)
        scanned_includes[scan_key] = dict(variables)
        return None

    def _location(self, include_chain: tuple[Path, ...]) -> str:
        """Describe the included file being scanned, empty in the TP2 itself."""
        if not include_chain or self.include_reader is None:
            return ""
        return f" in {self.include_reader.describe(include_chain[-1])}"

    # ------------------------------------------------------------------
    # Variables
    # ------------------------------------------------------------------

    def _define_variable(self, tokens: list[Token], pos: int, variables: dict[str, str]) -> int:
        """Read the name and value of the SPRINT whose arguments start at pos.

        A value referencing an unknown variable makes the variable unknown.

        Returns:
            The position after the arguments read
        """
        name = tokens[pos]
        if name.type not in self.VARIABLE_ARGUMENT_TYPES or name.delimiter == "%":
            return pos
        pos += 1

        if tokens[pos].value.upper() == self.EVALUATE_KEYWORD:
            pos += 1
        value = tokens[pos]
        if value.type not in self.VARIABLE_ARGUMENT_TYPES:
            variables.pop(name.value, None)
            return pos

        expanded = expand_variables(argument_text(value), variables)
        if expanded is None:
            variables.pop(name.value, None)
        else:
            variables[name.value] = expanded
        return pos + 1
