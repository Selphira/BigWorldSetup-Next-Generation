"""Typed installation configuration, its state file keys, the shared services and the thread owner."""

import json
from pathlib import Path
import threading

from PySide6.QtCore import QCoreApplication, QThread
import pytest

from core.InstallationConfig import InstallationConfig
from core.QuickInstallRunner import QuickInstallRunner
from core.StateManager import StateManager
from core.TaskRunner import TaskRunner
from tests.conftest import services_for

FORMER_CONFIGURATION = {
    "selected_game": "eet",
    "selected_components": ["demo:0"],
    "install_order": {"0": ["demo:0"], "1": []},
    "mod_selection_ignore_errors": True,
    "mod_selection_selected_languages": ["fr_FR"],
    "install_order_ignore_warnings": True,
    "installation_batch_install": False,
    "installation_type_quick_mode": True,
    "quick_install_left_out_mods": ["other"],
    "future_setting": {"kept": 1},
}


def test_former_state_keys_are_read_into_typed_options() -> None:
    config = InstallationConfig.from_dict(FORMER_CONFIGURATION)

    assert config.selected_game == "eet"
    assert config.install_order == {0: ["demo:0"], 1: []}
    assert config.selection.ignore_errors
    assert config.selection.selected_languages == ["fr_FR"]
    assert config.order.ignore_warnings
    assert not config.install.batch_install
    assert config.quick_install.enabled
    assert config.quick_install.left_out_mods == ["other"]
    assert config.unknown_settings == {"future_setting": {"kept": 1}}


def test_state_keys_are_written_back_unchanged() -> None:
    written = InstallationConfig.from_dict(FORMER_CONFIGURATION).to_dict()

    for key, value in FORMER_CONFIGURATION.items():
        if key != "install_order":
            assert written[key] == value
    # Options set to None are left out of the file
    assert "install_order_unmatched_order" not in written
    assert "mod_selection_catalogue_revision" not in written


def test_a_mistyped_setting_keeps_its_default(caplog: pytest.LogCaptureFixture) -> None:
    config = InstallationConfig.from_dict(
        {"installation_pause_on_error": "no", "selected_components": "demo:0"}
    )

    assert config.install.pause_on_error
    assert config.selected_components == []
    assert "installation_pause_on_error" in caplog.text


def test_written_configuration_is_a_copy() -> None:
    config = InstallationConfig(selected_components=["demo:0"])

    config.to_dict()["selected_components"].append("demo:1")

    assert config.selected_components == ["demo:0"]


def test_state_file_round_trip(state_manager: StateManager) -> None:
    state_manager.config.install.pause_on_warning = False
    state_manager.config.order.unmatched_order = {0: ["demo:0"]}
    state_manager.set_install_order({2: ["demo:0"]})
    assert state_manager.save_state()

    document = json.loads(Path(StateManager.STATE_FILE).read_text(encoding="utf-8"))
    assert document["configuration"]["installation_pause_on_warning"] is False

    reloaded = StateManager().config
    assert not reloaded.install.pause_on_warning
    assert reloaded.install_order == {2: ["demo:0"]}


def test_quick_and_custom_modes_share_the_sessions(
    state_manager: StateManager, tmp_path: Path
) -> None:
    services = services_for(state_manager, tmp_path)
    runner = QuickInstallRunner(state_manager, services)

    assert runner.downloads is services.downloads
    assert runner.extraction is services.extraction
    assert runner.installation is services.installation
    assert runner.backups is services.backups
    for session in (services.downloads, services.extraction, services.installation):
        assert session._start_thread == services.tasks.start


class _WaitingThread(QThread):
    def __init__(self) -> None:
        super().__init__()
        self.release = threading.Event()

    def run(self) -> None:
        self.release.wait(5)


@pytest.mark.parametrize("critical", [True, False])
def test_task_runner_keeps_its_threads_until_they_exit(qtbot, critical: bool) -> None:
    tasks = TaskRunner()
    # Like the application, the owner outlives the test until its thread has exited
    tasks.setParent(QCoreApplication.instance())
    thread = _WaitingThread()

    tasks.start(thread, critical=critical)

    assert thread.parent() is tasks
    assert tasks.is_running()
    assert tasks.has_critical_task() is critical

    thread.release.set()
    qtbot.waitUntil(lambda: not tasks.is_running(), timeout=5000)
    assert not tasks.has_critical_task()
