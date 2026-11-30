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
from ui.ReferenceLabels import component_label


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

    def label(self) -> str:
        """Text of a mod or component row from its current catalogue objects.

        The current text is kept when the row no longer has its mod or component.
        """
        mod = self.data(ROLE_MOD)
        if self._reference.is_mod():
            return mod.local_name if mod is not None else self.text()

        component = self.data(ROLE_COMPONENT)
        if component is None:
            return self.text()

        # The reference, not the component type, tells the choice group apart:
        # a resolved MUC option inherits the MUC type of its parent.
        reference = self._reference
        if reference.is_muc():
            return mod.get_component_text(component.key)

        prompt = self.data(ROLE_PROMPT_KEY)
        if reference.is_sub():
            if not prompt:
                return self.text()
            key = f"{component.key}.{prompt.key}"
            return component_label(key, component.get_prompt_text(prompt.key))

        if reference.is_sub_option():
            option_key = self.data(ROLE_OPTION_KEY)
            if not prompt or not option_key:
                return self.text()
            key = f"{component.key}.{prompt.key}.{option_key}"
            text = component.get_prompt_option_text(prompt.key, option_key)
            return component_label(key, text)

        return component_label(component.key, mod.get_component_text(component.key))

    # ========================================
    # Factory Methods
    # ========================================

    @classmethod
    def create_mod(cls, mod) -> TreeItem:
        """Create mod item, whose check state reflects its components."""
        item = cls(reference=ComponentReference.for_mod(mod.id), text=mod.local_name, mod=mod)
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
