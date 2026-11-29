"""Component differences a TP2 merge brings to a stored mod definition."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ComponentChanges:
    """Component differences a TP2 merge brings to a stored definition.

    Keys are installable components: a MUC group stands for its choices,
    since its ``choice_N`` key only reflects its rank in the TP2.
    """

    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    kept_subs: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.added or self.removed or self.kept_subs)

    def describe(self) -> str:
        """Return a one-line report of the changes to review."""
        sections = [
            ("added", self.added),
            ("removed", self.removed),
            ("SUB kept outside TP2", self.kept_subs),
        ]
        return "; ".join(
            f"components {label}: {', '.join(keys)}" for label, keys in sections if keys
        )
