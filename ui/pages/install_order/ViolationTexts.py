"""Texts describing order conflicts, shared by the violation panel and the table tooltips."""

from __future__ import annotations

import html

from core.ComponentReference import ComponentReference
from core.ModManager import ModManager
from core.OrderConflict import OrderConflict
from core.OrderPlacement import OrderPlacement
from core.TranslationManager import tr
from ui.ReferenceLabels import component_label, mod_label
from ui.Stylesheet import ICON_ERROR, ICON_WARNING

# Names listed in the one-line summary of a conflict before "and N more"
SUMMARY_NAME_COUNT = 1
# Components listed in the compact summary of a table tooltip before "and N more"
COMPACT_TARGET_COUNT = 3


class ViolationTexts:
    """Readable names of components and one-line summaries of order conflicts."""

    def __init__(self, mod_manager: ModManager) -> None:
        self._mod_manager = mod_manager

    def describe(self, reference: ComponentReference) -> str:
        """Readable name of a mod or a component, with its identifiers."""
        mod = self._mod_manager.get_mod_by_id(reference.mod_id)
        if mod is None:
            return str(reference)
        name = mod_label(mod.id, mod)
        if reference.is_mod():
            return name
        component = mod.get_component(reference.comp_key)
        component_name = component_label(
            reference.comp_key, component.get_name() if component else ""
        )
        return f"{name} — {component_name}".rstrip()

    def summary(self, conflict: OrderConflict) -> str:
        """Rich text line: severity, rule type, and the components to install before or after."""
        violation = conflict.violation
        icon = ICON_ERROR if violation.is_error else ICON_WARNING
        rule_type = tr(f"page.selection.violation.type_{violation.rule.rule_type.value}")

        parts = []
        if conflict.earlier:
            parts.append(
                tr("page.order.violation.summary_after", targets=self._names(conflict.earlier))
            )
        if conflict.later:
            parts.append(
                tr("page.order.violation.summary_before", targets=self._names(conflict.later))
            )

        text = tr(
            "page.order.violation.summary",
            icon=icon,
            type=f"<b>{html.escape(rule_type)}</b>",
            details=html.escape(" ; ".join(parts)),
        )
        return f"<i>{text}</i>" if violation.is_broad_rule() else text

    @staticmethod
    def compact_summary(conflict: OrderConflict, placement: OrderPlacement) -> str:
        """Plain line for a tooltip: rule type, then identifiers with their row.

        For a whole mod, the row that matters is given: its last one when the component
        goes after it, its first one when the component goes before it.
        """
        rule_type = tr(
            f"page.selection.violation.type_{conflict.violation.rule.rule_type.value}"
        )
        parts = []
        if conflict.earlier:
            targets = ViolationTexts._located(conflict.earlier, placement, last=True)
            parts.append(tr("page.order.violation.summary_after", targets=targets))
        if conflict.later:
            targets = ViolationTexts._located(conflict.later, placement, last=False)
            parts.append(tr("page.order.violation.summary_before", targets=targets))
        return tr("page.order.violation.compact", type=rule_type, details=" ; ".join(parts))

    @staticmethod
    def _located(
        references: list[ComponentReference], placement: OrderPlacement, last: bool
    ) -> str:
        """Identifiers with their row, the first ones only."""
        located = []
        for reference in references[:COMPACT_TARGET_COUNT]:
            name = reference.mod_id if reference.is_mod() else str(reference)
            positions = placement.positions_of(reference)
            if positions:
                row = max(positions) if last else min(positions)
                where = tr("page.order.violation.position", position=row + 1)
            else:
                where = tr("page.order.violation.not_placed")
            located.append(f"{name} ({where})")

        text = ", ".join(located)
        if len(references) > COMPACT_TARGET_COUNT:
            text = tr(
                "page.order.violation.and_more",
                names=text,
                count=len(references) - COMPACT_TARGET_COUNT,
            )
        return text

    def _names(self, references: list[ComponentReference]) -> str:
        names = [self.describe(reference) for reference in references]
        if len(names) <= SUMMARY_NAME_COUNT:
            return ", ".join(names)
        return tr(
            "page.order.violation.and_more",
            names=", ".join(names[:SUMMARY_NAME_COUNT]),
            count=len(names) - SUMMARY_NAME_COUNT,
        )
