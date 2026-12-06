"""Starting over after a closed run: nothing of the previous selection survives."""

from types import SimpleNamespace

from core.ComponentReference import ComponentReference, IndexManager
from core.StateManager import StateManager


def test_workflow_reset_forgets_the_selection_and_its_violations(
    state_manager: StateManager,
) -> None:
    indexes = IndexManager.get_indexes()
    reference = ComponentReference.from_string("demo:0")
    violation = SimpleNamespace(affected_components=[reference])
    indexes.select(reference)
    indexes.add_selection_violation(violation)
    indexes.add_order_violation(violation)

    state_manager.reset_workflow()

    assert not indexes.selection_index
    assert not indexes.selection_violation_index
    assert not indexes.order_violation_index
