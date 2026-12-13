"""Requirements on other components read from a REQUIRE_PREDICATE."""

from __future__ import annotations

from dataclasses import dataclass, field

from core.ComponentRequirement import (
    ComponentRequirement,
    ComponentTarget,
    RequirementKind,
    normalize_tp2_name,
)
from core.tp2.GamePredicateParser import GamePredicateParser
from core.tp2.Tokenizer import Token, TokenType, argument_text, expand_variables

# Clauses a REQUIRE_PREDICATE may expand to before its requirements are skipped
TP2_PREDICATE_MAX_CLAUSES = 16

# WeiDU function giving the number of the component of a tp2 that declares a LABEL.
ID_OF_LABEL_FUNCTION = "ID_OF_LABEL"


def read_component_target(
    tokens: list[Token], pos: int, variables: dict[str, str] | None = None
) -> tuple[ComponentTarget | None, int]:
    """Read the tp2 and component starting at pos, as a flag or MOD_IS_INSTALLED names them.

    The component is a number, or "ID_OF_LABEL tp2 label", parenthesized or
    not, on the same tp2. A tp2 may reference the text variables known
    there; a component number or label may not.

    Args:
        tokens: Tokens holding the arguments
        pos: Index of the tp2 argument
        variables: Text variables known where the arguments are read

    Returns:
        The target, None if a tp2 references an unknown variable, the
        component is given by a variable or is not a number, or the label is
        that of another tp2; and the position after the arguments read
    """
    variables = variables or {}
    label_reference = _read_label_reference(tokens, pos + 1)
    if label_reference is not None:
        label_tp2, label, end = label_reference
        tp2 = _expand_tp2_name(tokens[pos], variables)
        label_tp2_name = _expand_tp2_name(label_tp2, variables)
        if tp2 is None or label_tp2_name is None or not _names_literal(label):
            return None, end
        if normalize_tp2_name(tp2) != normalize_tp2_name(label_tp2_name):
            return None, end
        return ComponentTarget(tp2=tp2, label=label.value.strip()), end

    end = min(pos + 2, len(tokens))
    if end - pos < 2:
        return None, end

    tp2, component = _expand_tp2_name(tokens[pos], variables), tokens[pos + 1]
    if tp2 is None or not _names_literal(component):
        return None, end
    if not component.value.strip().isdigit():
        return None, end

    return ComponentTarget(tp2=tp2, component=str(int(component.value.strip()))), end


def _read_label_reference(tokens: list[Token], pos: int) -> tuple[Token, Token, int] | None:
    """Read the "ID_OF_LABEL tp2 label" at pos, possibly in parentheses.

    Returns:
        The tp2 and label tokens and the position after the reference, or
        None if pos does not start one
    """
    parenthesized = pos < len(tokens) and tokens[pos].type == TokenType.LPAREN
    start = pos + 1 if parenthesized else pos
    end = start + 3
    if end > len(tokens):
        return None
    function = tokens[start]
    if function.type != TokenType.IDENTIFIER or function.value.upper() != ID_OF_LABEL_FUNCTION:
        return None

    if parenthesized:
        if end >= len(tokens) or tokens[end].type != TokenType.RPAREN:
            return None
        end += 1

    return tokens[start + 1], tokens[start + 2], end


def _names_literal(token: Token) -> bool:
    """Tell whether a component or label argument is written out, not a variable."""
    if token.delimiter == "%" or "%" in token.value:
        return False
    return _is_name_argument(token) and bool(token.value.strip())


def _expand_tp2_name(token: Token, variables: dict[str, str]) -> str | None:
    """Return the tp2 name an argument gives, its variable references expanded.

    Returns:
        The tp2 name, or None if the argument is not a name or references an
        unknown variable
    """
    if not _is_name_argument(token):
        return None
    name = expand_variables(argument_text(token), variables)
    if name is None or not name.strip():
        return None
    return name


def _is_name_argument(token: Token) -> bool:
    """Tell whether a token can be a tp2, component or label argument."""
    return token.type in (TokenType.STRING_LITERAL, TokenType.IDENTIFIER, TokenType.NUMBER)


@dataclass(frozen=True, slots=True)
class ModCondition:
    """MOD_IS_INSTALLED on a resolved component."""

    target: ComponentTarget


@dataclass(frozen=True, slots=True)
class GameCondition:
    """GAME_IS or GAME_INCLUDES, as the supported games that satisfy it."""

    games: frozenset[str]


@dataclass(frozen=True, slots=True)
class OpaqueCondition:
    """A condition no requirement can express.

    Attributes:
        text: The condition as written in the TP2
        names_mod: Whether it tests a mod installation, so that leaving it
            out would lose a requirement
    """

    text: str
    names_mod: bool


@dataclass(frozen=True, slots=True)
class PredicateLiteral:
    """A condition, possibly negated; a negated game is stored as its complement."""

    condition: ModCondition | GameCondition | OpaqueCondition
    negated: bool = False


@dataclass(frozen=True, slots=True)
class PredicateConjunction:
    operands: tuple[PredicateNode, ...]


@dataclass(frozen=True, slots=True)
class PredicateDisjunction:
    operands: tuple[PredicateNode, ...]


PredicateNode = PredicateLiteral | PredicateConjunction | PredicateDisjunction
PredicateClause = tuple[PredicateLiteral, ...]


@dataclass
class PredicateRequirements:
    """Requirements read from a REQUIRE_PREDICATE.

    Attributes:
        requirements: Requirements of the component, in declaration order
        skipped: Reasons for the parts of the predicate left out
    """

    requirements: list[ComponentRequirement] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


class UntranslatablePredicateError(Exception):
    """A predicate, or one of its clauses, cannot be expressed as requirements."""


class RequirementPredicateParser:
    """Reads the MOD_IS_INSTALLED conditions of a REQUIRE_PREDICATE as requirements.

    The predicate is parsed with its negations pushed down to the conditions,
    then expanded into a conjunction of clauses. A clause of installed mods
    is a required requirement whose alternatives are the mods; a clause of a
    single absent mod is a forbidden one. A clause that also holds another
    condition only applies under that condition: it is kept when the games
    of the component never satisfy it, and skipped otherwise.
    """

    MESSAGE_TYPES = frozenset({TokenType.STRING_REF, TokenType.STRING_LITERAL})
    OPERATOR_TYPES = frozenset({TokenType.AND, TokenType.OR, TokenType.RPAREN})

    def __init__(self, game_parser: GamePredicateParser) -> None:
        self.game_parser = game_parser

    def read(
        self,
        tokens: list[Token],
        component_games: list[str] | None,
        variables: dict[str, str] | None = None,
    ) -> PredicateRequirements:
        """Read the requirements of a predicate.

        Args:
            tokens: The predicate, followed by its message when it has one
            component_games: Games of the component, None when unrestricted, empty
                when on no game
            variables: Text variables known before the component, which the
                tp2 of a MOD_IS_INSTALLED may reference

        Returns:
            The requirements and the reasons for the parts left out
        """
        result = PredicateRequirements()
        if not any(token.type == TokenType.MOD_IS_INSTALLED for token in tokens):
            return result

        source = "REQUIRE_PREDICATE " + " ".join(token.source_text() for token in tokens)
        games = (
            set(component_games)
            if component_games is not None
            else self.game_parser.supported_games
        )

        try:
            predicate, message = self._parse(tokens, variables or {})
            clauses = self._clauses(predicate)
        except UntranslatablePredicateError as error:
            result.skipped.append(f"{error}: {source}")
            return result

        text_ref, text = None, None
        if message is not None and message.type == TokenType.STRING_REF:
            text_ref = message.value
        elif message is not None:
            text = message.value

        for clause in clauses:
            try:
                requirement = self._clause_requirement(clause, games, text_ref, text)
            except UntranslatablePredicateError as error:
                result.skipped.append(f"{error}: {source}")
                continue
            if requirement is not None and requirement not in result.requirements:
                result.requirements.append(requirement)

        return result

    # ------------------------------------------------------------------
    # Parsing
    # ------------------------------------------------------------------

    def _parse(
        self, tokens: list[Token], variables: dict[str, str]
    ) -> tuple[PredicateNode, Token | None]:
        """Parse the predicate and find its message.

        Returns:
            The predicate and its message token, None when it has none
        """
        predicate, pos = self._parse_or(tokens, 0, variables, negated=False)

        if pos == len(tokens):
            return predicate, None
        if pos == len(tokens) - 1 and tokens[pos].type in self.MESSAGE_TYPES:
            return predicate, tokens[pos]
        raise UntranslatablePredicateError(f"unexpected {tokens[pos].source_text()!r}")

    def _parse_or(
        self, tokens: list[Token], pos: int, variables: dict[str, str], negated: bool
    ) -> tuple[PredicateNode, int]:
        operands = []
        operand, pos = self._parse_and(tokens, pos, variables, negated)
        operands.append(operand)

        while pos < len(tokens) and tokens[pos].type == TokenType.OR:
            operand, pos = self._parse_and(tokens, pos + 1, variables, negated)
            operands.append(operand)

        return self._combine(operands, conjunction=negated), pos

    def _parse_and(
        self, tokens: list[Token], pos: int, variables: dict[str, str], negated: bool
    ) -> tuple[PredicateNode, int]:
        operands = []
        operand, pos = self._parse_unary(tokens, pos, variables, negated)
        operands.append(operand)

        while pos < len(tokens) and tokens[pos].type == TokenType.AND:
            operand, pos = self._parse_unary(tokens, pos + 1, variables, negated)
            operands.append(operand)

        return self._combine(operands, conjunction=not negated), pos

    @staticmethod
    def _combine(operands: list[PredicateNode], conjunction: bool) -> PredicateNode:
        """Join operands; under a negation, De Morgan swaps AND and OR."""
        if len(operands) == 1:
            return operands[0]
        if conjunction:
            return PredicateConjunction(tuple(operands))
        return PredicateDisjunction(tuple(operands))

    def _parse_unary(
        self, tokens: list[Token], pos: int, variables: dict[str, str], negated: bool
    ) -> tuple[PredicateNode, int]:
        if pos >= len(tokens):
            raise UntranslatablePredicateError("incomplete predicate")

        token = tokens[pos]
        if token.type == TokenType.NOT:
            return self._parse_unary(tokens, pos + 1, variables, not negated)

        if token.type == TokenType.LPAREN:
            node, pos = self._parse_or(tokens, pos + 1, variables, negated)
            if pos >= len(tokens) or tokens[pos].type != TokenType.RPAREN:
                raise UntranslatablePredicateError("unbalanced parentheses")
            return node, pos + 1

        condition, end = self._read_condition(tokens, pos, variables)
        if not self._ends_term(tokens, end):
            # The condition is an operand of a comparison: "MOD_IS_INSTALLED a b = 0"
            end = self._opaque_term_end(tokens, end)
            condition = self._opaque(tokens, pos, end)

        if isinstance(condition, GameCondition) and negated:
            complement = self.game_parser.known_games - condition.games
            return PredicateLiteral(GameCondition(complement)), end
        return PredicateLiteral(condition, negated), end

    def _read_condition(
        self, tokens: list[Token], pos: int, variables: dict[str, str]
    ) -> tuple[ModCondition | GameCondition | OpaqueCondition, int]:
        """Read the condition at pos with its arguments.

        Returns:
            The condition and the position after it
        """
        token = tokens[pos]

        if token.type == TokenType.MOD_IS_INSTALLED:
            target, end = read_component_target(tokens, pos + 1, variables)
            if target is None:
                return self._opaque(tokens, pos, end), end
            return ModCondition(target), end

        if token.type in (TokenType.GAME_IS, TokenType.GAME_INCLUDES):
            games, end = self.game_parser.parse_game_condition(tokens, pos)
            if games is None:
                return self._opaque(tokens, pos, end), end
            return GameCondition(games), end

        end = self._opaque_term_end(tokens, pos)
        return self._opaque(tokens, pos, end), end

    def _ends_term(self, tokens: list[Token], pos: int) -> bool:
        """Tell whether a term may end at pos: an operator, the end or the message."""
        return (
            pos >= len(tokens)
            or tokens[pos].type in self.OPERATOR_TYPES
            or (pos == len(tokens) - 1 and tokens[pos].type in self.MESSAGE_TYPES)
        )

    def _opaque_term_end(self, tokens: list[Token], pos: int) -> int:
        """Find the end of a term the parser does not understand.

        A literal message after such a term cannot be told from its last
        argument: it is kept in the term, and the requirements get no message.
        """
        depth = 0
        while pos < len(tokens):
            token = tokens[pos]
            if depth == 0 and token.type in self.OPERATOR_TYPES:
                break
            if depth == 0 and token.type == TokenType.STRING_REF and pos == len(tokens) - 1:
                break
            if token.type == TokenType.LPAREN:
                depth += 1
            elif token.type == TokenType.RPAREN:
                depth -= 1
            pos += 1
        return pos

    @staticmethod
    def _opaque(tokens: list[Token], start: int, end: int) -> OpaqueCondition:
        term = tokens[start:end]
        return OpaqueCondition(
            text=" ".join(token.source_text() for token in term),
            names_mod=any(token.type == TokenType.MOD_IS_INSTALLED for token in term),
        )

    # ------------------------------------------------------------------
    # Clauses
    # ------------------------------------------------------------------

    def _clauses(self, node: PredicateNode) -> list[PredicateClause]:
        """Expand a predicate into a conjunction of clauses.

        Raises:
            UntranslatablePredicateError: If the expansion exceeds the clause limit
        """
        if isinstance(node, PredicateLiteral):
            return [(node,)]

        if isinstance(node, PredicateConjunction):
            clauses: list[PredicateClause] = []
            for operand in node.operands:
                clauses.extend(self._clauses(operand))
                self._check_clause_count(len(clauses))
            return clauses

        clauses = [()]
        for operand in node.operands:
            operand_clauses = self._clauses(operand)
            self._check_clause_count(len(clauses) * len(operand_clauses))
            clauses = [left + right for left in clauses for right in operand_clauses]
        return clauses

    @staticmethod
    def _check_clause_count(count: int) -> None:
        if count > TP2_PREDICATE_MAX_CLAUSES:
            raise UntranslatablePredicateError(f"more than {TP2_PREDICATE_MAX_CLAUSES} clauses")

    @staticmethod
    def _clause_requirement(
        clause: PredicateClause,
        component_games: set[str],
        text_ref: str | None,
        text: str | None,
    ) -> ComponentRequirement | None:
        """Turn a clause into a requirement.

        Returns:
            The requirement, or None if the clause tests no mod

        Raises:
            UntranslatablePredicateError: If the clause tests a mod in a way
                no requirement can express
        """
        conditions = [literal.condition for literal in clause]
        if any(isinstance(item, OpaqueCondition) and item.names_mod for item in conditions):
            raise UntranslatablePredicateError("unresolved MOD_IS_INSTALLED")

        mods = [literal for literal in clause if isinstance(literal.condition, ModCondition)]
        if not mods:
            return None

        clause_games = set().union(
            *(item.games for item in conditions if isinstance(item, GameCondition))
        )
        if clause_games & component_games:
            raise UntranslatablePredicateError("requirement depending on the game")
        if any(isinstance(item, OpaqueCondition) for item in conditions):
            raise UntranslatablePredicateError("requirement depending on another condition")

        targets = tuple(dict.fromkeys(literal.condition.target for literal in mods))
        negations = {literal.negated for literal in mods}

        if negations == {False}:
            kind = RequirementKind.REQUIRED
        elif negations == {True} and len(targets) == 1:
            kind = RequirementKind.FORBIDDEN
        else:
            raise UntranslatablePredicateError("alternative involving an absent mod")

        return ComponentRequirement(
            kind=kind,
            alternatives=targets,
            text_ref=text_ref,
            text=text,
        )
