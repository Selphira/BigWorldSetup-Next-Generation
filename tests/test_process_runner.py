"""WeiDU process execution: output, stop requests and the lifetime of the process tree."""

import locale
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from core.ProcessRunner import ProcessRunner
from core.weidu_types import ProcessResult

# Seconds a grandchild waits before proving it is still alive
GRANDCHILD_DELAY_SECONDS = 1.0
# Longest time a test lets a stuck process run
SAFETY_TIMEOUT_SECONDS = 10

# Encoding the runner decodes pipes with; the child writes raw bytes in it,
# whatever PYTHONIOENCODING says
PIPE_ENCODING = locale.getpreferredencoding(False)

# Taken before the suite forbids processes: only this interpreter is launched here
REAL_POPEN = subprocess.Popen


@pytest.fixture(autouse=True)
def real_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The process tree can only be proven with real processes."""
    monkeypatch.setattr(subprocess, "Popen", REAL_POPEN)


def python(script: str, *args: str) -> list[str]:
    return [sys.executable, "-c", script, *args]


def run_safely(runner: ProcessRunner) -> ProcessResult:
    """Run the process, killed if the test does not end it in time."""
    safety = threading.Timer(SAFETY_TIMEOUT_SECONDS, runner.force_stop)
    safety.start()
    try:
        return runner.run()
    finally:
        safety.cancel()


def test_prompt_is_received_and_stop_ends_it_by_closing_stdin(tmp_path: Path) -> None:
    script = (
        "import sys\n"
        "sys.stdout.buffer.write('Réponse ? '.encode(sys.argv[1]))\n"
        "sys.stdout.buffer.flush()\n"
        "sys.stdin.readline()\n"
    )
    received = []

    def stop_at_prompt(text: str, stream: str) -> None:
        received.append((text, stream))
        runner.stop()

    runner = ProcessRunner(python(script, PIPE_ENCODING), tmp_path, on_output=stop_at_prompt)
    result = run_safely(runner)

    assert received == [("Réponse ? ", "stdout")]
    assert result.exit_code == 0
    assert not runner.send_input("late answer")


def test_result_holds_whole_output_and_exit_code(tmp_path: Path) -> None:
    script = (
        "import sys\n"
        "sys.stdout.buffer.write('Installing\\nRéponse ? '.encode(sys.argv[1]))\n"
        "sys.stderr.buffer.write(b'oops\\n')\n"
        "sys.exit(3)\n"
    )
    result = run_safely(ProcessRunner(python(script, PIPE_ENCODING), tmp_path))
    assert result == ProcessResult(3, "Installing\nRéponse ? ", "oops\n")


def test_initial_answers_reach_the_process(tmp_path: Path) -> None:
    script = "import sys; print(sys.stdin.readline().strip() + sys.stdin.readline().strip())"
    runner = ProcessRunner(python(script), tmp_path, input_lines=["1", "2"])
    assert run_safely(runner).stdout.strip() == "12"


def test_launch_failure_is_reported_in_result(tmp_path: Path) -> None:
    errors = []
    runner = ProcessRunner([str(tmp_path / "missing.exe")], tmp_path, on_error=errors.append)

    result = runner.run()

    assert result.exit_code is None and result.launch_error
    assert errors == [result.launch_error]


def test_stop_requested_before_start_launches_nothing(tmp_path: Path) -> None:
    marker = tmp_path / "launched"
    runner = ProcessRunner(python("import sys; open(sys.argv[1], 'w')", str(marker)), tmp_path)
    runner.stop()
    assert runner.run() == ProcessResult(None, "", "")
    assert not marker.exists()


@pytest.mark.parametrize("ending", ["force stop", "process exits first"])
def test_no_descendant_outlives_the_run(tmp_path: Path, ending: str) -> None:
    proof = tmp_path / "grandchild-alive"
    grandchild = (
        "import pathlib, sys, time\n"
        f"time.sleep({GRANDCHILD_DELAY_SECONDS})\n"
        "pathlib.Path(sys.argv[1]).write_text('alive')\n"
    )
    child = (
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]])\n"
        "print('started', flush=True)\n"
        f"time.sleep({SAFETY_TIMEOUT_SECONDS if ending == 'force stop' else 0})\n"
    )

    def kill_once_started(text: str, _stream: str) -> None:
        if ending == "force stop" and "started" in text:
            runner.force_stop()

    runner = ProcessRunner(
        python(child, grandchild, str(proof)), tmp_path, on_output=kill_once_started
    )
    run_safely(runner)

    time.sleep(GRANDCHILD_DELAY_SECONDS * 1.5)
    assert not proof.exists()
