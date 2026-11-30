"""Table cells, keyed table, filter and progress bar shared by the task pages."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QTableWidget, QTableWidgetItem

from core.ArchiveExtractor import ExtractionStatus
from ui.widgets.FilterComboBox import FilterComboBox
from ui.widgets.KeyedTableWidget import KeyedTableWidget
from ui.widgets.TableItems import SortableTableItem
from ui.widgets.TaskProgressBar import TaskProgressBar


def test_ranks_sort_as_numbers_not_as_text(qtbot) -> None:
    table = QTableWidget(0, 1)
    qtbot.addWidget(table)
    for row, rank in enumerate((10, 9, 100)):
        table.insertRow(row)
        table.setItem(row, 0, SortableTableItem.rank(rank))

    table.sortItems(0, Qt.SortOrder.AscendingOrder)

    assert [table.item(row, 0).text() for row in range(3)] == ["9", "10", "100"]


def test_unknown_size_shows_a_dash_and_sorts_first(qtbot) -> None:
    table = QTableWidget(0, 1)
    qtbot.addWidget(table)
    for row, size in enumerate((2048, None, 1024)):
        table.insertRow(row)
        table.setItem(row, 0, SortableTableItem.size(size))

    table.sortItems(0, Qt.SortOrder.AscendingOrder)

    assert table.item(0, 0).text() == "—"
    assert table.item(1, 0).text() != "—"


def test_filter_keeps_the_chosen_entry_when_retranslated(qtbot) -> None:
    combo = FilterComboBox()
    qtbot.addWidget(combo)
    combo.set_entries([("All", None), ("Error", ExtractionStatus.ERROR)])
    combo.setCurrentIndex(1)

    with qtbot.assertNotEmitted(combo.currentIndexChanged):
        combo.set_entries([("Tout", None), ("Erreur", ExtractionStatus.ERROR)])

    assert combo.currentData() == ExtractionStatus.ERROR
    assert combo.currentText() == "Erreur"


def test_filter_falls_back_to_the_first_entry_when_the_choice_disappears(qtbot) -> None:
    combo = FilterComboBox()
    qtbot.addWidget(combo)
    combo.set_entries([("All", None), ("BG2EE", "BG2EE")])
    combo.setCurrentIndex(1)

    combo.set_entries([("All", None), ("EET", "EET")])

    assert combo.currentIndex() == 0


def test_progress_counts_jobs_added_during_a_run(qtbot) -> None:
    bar = TaskProgressBar()
    qtbot.addWidget(bar)

    bar.start(2, "Downloading %p%")
    bar.advance()
    bar.extend(2)

    assert (bar.value(), bar.maximum(), bar.format()) == (1, 4, "Downloading %p%")

    bar.reset_idle()
    assert bar.format() == "%p%"


def test_progress_ratio_shows_the_percentage_in_its_message(qtbot) -> None:
    bar = TaskProgressBar()
    qtbot.addWidget(bar)
    bar.start_percent()

    bar.show_ratio("Copying", 1, 3)
    assert (bar.value(), bar.format()) == (33, "Copying (33%)")

    bar.show_ratio("Counting files", 0, 0)
    assert (bar.value(), bar.format()) == (33, "Counting files")


def keyed_table(qtbot, names: dict[str, str]) -> KeyedTableWidget:
    """Table of two columns: a rank, then the name identifying the row."""
    table = KeyedTableWidget(key_column=1)
    table.setColumnCount(2)
    qtbot.addWidget(table)
    table.setSortingEnabled(False)
    for row, (key, name) in enumerate(names.items()):
        table.insertRow(row)
        table.setItem(row, 0, SortableTableItem.rank(row + 1))
        table.set_key_item(row, key, QTableWidgetItem(name))
    table.setSortingEnabled(True)
    return table


def test_keyed_rows_are_found_after_a_sort(qtbot) -> None:
    table = keyed_table(qtbot, {"zeta": "Zeta", "alpha": "Alpha", "mid": "Mid"})

    table.sortItems(1, Qt.SortOrder.AscendingOrder)

    assert [table.key_at(row) for row in range(3)] == ["alpha", "mid", "zeta"]
    assert table.row_of("zeta") == 2
    assert table.item_of("zeta", 0).text() == "1"
    assert table.key_at_pos(table.visualItemRect(table.item(1, 0)).center()) == "mid"


def test_cleared_keys_are_no_longer_found(qtbot) -> None:
    table = keyed_table(qtbot, {"zeta": "Zeta"})

    table.clear_rows()

    assert table.rowCount() == 0
    assert table.row_of("zeta") is None
    assert table.item_of("zeta", 0) is None
    table.scroll_to("zeta")
