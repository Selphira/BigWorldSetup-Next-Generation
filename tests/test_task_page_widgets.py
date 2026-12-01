"""Table cells, keyed table, filter, progress bar and table panel shared by the task pages."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QHeaderView, QLabel, QTableWidget, QTableWidgetItem
import pytest

from core.ArchiveExtractor import ExtractionStatus
from ui.widgets import TaskTablePanel as task_table_panel
from ui.widgets.FilterComboBox import FilterComboBox
from ui.widgets.KeyedTableWidget import KeyedTableWidget
from ui.widgets.TableItems import SortableTableItem
from ui.widgets.TaskProgressBar import TaskProgressBar
from ui.widgets.TaskTablePanel import ColumnSpec, TaskTablePanel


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


def test_filter_list_opens_with_transparent_corners_once_restyled(qtbot) -> None:
    combo = FilterComboBox()
    qtbot.addWidget(combo)
    combo.set_entries([("All", None), ("Error", ExtractionStatus.ERROR)])
    combo.setStyleSheet("QComboBox { background-color: #2a2a2a; }")
    combo.show()

    combo.showPopup()

    popup_palette = combo.view().window().palette()
    assert popup_palette.color(QPalette.ColorRole.Window).alpha() == 0
    assert popup_palette.color(QPalette.ColorRole.Base).alpha() == 0
    combo.hidePopup()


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


# ========================================
# TASK TABLE PANEL
# ========================================

COLUMNS = (
    ColumnSpec("page.backup.col_backup_name", QHeaderView.ResizeMode.Stretch),
    ColumnSpec("page.backup.col_status", QHeaderView.ResizeMode.Fixed, 120),
)


@pytest.fixture
def language(monkeypatch) -> dict[str, str]:
    """Texts of the panel, by key, changed by the test to switch language."""
    texts: dict[str, str] = {}
    monkeypatch.setattr(task_table_panel, "tr", lambda key: texts.get(key, key))
    return texts


def test_panel_sets_up_the_columns_of_the_table(qtbot, language) -> None:
    table = QTableWidget()
    panel = TaskTablePanel(table, "page.backup.title", COLUMNS)
    qtbot.addWidget(panel)
    header = table.horizontalHeader()

    assert table.columnCount() == 2
    assert header.sectionResizeMode(0) == QHeaderView.ResizeMode.Stretch
    assert header.sectionResizeMode(1) == QHeaderView.ResizeMode.Fixed
    assert table.columnWidth(1) == 120
    assert panel.filter is None
    assert isinstance(panel.progress, TaskProgressBar)


def test_panel_texts_follow_the_language(qtbot, language) -> None:
    table = QTableWidget()
    panel = TaskTablePanel(
        table, "page.backup.title", COLUMNS, filter_label_key="page.backup.filter_label"
    )
    qtbot.addWidget(panel)

    language.update(
        {
            "page.backup.title": "Sauvegardes",
            "page.backup.filter_label": "Jeu :",
            "page.backup.col_backup_name": "Nom",
            "page.backup.col_status": "État",
        }
    )
    panel.retranslate()

    texts = {label.text() for label in panel.findChildren(QLabel)}
    assert {"Sauvegardes", "Jeu :"} <= texts
    assert [table.horizontalHeaderItem(column).text() for column in range(2)] == ["Nom", "État"]


def test_hidden_filter_takes_its_label_along(qtbot, language) -> None:
    panel = TaskTablePanel(
        QTableWidget(), "page.backup.title", filter_label_key="page.backup.filter_label"
    )
    qtbot.addWidget(panel)

    panel.set_filter_visible(False)

    hidden = [label for label in panel.findChildren(QLabel) if label.isHidden()]
    assert [label.text() for label in hidden] == ["page.backup.filter_label"]
    assert panel.filter.isHidden()


def test_widget_added_above_the_table_sits_between_header_and_table(qtbot, language) -> None:
    table = QTableWidget()
    panel = TaskTablePanel(table, "page.backup.title", with_progress=False)
    qtbot.addWidget(panel)
    warning = QLabel("warning")

    panel.add_above_table(warning)
    panel.show()

    assert panel.progress is None
    assert warning.geometry().bottom() < table.geometry().top()


def test_sequential_jobs_report_a_failure_and_stop_between_two_jobs_on_cancel() -> None:
    from ui.workers.SequentialJobWorker import SequentialJobWorker

    class Worker(SequentialJobWorker[int, int]):
        def _run_job(self, job: int) -> int:
            if job == 0:
                raise ValueError("broken archive")
            if job == 2:
                self.cancel()
            return job * 10

    worker = Worker({"a": 0, "b": 2, "c": 3})
    events: list[tuple] = []
    worker.job_started.connect(lambda key, job: events.append(("started", key)))
    worker.job_completed.connect(lambda key, result: events.append(("completed", key, result)))
    worker.job_failed.connect(lambda key, error: events.append(("failed", key, error)))
    worker.all_completed.connect(lambda: events.append(("all",)))

    worker.run()

    assert events == [
        ("started", "a"),
        ("failed", "a", "broken archive"),
        ("started", "b"),
        ("completed", "b", 20),
        ("all",),
    ]
