"""Requirements a TP2 component declares on other components.

A requirement is read from the TP2 of a mod and names its targets by
their tp2 and component number, or LABEL, before any link with the catalogue.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from pathlib import PureWindowsPath
import re

from constants import TP2_EXTENSION, WEIDU_SETUP_PREFIX

# Notation of a component METADATA, "AFTER = mod1, mod2; BEFORE = mod3": clauses,
# key and value, mods of a value
TP2_METADATA_CLAUSE_SEPARATORS = ";\n"
TP2_METADATA_KEY_SEPARATOR = "="
TP2_METADATA_MOD_SEPARATOR = ","


def normalize_tp2_name(name: str) -> str:
    """Reduce a tp2 reference to the name WeiDU logs it under.

    "MyMod/Setup-MyMod.TP2" and "mymod" both give "mymod".
    """
    return (
        PureWindowsPath(name.strip())
        .name.lower()
        .removesuffix(TP2_EXTENSION)
        .removeprefix(WEIDU_SETUP_PREFIX)
    )


class RequirementKind(Enum):
    """What a requirement asks of its targets."""

    REQUIRED = auto()  # One of the targets must be installed before
    FORBIDDEN = auto()  # None of the targets may be installed
    OPTIONAL = auto()  # The component adapts to the targets when installed before


class OrderPosition(Enum):
    """Place a component declares for itself relative to other mods."""

    AFTER = "AFTER"  # The component is installed after the mods
    BEFORE = "BEFORE"  # The component is installed before the mods


@dataclass(frozen=True, slots=True)
class ComponentOrder:
    """An installation order a component declares on whole mods in its METADATA.

    The notation is "AFTER = mod1, mod2" or "BEFORE = mod1", clauses being
    separated by ";" or a line break; mods are named by their tp2, as written.

    Attributes:
        position: Place of the component relative to the mods
        mods: tp2 names of the mods, in order of appearance, not normalized
    """

    position: OrderPosition
    mods: tuple[str, ...]

    @classmethod
    def read_metadata(cls, metadata: str) -> tuple[list[ComponentOrder], list[str]]:
        """Read the orders of a METADATA value.

        Returns:
            The orders, and the clauses that are not an order, for the caller to report
        """
        orders: list[ComponentOrder] = []
        ignored: list[str] = []
        for clause in re.split(f"[{re.escape(TP2_METADATA_CLAUSE_SEPARATORS)}]", metadata):
            if not clause.strip():
                continue

            key, separator, value = clause.partition(TP2_METADATA_KEY_SEPARATOR)
            position = OrderPosition.__members__.get(key.strip().upper())
            mods = tuple(
                dict.fromkeys(
                    mod.strip()
                    for mod in value.split(TP2_METADATA_MOD_SEPARATOR)
                    if mod.strip()
                )
            )
            if not separator or position is None or not mods:
                ignored.append(clause.strip())
                continue
            orders.append(cls(position, mods))

        return orders, ignored


class RequirementSource(Enum):
    """Where the TP2 declares a requirement."""

    HEADER = auto()  # REQUIRE_COMPONENT or FORBID_COMPONENT flag
    PREDICATE = auto()  # MOD_IS_INSTALLED in a REQUIRE_PREDICATE
    BODY = auto()  # MOD_IS_INSTALLED in the component code


@dataclass(frozen=True, slots=True)
class ComponentTarget:
    """A component named by a requirement, by its number or by its LABEL.

    Attributes:
        tp2: Normalized tp2 name of the mod
        component: Component number, None when the target is named by its label
        label: LABEL of the component, None when the target is named by its number
    """

    tp2: str
    component: str | None = None
    label: str | None = None

    def __post_init__(self) -> None:
        if (self.component is None) == (self.label is None):
            raise ValueError("A component target needs either a number or a label")
        object.__setattr__(self, "tp2", normalize_tp2_name(self.tp2))

    def with_component(self, component: str) -> ComponentTarget:
        """Return the target named by the number of the component its label designates."""
        return ComponentTarget(tp2=self.tp2, component=component)


@dataclass(frozen=True, slots=True)
class ComponentRequirement:
    """A requirement of a component on alternative targets.

    Attributes:
        kind: What the requirement asks of its targets
        alternatives: Targets of which one is enough to fulfil the requirement
        source: Where the TP2 declares the requirement
        text_ref: Reference to the message translation string ID
        text: Direct message text
        messages: Message in each language of the mod, as (language code, text)
            pairs in order of preference; empty until the translations are read,
            and when the mod declares no LANGUAGE
    """

    kind: RequirementKind
    alternatives: tuple[ComponentTarget, ...]
    source: RequirementSource
    text_ref: str | None = None
    text: str | None = None
    messages: tuple[tuple[str, str], ...] = ()
