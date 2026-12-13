"""Order violations of the selected components, shown as expandable cards."""

from __future__ import annotations

import html
import logging

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from core.ComponentReference import ComponentReference
from core.ModManager import ModManager
from core.OrderConflict import OrderConflict, group_order_conflicts
from core.OrderPlacement import OrderPlacement
from core.OrderSelection import SelectionMove
from core.RuleManager import RuleManager
from core.TranslationManager import tr
from ui.ButtonIcons import button_icon
from ui.ColorHelpers import blend
from ui.pages.install_order.ViolationTexts import ViolationTexts
from ui.Stylesheet import (
    BUTTON_ICON_MOVE_AFTER,
    BUTTON_ICON_MOVE_BEFORE,
    COLOR_ACCENT_FOCUS,
    COLOR_BLEND_BROAD_RULE_TEXT,
    COLOR_ERROR,
    COLOR_TEXT_DISABLED,
    COLOR_TEXT_UNSELECTED,
    COLOR_WARNING,
    SPACING_SMALL,
    SPACING_TINY,
)

# Violation cards: expanded at once when the selection has at most this many
ORDER_VIOLATION_AUTO_EXPAND_LIMIT = 2
ORDER_VIOLATION_PANEL_MIN_HEIGHT = 120


logger = logging.getLogger(__name__)


class OrderViolationPanel(QWidget):
    """Panel showing order violations for selected components.

    Each conflict is a card: a summary line, expanded on demand into the full message,
    the components to install before or after with their position, a quick fix and an
    ignore button. The panel hides itself when the selection has no violation.

    Signals:
        jumpRequested(ComponentReference): Show a component of the order
        fixRequested(ComponentReference, SelectionMove, ComponentReference): Move a
            component before or after another one
        ignoreToggled(ComponentReference, Rule, bool): Ignore or restore a rule
    """

    jumpRequested = Signal(object)
    fixRequested = Signal(object, object, object)
    ignoreToggled = Signal(object, object, bool)

    def __init__(self, mod_manager: ModManager, rule_manager: RuleManager, parent=None):
        super().__init__(parent)
        self._mod_manager = mod_manager
        self._rule_manager = rule_manager
        self._texts = ViolationTexts(mod_manager)
        self._current_references: list[ComponentReference] = []
        self._current_order: list[ComponentReference] = []
        self._ignored_violations: dict[ComponentReference, set[int]] = {}
        # Cards the user expanded or collapsed, kept while the selection is the same
        self._expanded: dict[tuple[int, ComponentReference], bool] = {}

        self._lbl_title: QLabel | None = None
        self._lbl_ref: QLabel | None = None
        self._cards_layout: QVBoxLayout | None = None

        self._create_widgets()

    def _create_widgets(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING_SMALL)

        self._lbl_title = QLabel()
        self._lbl_title.setObjectName("section-title")
        layout.addWidget(self._lbl_title)

        self._lbl_ref = QLabel()
        self._lbl_ref.setWordWrap(True)
        layout.addWidget(self._lbl_ref)

        cards = QWidget()
        self._cards_layout = QVBoxLayout(cards)
        self._cards_layout.setContentsMargins(0, 0, 0, 0)
        self._cards_layout.setSpacing(SPACING_SMALL)
        self._cards_layout.addStretch()

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(cards)
        layout.addWidget(scroll, stretch=1)

        self.setMinimumHeight(ORDER_VIOLATION_PANEL_MIN_HEIGHT)
        self.hide()
        self.retranslate_ui()

    # ========================================
    # Public API
    # ========================================

    def update_for_references(
        self,
        references: list[ComponentReference],
        current_order: list[ComponentReference] | None = None,
        ignored_violations: dict[ComponentReference, set[int]] | None = None,
    ) -> None:
        """Show the order violations of the selected components.

        Args:
            references: Selected components, pauses excluded
            current_order: Rows of the ordered table, pauses included, so that the
                positions shown match the rows
            ignored_violations: Rule ids ignored per reference
        """
        if references != self._current_references:
            self._expanded.clear()
        self._current_references = references
        self._current_order = current_order or []
        self._ignored_violations = ignored_violations or {}

        # Ignored conflicts stay listed, dimmed, so that they can be restored here
        conflicts = group_order_conflicts(
            references, self._rule_manager.get_order_violations, {}
        )
        self._clear_cards()
        if not conflicts:
            self.hide()
            return

        if len(references) == 1:
            self._lbl_ref.setText(self._describe(references[0]))
        else:
            self._lbl_ref.setText(
                tr("page.order.violation.multiple_selected", count=len(references))
            )

        placement = OrderPlacement(self._current_order)
        expand_by_default = len(conflicts) <= ORDER_VIOLATION_AUTO_EXPAND_LIMIT
        show_reference = len(references) > 1
        for conflict in conflicts:
            card = self._create_card(conflict, placement, expand_by_default, show_reference)
            self._cards_layout.insertWidget(self._cards_layout.count() - 1, card)

        self.show()

    def retranslate_ui(self) -> None:
        """Update texts after language change."""
        self._lbl_title.setText(tr("page.order.violation_title"))
        if self._current_references:
            self.update_for_references(
                self._current_references, self._current_order, self._ignored_violations
            )

    # ========================================
    # Cards
    # ========================================

    def _create_card(
        self,
        conflict: OrderConflict,
        placement: OrderPlacement,
        expand_by_default: bool,
        show_reference: bool,
    ) -> QFrame:
        """Build the card of one conflict: summary line, then expandable details."""
        violation = conflict.violation
        reference = conflict.reference
        ignored = id(violation.rule) in self._ignored_violations.get(reference, set())
        key = (id(violation.rule), reference)
        expanded = self._expanded.get(key, expand_by_default and not ignored)

        card = QFrame()
        card.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(SPACING_SMALL, SPACING_SMALL, SPACING_SMALL, SPACING_SMALL)
        layout.setSpacing(SPACING_TINY)

        # Added to the card before being hidden or shown: a widget without a parent
        # would briefly show up as a window of its own
        details = self._create_details(conflict, placement)

        header = QHBoxLayout()
        header.setSpacing(SPACING_SMALL)

        toggle = QToolButton()
        toggle.setAutoRaise(True)
        toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        toggle.setToolTip(tr("page.order.violation.details_tooltip"))
        toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)

        def on_toggle() -> None:
            visible = not details.isVisible()
            details.setVisible(visible)
            toggle.setArrowType(Qt.ArrowType.DownArrow if visible else Qt.ArrowType.RightArrow)
            self._expanded[key] = visible

        toggle.clicked.connect(on_toggle)
        header.addWidget(toggle)

        summary = QLabel(self._summary_text(conflict, show_reference, ignored))
        summary.setTextFormat(Qt.TextFormat.RichText)
        summary.setWordWrap(True)
        summary.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        summary.setStyleSheet(f"color: {self._color(conflict, ignored).name()};")
        header.addWidget(summary, stretch=1)

        btn_ignore = QToolButton()
        btn_ignore.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ignore.setText(
            tr("page.order.violation.restore" if ignored else "page.order.violation.ignore")
        )
        btn_ignore.clicked.connect(
            lambda: self.ignoreToggled.emit(reference, violation.rule, not ignored)
        )
        header.addWidget(btn_ignore, alignment=Qt.AlignmentFlag.AlignTop)

        layout.addLayout(header)
        layout.addWidget(details)
        details.setVisible(expanded)
        return card

    def _create_details(self, conflict: OrderConflict, placement: OrderPlacement) -> QWidget:
        """Components with their position, the notes of the rule, and the quick fixes."""
        details = QWidget()
        layout = QVBoxLayout(details)
        layout.setContentsMargins(SPACING_SMALL, 0, 0, 0)
        layout.setSpacing(SPACING_TINY)

        for label_key, refs in (
            ("page.order.violation.must_follow", conflict.earlier),
            ("page.order.violation.must_precede", conflict.later),
        ):
            if refs:
                layout.addWidget(self._create_reference_list(label_key, refs, placement))

        notes = (
            [conflict.violation.rule.description] if conflict.violation.rule.description else []
        )
        if conflict.violation.is_broad_rule():
            notes.append(tr("page.order.violation.broad_rule_tooltip"))
        if notes:
            note = QLabel("\n".join(notes))
            note.setWordWrap(True)
            note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            note.setStyleSheet(f"color: {COLOR_TEXT_UNSELECTED}; font-style: italic;")
            layout.addWidget(note)

        fixes = QHBoxLayout()
        fixes.setSpacing(SPACING_SMALL)
        for move, target in (
            (SelectionMove.AFTER, placement.last_of(conflict.earlier)),
            (SelectionMove.BEFORE, placement.first_of(conflict.later)),
        ):
            if target is not None and target != conflict.reference:
                fixes.addWidget(self._create_fix_button(conflict.reference, move, target))
        fixes.addStretch()
        layout.addLayout(fixes)

        return details

    def _create_reference_list(
        self, label_key: str, references: list[ComponentReference], placement: OrderPlacement
    ) -> QLabel:
        """Components a conflict names, each one a link selecting it in the order."""
        lines = []
        for index, reference in enumerate(references):
            positions = placement.positions_of(reference)
            if positions:
                where = tr(
                    "page.order.violation.position",
                    position=", ".join(str(position + 1) for position in positions),
                )
                name = (
                    f'<a href="{index}" style="color: {COLOR_ACCENT_FOCUS};">'
                    f"{html.escape(self._describe(reference))}</a>"
                )
            else:
                where = tr("page.order.violation.not_placed")
                name = html.escape(self._describe(reference))
            lines.append(f"• {name} <i>({html.escape(where)})</i>")

        label = QLabel(f"<b>{html.escape(tr(label_key))}</b><br>" + "<br>".join(lines))
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setWordWrap(True)
        label.linkActivated.connect(lambda href: self.jumpRequested.emit(references[int(href)]))
        return label

    def _create_fix_button(
        self, reference: ComponentReference, move: SelectionMove, target: ComponentReference
    ) -> QPushButton:
        after = move == SelectionMove.AFTER
        button = QPushButton(
            button_icon(BUTTON_ICON_MOVE_AFTER if after else BUTTON_ICON_MOVE_BEFORE),
            tr(
                "page.order.violation.fix_after" if after else "page.order.violation.fix_before"
            ),
        )
        button.setToolTip(
            tr(
                "page.order.violation.fix_after_tooltip"
                if after
                else "page.order.violation.fix_before_tooltip",
                name=self._describe(target),
            )
        )
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda: self.fixRequested.emit(reference, move, target))
        return button

    # ========================================
    # Helpers
    # ========================================

    def _summary_text(
        self, conflict: OrderConflict, show_reference: bool, ignored: bool
    ) -> str:
        """Summary of the conflict, with its component when several are selected."""
        text = self._texts.summary(conflict)
        if show_reference:
            text = f"<b>{html.escape(self._describe(conflict.reference))}</b><br>{text}"
        if ignored:
            text += f" <i>{html.escape(tr('page.order.violation.ignored'))}</i>"
        return text

    def _describe(self, reference: ComponentReference) -> str:
        return self._texts.describe(reference)

    @staticmethod
    def _color(conflict: OrderConflict, ignored: bool) -> QColor:
        """Severity color, grayed for a rule on a whole mod, dimmed once ignored."""
        if ignored:
            return QColor(COLOR_TEXT_DISABLED)
        violation = conflict.violation
        color = QColor(COLOR_ERROR if violation.is_error else COLOR_WARNING)
        return blend(color, COLOR_BLEND_BROAD_RULE_TEXT) if violation.is_broad_rule() else color

    def _clear_cards(self) -> None:
        while self._cards_layout.count() > 1:
            item = self._cards_layout.takeAt(0)
            if widget := item.widget():
                # Detached at once: a card may be rebuilt from one of its own buttons
                widget.setParent(None)
                widget.deleteLater()
