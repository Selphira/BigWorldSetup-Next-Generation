"""Component blocks of a TP2: their header flags, then the requirements of their body."""

from __future__ import annotations

from dataclasses import dataclass, field
import re

from core.ComponentRequirement import ComponentOrder, ComponentRequirement, RequirementKind
from core.tp2.ComponentBodyScanner import ComponentBody, ComponentBodyScanner
from core.tp2.GamePredicateParser import GamePredicateParser
from core.tp2.IncludeReader import IncludeReader
from core.tp2.RequirementPredicateParser import (
    RequirementPredicateParser,
    read_component_target,
)
from core.tp2.Tokenizer import Token, Tokenizer, TokenType, Tp2Text
from core.tp2.WeiDUCommands import WEIDU_COMMANDS


@dataclass
class ComponentHeader:
    """Component flags declared between BEGIN and the first action of a block.

    Attributes:
        body_start: Index, in the block tokens, of the first token after the
            flags (the EOF token when the block has no body)
        text_ref: Reference to the label translation string ID
        text: Direct label text
        designated: Explicit DESIGNATED number
        deprecated: Whether the component is DEPRECATED
        subcomponent_ref: Reference to the SUBCOMPONENT label translation string ID
        subcomponent_text: Direct SUBCOMPONENT label text
        label: LABEL value
        games: Games kept by all the REQUIRE_PREDICATE, None when unrestricted,
            empty when on no game
        no_log_record: Whether the component is excluded from WeiDU.log
        requirements: Requirements of the REQUIRE_COMPONENT and FORBID_COMPONENT
            flags and of the REQUIRE_PREDICATE, in declaration order
        skipped_requirements: Reasons for the requirements left out, each
            with its source, left for the caller to report
        orders: Installation orders of the METADATA flags, in declaration order
    """

    body_start: int
    text_ref: str | None = None
    text: str | None = None
    designated: str | None = None
    deprecated: bool = False
    subcomponent_ref: str | None = None
    subcomponent_text: str | None = None
    label: str | None = None
    games: list[str] | None = None
    no_log_record: bool = False
    requirements: list[ComponentRequirement] = field(default_factory=list)
    skipped_requirements: list[str] = field(default_factory=list)
    orders: list[ComponentOrder] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class HeaderPredicate:
    """A REQUIRE_PREDICATE of a header, read once the games of the component are known.

    Attributes:
        tokens: The predicate, followed by its message when it has one
        holds: Known games on which the predicate can hold
        requirement_index: Position of its requirements among those of the header
        skipped_index: Position of its skipped reasons among those of the header
    """

    tokens: list[Token]
    holds: frozenset[str]
    requirement_index: int
    skipped_index: int


@dataclass
class ComponentBlock:
    """A component block read from its header and its body.

    Attributes:
        header: Component flags of the block
        body: Optional requirements of the code, on targets the header does not name
    """

    header: ComponentHeader
    body: ComponentBody

    @property
    def requirements(self) -> list[ComponentRequirement]:
        """Requirements of the header, then those of the body."""
        return self.header.requirements + self.body.requirements

    @property
    def skipped_requirements(self) -> list[str]:
        """Reasons for the requirements left out in the header and the body."""
        return self.header.skipped_requirements + self.body.skipped


class ComponentParser:
    """Extracts component blocks from TP2 content and reads them.

    The header grammar is strict: WeiDU defines a closed list of component
    flags, each read with its arguments. The first token that is not a flag
    starts the body, which is only scanned for the components it tests.
    """

    # The label may touch BEGIN (BEGIN~Label~). WeiDU also takes a bare word
    # as a label (BEGIN Mod_Name): only on the line of BEGIN, a BEGIN alone on
    # its line opening the block of an action written on the line before.
    BEGIN_PATTERN = re.compile(
        r"""
        ^\s*BEGIN
        (?:
            \s*(?:@\s*-?\d+|~[^~]*~(?!\s*=)|"[^"]*"(?!\s*=))
          | [ \t]+(?P<word>[^\W\d][\w.\-\#]*)
        )
        """,
        re.MULTILINE | re.VERBOSE,
    )

    # Token types a WeiDU String argument can take, bare words included.
    STRING_ARGUMENT_TYPES = frozenset(
        {TokenType.STRING_LITERAL, TokenType.STRING_REF, TokenType.IDENTIFIER, TokenType.NUMBER}
    )

    # Flags followed by a fixed number of String arguments.
    STRING_ARGUMENT_COUNTS = {
        TokenType.FORBID_COMPONENT: 3,
        TokenType.FORBID_FILE: 2,
        TokenType.INSTALL_BY_DEFAULT: 0,
        TokenType.METADATA: 1,
        TokenType.NO_LOG_RECORD: 0,
        TokenType.REQUIRE_COMPONENT: 3,
        TokenType.REQUIRE_FILE: 2,
    }

    # Component flags naming a component of another or of the same mod.
    COMPONENT_REQUIREMENT_KINDS = {
        TokenType.FORBID_COMPONENT: RequirementKind.FORBIDDEN,
        TokenType.REQUIRE_COMPONENT: RequirementKind.REQUIRED,
    }

    # Predicate functions by number of arguments. The arguments of other
    # functions cannot be counted.
    PREDICATE_ARGUMENT_COUNTS = {
        "ENGINE_IS": 1,
        "FILE_CONTAINS": 2,
        "FILE_CONTAINS_EVALUATED": 2,
        "FILE_EXISTS": 1,
        "FILE_EXISTS_IN_GAME": 1,
        "FILE_MD5": 2,
        "FILE_SIZE": 2,
        "GAME_INCLUDES": 1,
        "GAME_IS": 1,
        "IS_AN_INT": 1,
        "MOD_IS_INSTALLED": 2,
        "RESOURCE_CONTAINS": 2,
        "VARIABLE_IS_SET": 1,
    }

    # Binary operators written as words, between two predicate operands.
    PREDICATE_OPERATOR_NAMES = frozenset(
        {
            "BAND",
            "BOR",
            "BXOR",
            "BLSL",
            "BLSR",
            "BASR",
            "STR_CMP",
            "STR_EQ",
            "STRING_COMPARE",
            "STRING_COMPARE_CASE",
            "STRING_COMPARE_REGEXP",
            "STRING_CONTAINS_REGEXP",
            "STRING_EQUAL",
            "STRING_EQUAL_CASE",
            "STRING_MATCHES_REGEXP",
        }
    )

    def __init__(
        self,
        supported_games: set[str] | None = None,
        include_reader: IncludeReader | None = None,
    ):
        self.tokenizer = Tokenizer()
        self.game_parser = GamePredicateParser(supported_games)
        self.predicate_parser = RequirementPredicateParser(self.game_parser)
        self.body_scanner = ComponentBodyScanner(include_reader)

    def split_components(self, tp2_text: Tp2Text) -> tuple[str, list[str]]:
        """Split TP2 content into its prelude and its component blocks.

        A component starts with a BEGIN and its label at the start of a line
        of code; a BEGIN inside a string, or followed by a WeiDU command, does
        not start one.

        Returns:
            The text before the first component, and each component block
            from its BEGIN
        """
        text = tp2_text.text
        starts = [
            match.start()
            for match in self.BEGIN_PATTERN.finditer(tp2_text.code)
            if match["word"] not in WEIDU_COMMANDS
        ]
        if not starts:
            return text, []

        ends = [*starts[1:], len(text)]
        blocks = [text[start:end].strip() for start, end in zip(starts, ends, strict=True)]
        return text[: starts[0]], [block for block in blocks if block]

    def read_prelude_variables(self, prelude: str, variables: dict[str, str]) -> dict[str, str]:
        """Complete variables with those defined before the first component, as in ALWAYS.

        Args:
            prelude: TP2 content before the first component
            variables: Variables WeiDU defines for every TP2

        Returns:
            A new dictionary of the variables known to every component
        """
        prelude_variables = dict(variables)
        self.body_scanner.define_variables(self.tokenizer.tokenize(prelude), prelude_variables)
        return prelude_variables

    def parse_block(
        self, block_text: str, variables: dict[str, str] | None = None
    ) -> ComponentBlock | None:
        """Tokenize a component block and read its header and body.

        A target the header already requires or forbids is not repeated
        as an optional requirement of the body.

        Args:
            block_text: Component block, from its BEGIN
            variables: Text variables known before the block

        Returns:
            The component block, or None if it does not start with BEGIN
        """
        tokens = self.tokenizer.tokenize(block_text)
        header = self.parse_header(tokens, variables)
        if header is None:
            return None

        body = self.body_scanner.scan(tokens, header.body_start, variables)
        header_targets = {
            target for requirement in header.requirements for target in requirement.alternatives
        }
        body.requirements = [
            requirement
            for requirement in body.requirements
            if requirement.alternatives[0] not in header_targets
        ]

        return ComponentBlock(header, body)

    def parse_header(
        self, tokens: list[Token], variables: dict[str, str] | None = None
    ) -> ComponentHeader | None:
        """Read the component flags of a tokenized block.

        Args:
            tokens: Tokens of the block, from its BEGIN
            variables: Text variables known before the block, which the tp2
                of a requirement may reference

        Returns:
            The component header, or None if the tokens do not start with BEGIN
        """
        if not tokens or tokens[0].type != TokenType.BEGIN:
            return None

        header = ComponentHeader(body_start=0)
        predicates: list[HeaderPredicate] = []
        header.text_ref, header.text, pos = self._read_label(tokens, 1, bare_word=True)
        # Some mods follow the label with a second, unused string.
        _, _, pos = self._read_label(tokens, pos)

        variables = variables or {}
        while (
            next_pos := self._read_flag(tokens, pos, header, predicates, variables)
        ) is not None:
            pos = next_pos

        header.body_start = pos
        self._read_predicates(header, predicates, variables)
        return header

    def _read_predicates(
        self,
        header: ComponentHeader,
        predicates: list[HeaderPredicate],
        variables: dict[str, str],
    ) -> None:
        """Restrict the component to the games of all its predicates, then read their requirements.

        A requirement depends on the games of the whole component, not only
        on those of its own predicate: the predicates are read last, their
        requirements put back in declaration order.
        """
        if not predicates:
            return

        holds = frozenset.intersection(*(predicate.holds for predicate in predicates))
        header.games = self.game_parser.component_games(holds)

        for predicate in reversed(predicates):
            result = self.predicate_parser.read(predicate.tokens, header.games, variables)
            index = predicate.requirement_index
            header.requirements[index:index] = result.requirements
            index = predicate.skipped_index
            header.skipped_requirements[index:index] = result.skipped

    # ------------------------------------------------------------------
    # Flags
    # ------------------------------------------------------------------

    def _read_flag(
        self,
        tokens: list[Token],
        pos: int,
        header: ComponentHeader,
        predicates: list[HeaderPredicate],
        variables: dict[str, str],
    ) -> int | None:
        """Read the flag at pos into the header, or into predicates for a REQUIRE_PREDICATE.

        Returns:
            The position after the flag, or None if pos is not a flag
        """
        flag = tokens[pos].type
        pos += 1

        if flag == TokenType.DESIGNATED:
            if tokens[pos].type == TokenType.NUMBER:
                header.designated = str(int(tokens[pos].value))
            return self._skip_strings(tokens, pos, 1)

        if flag == TokenType.DEPRECATED:
            header.deprecated = True
            return self._skip_strings(tokens, pos, 1)

        if flag in (TokenType.SUBCOMPONENT, TokenType.FORCED_SUBCOMPONENT):
            header.subcomponent_ref, header.subcomponent_text, pos = self._read_label(
                tokens, pos
            )
            return self._skip_optional_predicate(tokens, pos)

        if flag == TokenType.GROUP:
            _, pos = self._read_name(tokens, pos)
            return self._skip_optional_predicate(tokens, pos)

        if flag == TokenType.LABEL:
            header.label, pos = self._read_name(tokens, pos)
            return pos

        if flag == TokenType.REQUIRE_PREDICATE:
            holds, _ = self.game_parser.read_games(tokens, pos)
            # A literal message may already be taken as an argument of the
            # predicate; a bare word is the body, not the message.
            start, pos = pos, self._predicate_end(tokens, pos)
            if tokens[pos].type in (TokenType.STRING_REF, TokenType.STRING_LITERAL):
                pos += 1
            predicates.append(
                HeaderPredicate(
                    tokens=tokens[start:pos],
                    holds=holds,
                    requirement_index=len(header.requirements),
                    skipped_index=len(header.skipped_requirements),
                )
            )
            return pos

        if flag in self.COMPONENT_REQUIREMENT_KINDS:
            return self._read_component_requirement(tokens, pos, flag, header, variables)

        if flag == TokenType.METADATA:
            return self._read_metadata(tokens, pos, header)

        if flag == TokenType.NO_LOG_RECORD:
            header.no_log_record = True

        if flag in self.STRING_ARGUMENT_COUNTS:
            return self._skip_strings(tokens, pos, self.STRING_ARGUMENT_COUNTS[flag])

        return None

    @staticmethod
    def _read_label(
        tokens: list[Token], pos: int, bare_word: bool = False
    ) -> tuple[str | None, str | None, int]:
        """Read a label given as a string reference or a literal.

        Args:
            bare_word: Whether a bare word is a literal too, as the label of a
                component is; elsewhere it is the first word of the body

        Returns:
            The string reference, the literal text and the position after the label
        """
        token = tokens[pos]
        if token.type == TokenType.STRING_REF:
            return token.value, None, pos + 1
        if token.type == TokenType.STRING_LITERAL:
            return None, token.value, pos + 1
        if bare_word and token.type == TokenType.IDENTIFIER:
            return None, token.value, pos + 1
        return None, None, pos

    def _read_component_requirement(
        self,
        tokens: list[Token],
        pos: int,
        flag: TokenType,
        header: ComponentHeader,
        variables: dict[str, str],
    ) -> int:
        """Read the tp2, component and message of a component flag into the header.

        A target given by a variable or a component that is not a number
        cannot be resolved: the flag is kept as unresolved.

        Returns:
            The position after the flag arguments
        """
        end = self._skip_strings(tokens, pos, self.STRING_ARGUMENT_COUNTS[flag])
        arguments = tokens[pos:end]

        target, _ = read_component_target(arguments, 0, variables)
        if target is None:
            values = " ".join(token.source_text() for token in arguments)
            header.skipped_requirements.append(f"unresolved target: {flag.name} {values}")
            return end

        text_ref, text = None, None
        if len(arguments) > 2:
            text_ref, text, _ = self._read_label(tokens, pos + 2)

        header.requirements.append(
            ComponentRequirement(
                kind=self.COMPONENT_REQUIREMENT_KINDS[flag],
                alternatives=(target,),
                text_ref=text_ref,
                text=text,
            )
        )
        return end

    def _read_metadata(self, tokens: list[Token], pos: int, header: ComponentHeader) -> int:
        """Read the installation orders of a METADATA flag into the header.

        Returns:
            The position after the flag argument
        """
        metadata, end = self._read_name(tokens, pos)
        if metadata is None:
            return end

        orders, ignored = ComponentOrder.read_metadata(metadata)
        header.orders.extend(orders)
        header.skipped_requirements.extend(
            f"unsupported METADATA clause: {clause}" for clause in ignored
        )
        return end

    def _read_name(self, tokens: list[Token], pos: int) -> tuple[str | None, int]:
        """Read a name given as a literal or a bare word; a string reference is skipped."""
        token = tokens[pos]
        if token.type in (TokenType.STRING_LITERAL, TokenType.IDENTIFIER):
            return token.value, pos + 1
        return None, self._skip_strings(tokens, pos, 1)

    def _skip_strings(self, tokens: list[Token], pos: int, count: int) -> int:
        """Skip up to count String arguments."""
        for _ in range(count):
            if tokens[pos].type not in self.STRING_ARGUMENT_TYPES:
                break
            pos += 1
        return pos

    # ------------------------------------------------------------------
    # Predicate bounds
    # ------------------------------------------------------------------

    def _skip_optional_predicate(self, tokens: list[Token], pos: int) -> int:
        """Skip the predicate that may follow a SUBCOMPONENT or GROUP argument."""
        token = tokens[pos]
        starts_predicate = (
            token.type in (TokenType.LPAREN, TokenType.NOT)
            or self._predicate_argument_count(token) is not None
        )
        return self._predicate_end(tokens, pos) if starts_predicate else pos

    def _predicate_end(self, tokens: list[Token], pos: int) -> int:
        """Find the end of the predicate starting at pos, without evaluating it."""
        pos = self._term_end(tokens, pos)
        while tokens[pos].type in (TokenType.AND, TokenType.OR):
            pos = self._term_end(tokens, pos + 1)
        return pos

    def _term_end(self, tokens: list[Token], pos: int) -> int:
        """Find the end of a predicate term: a negation, a parenthesized group or a call."""
        while tokens[pos].type == TokenType.NOT:
            pos += 1

        token = tokens[pos]
        if token.type == TokenType.EOF:
            return pos

        if token.type == TokenType.LPAREN:
            return self._closing_parenthesis_end(tokens, pos)

        pos += 1
        argument_count = self._predicate_argument_count(token)
        if argument_count is not None:
            pos = self._skip_strings(tokens, pos, argument_count)

        return self._operands_end(tokens, pos)

    def _predicate_argument_count(self, token: Token) -> int | None:
        """Return the number of arguments of a predicate function, None if unknown."""
        if token.type in (TokenType.STRING_LITERAL, TokenType.STRING_REF, TokenType.NUMBER):
            return None
        return self.PREDICATE_ARGUMENT_COUNTS.get(token.value.upper())

    def _operands_end(self, tokens: list[Token], pos: int) -> int:
        """Skip the arguments and comparison operands that follow a term.

        The tokenizer drops symbolic operators ("=", "<", ">"), so an operand
        directly follows its term; "!=" leaves a NOT. Arguments that cannot
        be counted are taken as literals. String references are left out, as
        they are the message closing a REQUIRE_PREDICATE.
        """
        while True:
            token = tokens[pos]
            if token.type in (TokenType.STRING_LITERAL, TokenType.NUMBER):
                pos += 1
            elif token.type == TokenType.LPAREN:
                pos = self._closing_parenthesis_end(tokens, pos)
            elif token.type == TokenType.NOT or (
                token.type == TokenType.IDENTIFIER
                and token.value.upper() in self.PREDICATE_OPERATOR_NAMES
            ):
                pos = self._term_end(tokens, pos + 1)
            else:
                return pos

    @staticmethod
    def _closing_parenthesis_end(tokens: list[Token], pos: int) -> int:
        """Return the position after the parenthesis closing the one at pos."""
        depth = 0
        while tokens[pos].type != TokenType.EOF:
            if tokens[pos].type == TokenType.LPAREN:
                depth += 1
            elif tokens[pos].type == TokenType.RPAREN:
                depth -= 1
                if depth == 0:
                    return pos + 1
            pos += 1
        return pos
