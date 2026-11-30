"""Readable names of mods and components shown in the lists and messages."""

from core.Mod import Mod


def mod_label(mod_id: str, mod: Mod | None) -> str:
    """Name of a mod after its identifier, the identifier twice for an unknown mod."""
    return f"[{mod_id}] {mod.local_name if mod else mod_id}"


def component_label(key: str, text: str) -> str:
    """Text of a component, a SUB prompt or an option after its key."""
    return f"[{key}] {text}"
