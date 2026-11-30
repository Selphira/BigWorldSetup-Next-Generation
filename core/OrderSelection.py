"""Moves of the selected entries of an install order."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class SelectionMove(Enum):
    """Moves the user can apply to the selected rows of an install order."""

    UP = "up"
    DOWN = "down"
    TOP = "top"
    BOTTOM = "bottom"
    BEFORE = "before"
    AFTER = "after"

    @property
    def needs_target(self) -> bool:
        """True when the move places the selection relative to another entry."""
        return self in (SelectionMove.BEFORE, SelectionMove.AFTER)


@dataclass(frozen=True, slots=True)
class OrderSelection[T]:
    """An install order and the positions of its selected entries.

    Every move returns a new selection where the same entries stay selected. Moving up or
    down shifts each block of consecutive entries by one position and keeps the gaps
    between blocks; the other moves gather the selection in its current order.

    Attributes:
        order: Entries in installation order
        selected: Positions of the selected entries, sorted and without duplicates
    """

    order: tuple[T, ...]
    selected: tuple[int, ...]

    @classmethod
    def of(cls, order: list[T], selected: set[int] | list[int]) -> OrderSelection[T]:
        """Build a selection, ignoring the positions outside the order."""
        positions = sorted({position for position in selected if 0 <= position < len(order)})
        return cls(tuple(order), tuple(positions))

    # ========================================
    # State
    # ========================================

    @property
    def selected_entries(self) -> list[T]:
        return [self.order[position] for position in self.selected]

    @property
    def can_move_up(self) -> bool:
        """True when a selected entry has an unselected one just above it."""
        chosen = set(self.selected)
        return any(position - 1 not in chosen for position in chosen if position > 0)

    @property
    def can_move_down(self) -> bool:
        """True when a selected entry has an unselected one just below it."""
        chosen = set(self.selected)
        last = len(self.order) - 1
        return any(position + 1 not in chosen for position in chosen if position < last)

    def can_apply(self, move: SelectionMove) -> bool:
        """True when the move can change the order of a non-empty selection."""
        if not self.selected:
            return False
        if move in (SelectionMove.UP, SelectionMove.TOP):
            return self.can_move_up
        if move in (SelectionMove.DOWN, SelectionMove.BOTTOM):
            return self.can_move_down
        return len(self.selected) < len(self.order)

    def is_target(self, position: int) -> bool:
        """True when the selection can be placed before or after this position."""
        return 0 <= position < len(self.order) and position not in self.selected

    # ========================================
    # Moves
    # ========================================

    def moved(self, move: SelectionMove, target: int | None = None) -> OrderSelection[T]:
        """Apply a move; ``target`` is the position of the entry a relative move refers to.

        Raises:
            ValueError: If a relative move has no valid target
        """
        if move == SelectionMove.UP:
            return self._shifted(step=-1)
        if move == SelectionMove.DOWN:
            return self._shifted(step=1)
        if move == SelectionMove.TOP:
            return self._gathered_at(0)
        if move == SelectionMove.BOTTOM:
            return self._gathered_at(len(self.order) - len(self.selected))

        if target is None or not self.is_target(target):
            raise ValueError(f"Invalid target {target} for {move.value}")
        chosen = set(self.selected)
        remaining_before = sum(1 for position in range(target) if position not in chosen)
        offset = 1 if move == SelectionMove.AFTER else 0
        return self._gathered_at(remaining_before + offset)

    def _shifted(self, step: int) -> OrderSelection[T]:
        """Swap each selected block with the unselected entry next to it, if any."""
        entries = list(self.order)
        selected = set(self.selected)
        chosen = [position in selected for position in range(len(entries))]
        positions = range(1, len(entries)) if step < 0 else range(len(entries) - 2, -1, -1)

        for position in positions:
            neighbour = position + step
            if chosen[position] and not chosen[neighbour]:
                entries[position], entries[neighbour] = entries[neighbour], entries[position]
                chosen[position], chosen[neighbour] = chosen[neighbour], chosen[position]

        return OrderSelection(
            tuple(entries), tuple(position for position, flag in enumerate(chosen) if flag)
        )

    def _gathered_at(self, start: int) -> OrderSelection[T]:
        """Place the selection as one block at ``start`` among the unselected entries."""
        chosen = set(self.selected)
        remaining = [
            entry for position, entry in enumerate(self.order) if position not in chosen
        ]
        entries = remaining[:start] + self.selected_entries + remaining[start:]
        return OrderSelection(tuple(entries), tuple(range(start, start + len(chosen))))
