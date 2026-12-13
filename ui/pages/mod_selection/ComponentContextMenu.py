from collections.abc import Callable
import logging

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QMessageBox

from core.ComponentReference import ComponentReference, IndexManager
from core.Mod import Component, Mod, SubComponent
from core.Rules import (
    DependencyRule,
    IncompatibilityRule,
    OptionalDependencyRule,
    RuleViolation,
)
from core.SelectionFixes import SelectionFix, SelectionFixes
from core.TranslationManager import tr
from core.Url import mod_links
from core.ValidationOrchestrator import (
    ResolutionCancelled,
    ResolutionProposal,
    ValidationOrchestrator,
)
from ui.pages.mod_selection.ResolutionPreviewDialog import ResolutionPreviewDialog
from ui.pages.mod_selection.ResolutionSearchDialog import ResolutionSearchDialog
from ui.pages.mod_selection.SelectionController import SelectionController
from ui.pages.mod_selection.TreeItem import TreeItem

logger = logging.getLogger(__name__)

KEEP_KEY = "page.selection.violation.keep_this_component"


class ComponentContextMenu:
    """Builder for component context menus."""

    def __init__(self, controller: SelectionController, orchestrator: ValidationOrchestrator):
        self._orchestrator = orchestrator
        self._controller = controller
        self._indexes = IndexManager.get_indexes()
        self._fixes = SelectionFixes(self._indexes)

    # ========================================
    # Public API
    # ========================================

    def show_menu(self, item: TreeItem, position, specific_violation=None) -> None:
        """Show context menu for an item.

        Args:
            item: Tree item to show menu for
            position: Global position for menu
            specific_violation: Optional specific violation to focus on.
                              If provided, only actions for this violation are shown.
        """
        reference = item.reference
        violations = (
            [specific_violation] if specific_violation else self._fixes.violations_of(reference)
        )

        # Allow menu without violations for mod rows
        if not violations and not reference.is_mod():
            return

        menu = QMenu()
        is_optional = specific_violation is not None and isinstance(
            specific_violation.rule, OptionalDependencyRule
        )
        if not reference.is_mod() and not is_optional and self._indexes.is_selected(reference):
            self._add_action(menu, KEEP_KEY, lambda: self._resolve_keep_component(reference))

        # Build menu based on context
        if specific_violation:
            self._build_violation_menu(menu, reference, specific_violation)
        elif reference.is_mod():
            self._build_mod_menu(menu, reference)
        else:  # Standard, MUC or SUB component
            self._build_component_menu(menu, reference, violations)

        if not menu.isEmpty():
            menu.exec(position)

    # ========================================
    # Menu Builders by Type
    # ========================================

    def _build_mod_menu(self, menu: QMenu, reference: ComponentReference) -> None:
        components = self._fixes.selected_descendants(reference)
        violations = self._fixes.violations_under(components)

        mod = self._indexes.resolve(reference)
        if isinstance(mod, Mod):
            self._add_links_submenu(menu, mod)

        if not violations:
            return

        self._add_unselect_action(
            menu, reference, "page.selection.violation.unselect_this_mod_components"
        )
        self._add_requirements(menu, violations)
        self._add_dependents(menu, violations)
        self._add_unselect_fixes(menu, self._fixes.mod_conflicts(components, violations))

    def _build_component_menu(
        self, menu: QMenu, reference: ComponentReference, violations: list[RuleViolation]
    ) -> None:
        """Menu of a standard, MUC or SUB component."""
        if not violations:
            return

        if self._indexes.is_selected(reference):
            self._add_unselect_action(menu, reference)
            self._add_requirements(menu, violations)
            self._add_unselect_fixes(menu, self._fixes.conflicts_of(reference, violations))
        else:
            self._add_select_action(menu, reference)
            menu.addSeparator()
            self._add_dependents(menu, violations)

    def _build_violation_menu(
        self, menu: QMenu, reference: ComponentReference, violation: RuleViolation
    ) -> None:
        if isinstance(violation.rule, OptionalDependencyRule):
            if not self._indexes.is_selected(reference):
                self._add_select_action(menu, reference)
            self._add_requirements(menu, [violation])

        elif isinstance(violation.rule, DependencyRule):
            if self._indexes.is_selected(reference):
                self._add_requirements(menu, [violation])
                menu.addSeparator()
                self._add_unselect_action(menu, reference)
            else:
                self._add_select_action(menu, reference)
                menu.addSeparator()
                self._add_dependents(menu, [violation])

        elif isinstance(violation.rule, IncompatibilityRule):
            self._add_unselect_fixes(menu, self._fixes.conflicts_of(reference, [violation]))
            menu.addSeparator()
            self._add_unselect_action(menu, reference)

        if violation.rule.source_url:
            menu.addSeparator()
            self._add_action(
                menu,
                "page.selection.violation.show_source",
                lambda: QDesktopServices.openUrl(QUrl(violation.rule.source_url)),
            )

    # ========================================
    # Sections
    # ========================================

    def _add_requirements(self, menu: QMenu, violations: list[RuleViolation]) -> None:
        self._add_fixes(
            menu,
            self._fixes.missing_requirements(violations),
            "page.selection.violation.select_component",
            self._controller.select,
        )

    def _add_dependents(self, menu: QMenu, violations: list[RuleViolation]) -> None:
        for fixes in self._fixes.dependents(violations):
            self._add_unselect_fixes(menu, fixes)

    def _add_unselect_fixes(self, menu: QMenu, fixes: list[SelectionFix]) -> None:
        self._add_fixes(
            menu,
            fixes,
            "page.selection.violation.unselect_component",
            self._controller.unselect,
        )

    @staticmethod
    def _add_fixes(
        menu: QMenu,
        fixes: list[SelectionFix],
        text_key: str,
        callback: Callable[[ComponentReference], object],
    ) -> None:
        """Add one action per fix after a separator; a mod is always named as one to unselect."""
        if not fixes:
            return

        menu.addSeparator()
        for reference, target in fixes:
            if isinstance(target, Mod):
                text = tr("page.selection.violation.unselect_mod", mod=target.local_name)
            else:
                text = tr(
                    text_key,
                    mod=target.mod.local_name,
                    comp_key=target.key,
                    component=target.text,
                )
            menu.addAction(text).triggered.connect(lambda _, ref=reference: callback(ref))

    def _add_select_action(self, menu: QMenu, reference: ComponentReference) -> None:
        self._add_action(
            menu,
            "page.selection.violation.select_this_component",
            lambda: self._controller.select(reference),
        )

    def _add_unselect_action(
        self,
        menu: QMenu,
        reference: ComponentReference,
        text_key: str = "page.selection.violation.unselect_this_component",
    ) -> None:
        self._add_action(menu, text_key, lambda: self._controller.unselect(reference))

    @staticmethod
    def _add_action(menu: QMenu, text_key: str, slot: Callable[[], object]) -> None:
        menu.addAction(tr(text_key)).triggered.connect(slot)

    @staticmethod
    def _add_links_submenu(menu: QMenu, mod: Mod) -> None:
        """Add a 'Go to' submenu with the mod links, when it has any."""
        links = mod_links(mod)
        if not links:
            return

        goto_menu = menu.addMenu(tr("page.selection.go_to"))
        for link in links:
            action = goto_menu.addAction(link.label)
            action.triggered.connect(
                lambda _, url=link.url: QDesktopServices.openUrl(QUrl(url))
            )

    # ========================================
    # Resolution Actions
    # ========================================

    def _resolve_keep_component(self, reference: ComponentReference) -> None:
        title = tr(KEEP_KEY)
        try:
            proposal = self._search_resolution(reference)
        except ResolutionCancelled:
            return
        if proposal is None:
            QMessageBox.information(None, title, tr("page.selection.no_resolution"))
            return
        changes = []
        for added, references in (
            (False, proposal.original - proposal.selection),
            (True, proposal.selection - proposal.original),
        ):
            labels = sorted(
                (
                    self._change_names(ref)
                    for ref in references
                    if ref.is_component() or ref.is_sub_option()
                ),
                key=lambda names: (names[0].casefold(), names[1].casefold()),
            )
            changes.extend((mod, component, added) for mod, component in labels)
        if not changes:
            return
        _, component_name = self._change_names(reference)
        dialog = ResolutionPreviewDialog(changes, component_name, QApplication.activeWindow())
        if (
            dialog.exec() == QDialog.DialogCode.Accepted
            and not self._orchestrator.apply_resolution(proposal)
        ):
            QMessageBox.information(
                dialog.parentWidget(), title, tr("page.selection.no_resolution")
            )
        dialog.deleteLater()

    def _search_resolution(self, reference: ComponentReference) -> ResolutionProposal | None:
        """Search off the interface thread, on a snapshot taken now.

        Raises:
            ResolutionCancelled: the user cancelled the search.
        """
        request = self._orchestrator.prepare_resolution(reference)
        if request is None:
            return None
        search = ResolutionSearchDialog(self._orchestrator, request)
        try:
            return search.search()
        finally:
            search.deleteLater()

    def _change_names(self, reference: ComponentReference) -> tuple[str, str]:
        component = self._indexes.resolve(reference.get_base_component_reference())
        mod = (
            component.mod
            if isinstance(component, Component)
            else self._indexes.resolve(ComponentReference.for_mod(reference.mod_id))
        )
        mod_name = (
            mod.local_name if isinstance(mod, Mod) and mod.local_name else reference.mod_id
        )
        name = component.get_name() if isinstance(component, Component) else ""
        path = [
            name
            or tr("page.selection.unnamed_component", key=reference.get_base_component_key()),
        ]
        if reference.is_sub_option():
            _, question, answer = reference.comp_key.split(".")
            if isinstance(component, SubComponent):
                prompt = component.get_prompt_text(question)
                if prompt:
                    path.append(prompt)
                answer = component.get_prompt_option_text(question, answer) or answer
            path.append(answer)
        return mod_name, " > ".join(path)
