"""Positions of the components of an install order, as its table shows them."""

from __future__ import annotations

from core.ComponentReference import ComponentReference


class OrderPlacement:
    """Rows where each component of an install order is placed.

    A mod reference stands for every component of the mod in the order.
    """

    def __init__(self, order: list[ComponentReference]) -> None:
        """Index the rows of an install order once.

        Args:
            order: Rows in installation order; pauses take a position like components
        """
        self._positions: dict[ComponentReference, int] = {}
        self._mod_positions: dict[str, list[int]] = {}
        for position, reference in enumerate(order):
            self._positions.setdefault(reference, position)
            self._mod_positions.setdefault(reference.mod_id, []).append(position)
        self._order = order

    def positions_of(self, reference: ComponentReference) -> list[int]:
        """Positions the reference covers, empty when it is not in the order.

        A SUB answer is placed with the component that asks the question.
        """
        if reference.is_mod():
            return self._mod_positions.get(reference.mod_id, [])
        if reference.is_sub_option():
            reference = reference.get_base_component_reference()
        position = self._positions.get(reference)
        return [] if position is None else [position]

    def last_of(self, references: list[ComponentReference]) -> ComponentReference | None:
        """Component placed last among the references, or None if none is placed."""
        positions = [p for reference in references for p in self.positions_of(reference)]
        return self._order[max(positions)] if positions else None

    def first_of(self, references: list[ComponentReference]) -> ComponentReference | None:
        """Component placed first among the references, or None if none is placed."""
        positions = [p for reference in references for p in self.positions_of(reference)]
        return self._order[min(positions)] if positions else None
