"""Games a component is restricted to by its GAME_IS and GAME_INCLUDES conditions."""

from __future__ import annotations

from dataclasses import dataclass

from constants import SUPPORTED_GAMES
from core.tp2.Tokenizer import Token, TokenType

# Classic games of the catalogue, known even when the mod does not list them.
_CLASSIC_GAMES = frozenset({"bg", "bg2", "bgt", "iwd", "iwd2", "pst", "tutu"})
_GAME_IS_ALIASES: dict[str, str] = {
    "bg1": "bg",
    "totsc": "bg",
    "soa": "bg2",
    "tob": "bg2",
    "iwd1": "iwd",
    "how": "iwd",
    "totlm": "iwd",
    "tutu_totsc": "tutu",
}

# Games holding the content a GAME_INCLUDES value names, among the Enhanced
# Editions and the classic games BWS knows. EE names, which WeiDU does not
# document there, stand for the content of their base game.
_BG1_CONTENT_GAMES = frozenset({"bgee", "sod", "eet", "bg", "bgt", "tutu"})
_BG2_CONTENT_GAMES = frozenset({"bg2ee", "eet", "bg2", "bgt"})
_IWD_CONTENT_GAMES = frozenset({"iwdee", "iwd"})
GAME_INCLUDES_GAMES: dict[str, frozenset[str]] = {
    "bg1": _BG1_CONTENT_GAMES,
    "totsc": _BG1_CONTENT_GAMES,
    "bgee": _BG1_CONTENT_GAMES,
    "sod": frozenset({"sod", "eet"}),
    "bg2": _BG2_CONTENT_GAMES,
    "soa": _BG2_CONTENT_GAMES,
    "tob": _BG2_CONTENT_GAMES,
    "bg2ee": _BG2_CONTENT_GAMES,
    "iwd": _IWD_CONTENT_GAMES,
    "iwd1": _IWD_CONTENT_GAMES,
    "how": _IWD_CONTENT_GAMES,
    "totlm": _IWD_CONTENT_GAMES,
    "pst": frozenset({"pstee", "pst"}),
}


@dataclass(frozen=True, slots=True)
class GameRestriction:
    """Games on which a predicate can hold, and those on which it can fail.

    A condition on anything but the game can hold or fail on every game.
    Keeping both bounds lets a negation swap them instead of complementing
    a bound, which would exclude games where the predicate holds.

    Attributes:
        holds: Games on which the predicate can be true
        fails: Games on which the predicate can be false
    """

    holds: frozenset[str]
    fails: frozenset[str]


class GamePredicateParser:
    """Reads the games GAME_IS and GAME_INCLUDES conditions restrict a component to.

    Conditions are evaluated over every game BWS knows, those of the mod
    included: a component made for a game the mod does not list keeps that
    game, instead of looking unrestricted.
    """

    # Tokens that end the predicate of a component flag.
    FLAG_TYPES = frozenset(
        {
            TokenType.BEGIN,
            TokenType.NO_LOG_RECORD,
            TokenType.DESIGNATED,
            TokenType.SUBCOMPONENT,
            TokenType.FORCED_SUBCOMPONENT,
            TokenType.LABEL,
            TokenType.GROUP,
            TokenType.DEPRECATED,
            TokenType.REQUIRE_PREDICATE,
            TokenType.REQUIRE_COMPONENT,
            TokenType.EOF,
        }
    )
    OPERATOR_TYPES = frozenset({TokenType.AND, TokenType.OR, TokenType.RPAREN})

    def __init__(self, supported_games: set[str] | None = None):
        """Initialize the parser with the games of the mod.

        Args:
            supported_games: Games of the mod, every Enhanced Edition when None
        """
        self.supported_games: frozenset[str] = frozenset(
            supported_games if supported_games is not None else SUPPORTED_GAMES
        )
        self.known_games: frozenset[str] = (
            frozenset(SUPPORTED_GAMES) | _CLASSIC_GAMES | self.supported_games
        )

    def parse_from_tokens(self, tokens: list[Token], pos: int) -> tuple[list[str] | None, int]:
        """Read the games a predicate restricts a component to.

        Returns:
            The games (see component_games) and the position after the predicate
        """
        holds, pos = self.read_games(tokens, pos)
        return self.component_games(holds), pos

    def read_games(self, tokens: list[Token], pos: int) -> tuple[frozenset[str], int]:
        """Read the known games on which a predicate can hold.

        Returns:
            The games and the position after the predicate
        """
        restriction, pos = self._parse_or_expression(tokens, pos)
        return restriction.holds, pos

    def component_games(self, holds: frozenset[str]) -> list[str] | None:
        """Turn the games on which the predicates of a component hold into its games.

        Returns:
            None when the component is unrestricted on the games of the mod;
            otherwise its games among those of the mod, or, when none of
            them, among the known games; an empty list when on no game
        """
        if holds >= self.supported_games:
            return None
        return sorted(holds & self.supported_games or holds)

    def _parse_or_expression(
        self, tokens: list[Token], pos: int
    ) -> tuple[GameRestriction, int]:
        """Parse OR expression (union of conditions)."""
        games, pos = self._parse_and_expression(tokens, pos)

        while pos < len(tokens) and tokens[pos].type == TokenType.OR:
            right_games, pos = self._parse_and_expression(tokens, pos + 1)
            games = GameRestriction(
                holds=games.holds | right_games.holds, fails=games.fails & right_games.fails
            )

        return games, pos

    def _parse_and_expression(
        self, tokens: list[Token], pos: int
    ) -> tuple[GameRestriction, int]:
        """Parse AND expression (intersection of conditions)."""
        games, pos = self._parse_primary_expression(tokens, pos)

        while pos < len(tokens) and tokens[pos].type == TokenType.AND:
            right_games, pos = self._parse_primary_expression(tokens, pos + 1)
            games = GameRestriction(
                holds=games.holds & right_games.holds, fails=games.fails | right_games.fails
            )

        return games, pos

    def _parse_primary_expression(
        self, tokens: list[Token], pos: int
    ) -> tuple[GameRestriction, int]:
        """Parse primary expression (NOT, parentheses, or condition)."""
        if pos >= len(tokens):
            return self._unrestricted(), pos

        token = tokens[pos]

        if token.type == TokenType.NOT:
            games, pos = self._parse_primary_expression(tokens, pos + 1)
            return GameRestriction(holds=games.fails, fails=games.holds), pos

        if token.type == TokenType.LPAREN:
            games, pos = self._parse_or_expression(tokens, pos + 1)
            # Skip closing parenthesis if present
            if pos < len(tokens) and tokens[pos].type == TokenType.RPAREN:
                pos += 1
            return games, pos

        if token.type in (TokenType.GAME_IS, TokenType.GAME_INCLUDES):
            games, pos = self.parse_game_condition(tokens, pos)
            if games is None:
                return self._unrestricted(), pos
            return self._game_condition(games), pos

        while pos < len(tokens):
            token_type = tokens[pos].type
            if token_type in self.OPERATOR_TYPES or token_type in self.FLAG_TYPES:
                break
            pos += 1

        return self._unrestricted(), pos

    def _game_condition(self, games: frozenset[str]) -> GameRestriction:
        """Return the bounds of a condition true on exactly these games."""
        return GameRestriction(holds=frozenset(games), fails=self.known_games - games)

    def _unrestricted(self) -> GameRestriction:
        """Return the bounds of a condition that does not depend on the game."""
        return GameRestriction(holds=self.known_games, fails=self.known_games)

    def parse_game_condition(
        self, tokens: list[Token], pos: int
    ) -> tuple[frozenset[str] | None, int]:
        """Read the GAME_IS or GAME_INCLUDES at pos into the known games satisfying it.

        Its argument is a literal or a bare word; one given by a variable
        cannot be read.

        Returns:
            The games, None if the argument cannot be read, and the position after it
        """
        keyword = tokens[pos].type
        if pos + 1 >= len(tokens):
            return None, pos + 1
        argument = tokens[pos + 1]
        if argument.type not in (TokenType.STRING_LITERAL, TokenType.IDENTIFIER):
            return None, pos + 1
        if argument.delimiter == "%" or "%" in argument.value:
            return None, pos + 2

        value = argument.value.lower()
        if keyword == TokenType.GAME_IS:
            return self._game_is_games(value), pos + 2
        game = value.strip()
        return GAME_INCLUDES_GAMES.get(game, frozenset({game})) & self.known_games, pos + 2

    def _game_is_games(self, value: str) -> frozenset[str]:
        """Return the known games a GAME_IS list names; bgee is BGEE with or without SoD."""
        games = {_GAME_IS_ALIASES.get(name, name) for name in value.split()}
        if "bgee" in games:
            games.add("sod")
        return frozenset(games) & self.known_games
