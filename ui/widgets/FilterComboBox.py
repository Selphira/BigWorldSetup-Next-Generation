from collections.abc import Iterable

from ui.widgets.RoundedComboBox import RoundedComboBox


class FilterComboBox(RoundedComboBox):
    """Combo box of table filters whose entries are rebuilt without losing the choice."""

    def set_entries(self, entries: Iterable[tuple[str, object]]) -> None:
        """Replace the entries (label, data), keeping the current one when still offered.

        No change is signalled: the caller refreshes its table itself.
        """
        current = self.currentData()

        self.blockSignals(True)
        self.clear()
        for label, data in entries:
            self.addItem(label, data)

        # Compared in Python: findData() does not match enum members reliably
        for index in range(self.count()):
            if self.itemData(index) == current:
                self.setCurrentIndex(index)
                break
        self.blockSignals(False)
