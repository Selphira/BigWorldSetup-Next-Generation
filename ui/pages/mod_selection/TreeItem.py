from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItem

from constants import (
    ROLE_COMPONENT,
    ROLE_MOD,
    ROLE_OPTION_KEY,
    ROLE_PROMPT_KEY,
)
from core.ComponentReference import ComponentReference


class TreeItem(QStandardItem):
    """Unified tree item for all types."""

    def __init__(
        self,
        reference: ComponentReference,
        text: str = "",
        mod=None,
        component=None,
        prompt=None,
        option_key: str = None,
    ):
        super().__init__(text)

        self._reference = reference

        self.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsUserCheckable
        )
        self.setCheckState(Qt.CheckState.Unchecked)

        self.setData(mod, ROLE_MOD)
        self.setData(component, ROLE_COMPONENT)
        self.setData(prompt, ROLE_PROMPT_KEY)
        self.setData(option_key, ROLE_OPTION_KEY)

    @property
    def reference(self) -> ComponentReference:
        """Get item reference."""
        return self._reference

    # ========================================
    # Factory Methods
    # ========================================

    @classmethod
    def create_mod(cls, mod) -> TreeItem:
        """Create mod item, whose check state reflects its components."""
        item = cls(reference=ComponentReference.for_mod(mod.id), text=mod.name, mod=mod)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsAutoTristate)
        return item

    @classmethod
    def create_component(cls, mod, component) -> TreeItem:
        """Create standard/MUC/SUB component item."""
        reference = ComponentReference.for_component(mod.id, component.key)
        return cls(reference=reference, mod=mod, component=component)

    @classmethod
    def create_muc_option(cls, mod, component, option_key: str) -> TreeItem:
        """Create MUC option item."""
        reference = ComponentReference.for_component(mod.id, option_key)
        return cls(reference=reference, mod=mod, component=component, option_key=option_key)

    @classmethod
    def create_sub_prompt(cls, mod, component, prompt) -> TreeItem:
        """Create SUB prompt item."""
        reference = ComponentReference.from_string(f"{mod.id}:{component.key}.{prompt.key}")
        return cls(reference=reference, mod=mod, component=component, prompt=prompt)

    @classmethod
    def create_sub_option(cls, mod, component, prompt, option_key: str) -> TreeItem:
        """Create SUB prompt option item."""
        reference = ComponentReference.from_string(
            f"{mod.id}:{component.key}.{prompt.key}.{option_key}"
        )
        return cls(
            reference=reference,
            mod=mod,
            component=component,
            prompt=prompt,
            option_key=option_key,
        )
