"""Optional requirements read from the code of a component and its included files."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
from pathlib import Path
import re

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


@dataclass(frozen=True, slots=True)
class Routine:
    """A function or macro the code defines, whose body is read when it is launched.

    Attributes:
        name: Name as defined
        tokens: Tokens of the TP2 or of the included file defining it
        start: Index of the first token of its body
        end: Index of the END closing its body
        include_chain: Included files the definition is reached through
    """

    name: str
    tokens: list[Token] = field(repr=False)
    start: int
    end: int
    include_chain: tuple[Path, ...] = ()

    @property
    def place(self) -> RoutinePlace:
        """Where it is defined, the same however the file is reached."""
        return (self.name, self.include_chain[-1] if self.include_chain else None, self.start)


RoutinePlace = tuple[str, Path | None, int]
VariablesKey = frozenset[tuple[str, str]]

# An included file, the chain it is reached through and the variables known on
# entering it; scanning it again with the same key gives the same result.
IncludeScanKey = tuple[Path, tuple[Path, ...], VariablesKey]


@dataclass(slots=True)
class CodeContext:
    """What the code read so far defines.

    Attributes:
        variables: Values of the text variables
        routines: Functions and macros by upper-case name, the last definition of each
    """

    variables: dict[str, str] = field(default_factory=dict)
    routines: dict[str, Routine] = field(default_factory=dict)

    def copy(self) -> CodeContext:
        """Return a context the code of one component can complete."""
        return CodeContext(dict(self.variables), dict(self.routines))


@dataclass(frozen=True, slots=True)
class _InstalledTest:
    """A component the code tests.

    Attributes:
        requirement: Optional requirement on the component
        variables: Variables the test only sets, None when it does more: the
            code adapts to the component only if it reads one of them
    """

    requirement: ComponentRequirement
    variables: frozenset[str] | None = None


@dataclass(slots=True)
class _BodyScan:
    """Progress of the scan of one body.

    Attributes:
        body: What the scan leaves out so far; its requirements are read from tests at the end
        routines: Functions and macros defined so far, by upper-case name
        tests: Components tested so far
        scanned_includes: Variables known after each file already scanned
        scanned_routines: Variables known after each routine already scanned
        running: Routines being scanned, which a recursive launch does not enter again
    """

    body: ComponentBody
    routines: dict[str, Routine]
    scanned_includes: dict[IncludeScanKey, dict[str, str]] = field(default_factory=dict)
    scanned_routines: dict[tuple[RoutinePlace, VariablesKey], dict[str, str]] = field(
        default_factory=dict
    )
    running: set[RoutinePlace] = field(default_factory=set)
    tests: list[_InstalledTest] = field(default_factory=list)
    # Code read: tokens, start and end of each part, by identity of the tokens and start
    parts: dict[tuple[int, int], tuple[list[Token], int, int]] = field(default_factory=dict)
    # End of each definition in the code read, by identity of the tokens and start
    definition_ends: dict[tuple[int, int], int] = field(default_factory=dict)


class ComponentBodyScanner:
    """Finds the components the code of a component tests, without parsing it.

    Only the conditions of ACTION_IF and PATCH_IF are read, up to their THEN
    or BEGIN; the rest of the code is skipped. Each MOD_IS_INSTALLED there
    gives an optional requirement whatever its negation or branch: the code
    adapts to the target when it is installed, and does without otherwise. A
    condition that only sets variables gives none if nothing reads them: a
    library often detects many mods at once, whatever the component needs.

    The files of INCLUDE and PATCH_INCLUDE are scanned the same way, where
    they are included. Their paths are expanded with the text variables
    defined so far by OUTER_SPRINT and the like; a variable set by other
    means is unknown, and the paths using it are skipped.

    The body of a function or macro is only read where the component launches
    it, directly or through another one: a library brings the conditions of
    the routines used, not of all those it defines. A routine WeiDU provides,
    or defined in a file left out, is unknown and brings none.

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
    ROUTINE_DEFINITIONS = frozenset(
        {
            "DEFINE_ACTION_FUNCTION",
            "DEFINE_ACTION_MACRO",
            "DEFINE_DIMORPHIC_FUNCTION",
            "DEFINE_PATCH_FUNCTION",
            "DEFINE_PATCH_MACRO",
        }
    )
    FUNCTION_LAUNCHES = frozenset(
        {"LAF", "LAUNCH_ACTION_FUNCTION", "LAUNCH_PATCH_FUNCTION", "LPF"}
    )
    MACRO_LAUNCHES = frozenset({"LAM", "LAUNCH_ACTION_MACRO", "LAUNCH_PATCH_MACRO", "LPM"})
    ROUTINE_LAUNCHES = FUNCTION_LAUNCHES | MACRO_LAUNCHES
    # Commands ended by an END of their own, beside those of their BEGIN blocks.
    BLOCK_COMMANDS = FUNCTION_LAUNCHES | {
        "ACTION_MATCH",
        "ACTION_TRY",
        "ON_MISMATCH",
        "PATCH_MATCH",
        "PATCH_TRY",
    }
    BLOCK_END = "END"
    ELSE_KEYWORD = "ELSE"
    # Commands setting a variable, beside those of TokenType.SPRINT.
    SET_COMMANDS = frozenset({"OUTER_SET", "SET"})
    VALUE_TYPES = frozenset(
        {
            TokenType.AND,
            TokenType.IDENTIFIER,
            TokenType.LPAREN,
            TokenType.NOT,
            TokenType.NUMBER,
            TokenType.OR,
            TokenType.RPAREN,
            TokenType.STRING_LITERAL,
            TokenType.STRING_REF,
        }
    )
    # Optional keyword before the value of a SPRINT or the name of a routine.
    EVALUATE_KEYWORD = "EVAL"

    def __init__(self, include_reader: IncludeReader | None = None) -> None:
        self.include_reader = include_reader

    def scan(
        self, tokens: list[Token], start: int, context: CodeContext | None = None
    ) -> ComponentBody:
        """Read the optional requirements of the body starting at start.

        Args:
            tokens: Tokens of the component block
            start: Index of the first token of the body
            context: What is defined before the body; the definitions of the
                body are added to a copy
        """
        body = ComponentBody()
        known = context.copy() if context is not None else CodeContext()
        scan = _BodyScan(body, known.routines)
        self._scan(tokens, start, known.variables, (), scan)

        used_variables = self._used_variables(scan)
        body.requirements = list(
            dict.fromkeys(
                test.requirement
                for test in scan.tests
                if test.variables is None or test.variables & used_variables
            )
        )
        return body

    def read_definitions(self, tokens: list[Token], context: CodeContext) -> None:
        """Add to context what the tokens and their included files define.

        The conditions read on the way are left out: they apply to every
        component, not to one.
        """
        ignored = ComponentBody()
        self._scan(tokens, 0, context.variables, (), _BodyScan(ignored, context.routines))
        for reason in ignored.skipped:
            logger.debug("Definitions not read from %s", reason)

    def _scan(
        self,
        tokens: list[Token],
        start: int,
        variables: dict[str, str],
        include_chain: tuple[Path, ...],
        scan: _BodyScan,
        end: int | None = None,
    ) -> None:
        """Scan tokens reached through include_chain, up to end when they stop before the last.

        Variables and routines are defined as they come.
        """
        pos = start
        stop = len(tokens) if end is None else end
        scan.parts[id(tokens), start] = (tokens, start, stop)
        while pos < stop:
            token_type = tokens[pos].type
            # Most tokens are bare words: they are told apart first
            if token_type == TokenType.IDENTIFIER:
                if tokens[pos].value in self.ROUTINE_DEFINITIONS:
                    pos = self._define_routine(tokens, pos + 1, variables, include_chain, scan)
                elif tokens[pos].value in self.ROUTINE_LAUNCHES:
                    pos = self._launch_routine(tokens, pos, variables, include_chain, scan)
                else:
                    pos += 1
            elif token_type in self.CONDITION_KEYWORDS:
                condition_end = self._condition_end(tokens, pos + 1)
                self._read_condition(tokens, pos, condition_end, variables, include_chain, scan)
                pos = condition_end
            elif token_type in self.INCLUDE_KEYWORDS:
                pos = self._follow_includes(tokens, pos, variables, include_chain, scan)
            elif token_type == TokenType.SPRINT:
                pos = self._define_variable(tokens, pos + 1, variables)
            else:
                pos += 1

    def _condition_end(self, tokens: list[Token], pos: int) -> int:
        while tokens[pos].type not in self.CONDITION_ENDS:
            pos += 1
        return pos

    def _read_condition(
        self,
        tokens: list[Token],
        start: int,
        end: int,
        variables: dict[str, str],
        include_chain: tuple[Path, ...],
        scan: _BodyScan,
    ) -> None:
        """Add a test for each component named by the condition, from start to end.

        A target tested several times is deduplicated once the body is scanned.
        """
        condition = tokens[start:end]
        if not any(token.type == TokenType.MOD_IS_INSTALLED for token in condition):
            return

        set_variables = self._variables_only_set(tokens, end)
        for pos, token in enumerate(condition):
            if token.type != TokenType.MOD_IS_INSTALLED:
                continue

            target, _ = read_component_target(condition, pos + 1, variables)
            if target is None:
                source = " ".join(item.source_text() for item in condition)
                scan.body.skipped.append(
                    f"unresolved MOD_IS_INSTALLED{self._location(include_chain)}: {source}"
                )
                continue

            requirement = ComponentRequirement(
                kind=RequirementKind.OPTIONAL,
                alternatives=(target,),
            )
            scan.tests.append(_InstalledTest(requirement, set_variables))

    # ------------------------------------------------------------------
    # Included files
    # ------------------------------------------------------------------

    def _follow_includes(
        self,
        tokens: list[Token],
        pos: int,
        variables: dict[str, str],
        include_chain: tuple[Path, ...],
        scan: _BodyScan,
    ) -> int:
        """Scan in turn each file of the INCLUDE at pos.

        Returns:
            The position after the list of files
        """
        keyword = tokens[pos].value
        pos += 1

        if tokens[pos].type != TokenType.STRING_LITERAL:
            scan.body.skipped.append(
                f"unresolved {keyword}{self._location(include_chain)}: {tokens[pos].source_text()}"
            )
            return pos

        while tokens[pos].type == TokenType.STRING_LITERAL:
            reason = self._follow_include(tokens[pos], variables, include_chain, scan)
            if reason is not None:
                scan.body.skipped.append(
                    f"{reason} {keyword}{self._location(include_chain)}: {tokens[pos].source_text()}"
                )
            pos += 1

        return pos

    def _follow_include(
        self,
        path_token: Token,
        variables: dict[str, str],
        include_chain: tuple[Path, ...],
        scan: _BodyScan,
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
        if scan_key in scan.scanned_includes:
            variables.clear()
            variables.update(scan.scanned_includes[scan_key])
            return None

        try:
            tokens = self.include_reader.read_tokens(path)
        except OSError as error:
            logger.debug("Cannot read included file %s: %s", path, error)
            return "unreadable"

        self._scan(tokens, 0, variables, include_chain + (path,), scan)
        scan.scanned_includes[scan_key] = dict(variables)
        return None

    def _location(self, include_chain: tuple[Path, ...]) -> str:
        """Describe the included file being scanned, empty in the TP2 itself."""
        if not include_chain or self.include_reader is None:
            return ""
        return f" in {self.include_reader.describe(include_chain[-1])}"

    # ------------------------------------------------------------------
    # Functions and macros
    # ------------------------------------------------------------------

    def _define_routine(
        self,
        tokens: list[Token],
        pos: int,
        variables: dict[str, str],
        include_chain: tuple[Path, ...],
        scan: _BodyScan,
    ) -> int:
        """Keep the routine whose name is at pos for its launches, without reading its body.

        Returns:
            The position after the definition, or after its name when its body
            has no end: the code is then read where it stands
        """
        definition_start = pos - 1
        name = self._routine_name(tokens[pos], variables)
        while tokens[pos].type not in (TokenType.BEGIN, TokenType.EOF):
            pos += 1
        end = self._block_end(tokens, pos)
        if end is None:
            logger.debug("Unclosed routine %s%s", name, self._location(include_chain))
            return pos + 1

        scan.definition_ends[id(tokens), definition_start] = end
        if name is not None:
            scan.routines[name.upper()] = Routine(name, tokens, pos + 1, end, include_chain)
        return end + 1

    def _block_end(self, tokens: list[Token], pos: int) -> int | None:
        """Return the position of the END closing the BEGIN at pos, None without one."""
        depth = 0
        for index in range(pos, len(tokens)):
            token = tokens[index]
            if token.type == TokenType.BEGIN:
                depth += 1
            elif token.type != TokenType.IDENTIFIER:
                continue
            elif token.value in self.BLOCK_COMMANDS:
                depth += 1
            elif token.value == self.BLOCK_END:
                depth -= 1
                if depth == 0:
                    return index
        return None

    def _launch_routine(
        self,
        tokens: list[Token],
        pos: int,
        variables: dict[str, str],
        include_chain: tuple[Path, ...],
        scan: _BodyScan,
    ) -> int:
        """Scan the body of the routine launched at pos, in the file defining it.

        A macro shares the variables of its caller; a function gets a copy.

        Returns:
            The position after the name of the routine
        """
        command = tokens[pos]
        pos += 1
        if tokens[pos].value.upper() == self.EVALUATE_KEYWORD:
            pos += 1

        name = self._routine_name(tokens[pos], variables)
        if name is None:
            scan.body.skipped.append(
                f"unresolved {command.value}{self._location(include_chain)}: "
                f"{tokens[pos].source_text()}"
            )
            return pos + 1

        routine = scan.routines.get(name.upper())
        if routine is None or routine.place in scan.running:
            return pos + 1

        scan_key = (routine.place, frozenset(variables.items()))
        if scan_key not in scan.scanned_routines:
            known = dict(variables)
            scan.running.add(routine.place)
            self._scan(
                routine.tokens, routine.start, known, routine.include_chain, scan, routine.end
            )
            scan.running.remove(routine.place)
            scan.scanned_routines[scan_key] = known

        if command.value in self.MACRO_LAUNCHES:
            variables.clear()
            variables.update(scan.scanned_routines[scan_key])
        return pos + 1

    @staticmethod
    def _routine_name(token: Token, variables: dict[str, str]) -> str | None:
        """Return the name a definition or a launch gives, None if it uses an unknown variable."""
        return expand_variables(argument_text(token), variables)

    # ------------------------------------------------------------------
    # Variables
    # ------------------------------------------------------------------

    def _is_assignment(self, token: Token) -> bool:
        return token.type == TokenType.SPRINT or (
            token.type == TokenType.IDENTIFIER and token.value in self.SET_COMMANDS
        )

    def _variables_only_set(self, tokens: list[Token], pos: int) -> frozenset[str] | None:
        """Return the variables set by the branches of the condition ending at pos.

        Returns:
            None if a branch may do anything else, or if none sets a variable
        """
        names: set[str] = set()
        while True:
            if tokens[pos].type == TokenType.THEN:
                pos += 1
            if tokens[pos].type != TokenType.BEGIN:
                return None
            end = self._block_end(tokens, pos)
            branch = self._variables_set(tokens, pos + 1, end) if end is not None else None
            if end is None or branch is None:
                return None
            names |= branch

            pos = end + 1
            if tokens[pos].value != self.ELSE_KEYWORD:
                return frozenset(names) or None
            pos += 1
            if tokens[pos].type in self.CONDITION_KEYWORDS:
                pos = self._condition_end(tokens, pos + 1)

    def _variables_set(self, tokens: list[Token], pos: int, end: int) -> set[str] | None:
        """Return the variables the code from pos to end sets, None if it may do anything else.

        A word in capitals is taken for a command, and an array or a name built
        from another variable cannot be followed.
        """
        names: set[str] = set()
        while pos < end:
            name = tokens[pos + 1]
            if (
                not self._is_assignment(tokens[pos])
                or name.type not in self.VARIABLE_ARGUMENT_TYPES
                or "%" in argument_text(name)
                or tokens[pos + 2].type == TokenType.LPAREN
            ):
                return None
            names.add(name.value)

            pos += 2
            while pos < end and not self._is_assignment(tokens[pos]):
                value = tokens[pos]
                if value.type not in self.VALUE_TYPES or (
                    value.type == TokenType.IDENTIFIER
                    and value.value.isupper()
                    and value.value != self.EVALUATE_KEYWORD
                ):
                    return None
                pos += 1
        return names

    def _used_variables(self, scan: _BodyScan) -> frozenset[str]:
        """Return the variables set by the tests that the code read, or the files of the mod, use.

        Any mention but the name an assignment sets counts, even in a message.
        """
        names = {name for test in scan.tests for name in test.variables or ()}
        if not names:
            return frozenset()

        mention = re.compile(
            rf"(?<![\w#])(?:{'|'.join(map(re.escape, sorted(names)))})(?![\w#])"
        )
        used: set[str] = set()
        for tokens, pos, end in scan.parts.values():
            while pos < end:
                token = tokens[pos]
                definition_end = scan.definition_ends.get((id(tokens), pos))
                if definition_end is not None:
                    pos = definition_end
                elif self._is_assignment(token):
                    pos += 1
                elif token.type in self.VARIABLE_ARGUMENT_TYPES:
                    used.update(mention.findall(token.value))
                pos += 1

        if self.include_reader is not None and names - used:
            used |= names & self.include_reader.evaluated_variables()
        return frozenset(used)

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
