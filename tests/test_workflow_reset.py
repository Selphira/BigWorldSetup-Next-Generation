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


def test_workflow_reset_keeps_the_installation_mode(state_manager: StateManager) -> None:
    config = state_manager.config
    config.quick_install.enabled = True
    config.quick_install.left_out_mods = ["demo"]
    config.install.batch_install = False
    config.selection.ignore_errors = True
    config.selected_game = "eet"

    state_manager.reset_workflow()

    config = state_manager.config
    assert config.quick_install.enabled
    assert config.quick_install.left_out_mods == []
    assert config.install.batch_install
    assert not config.selection.ignore_errors
    assert config.selected_game == "eet"
