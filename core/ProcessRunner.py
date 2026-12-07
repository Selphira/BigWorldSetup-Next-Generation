"""WeiDU process execution, and the process a worker currently drives and stops."""

import codecs
from collections import deque
from collections.abc import Callable
import contextlib
import logging
import os
from pathlib import Path
import signal
import subprocess
import threading
import time

from core.weidu_types import ProcessResult

# Interval between two reads of the queued outputs, and size of each read of a stream
PROCESS_POLL_SECONDS = 0.05
PROCESS_READ_CHUNK_BYTES = 4096


logger = logging.getLogger(__name__)


def _ignore(*_args: object) -> None:
    """Default callback: the caller does not follow this event."""


class ProcessRunner:
    """Run one WeiDU process in the calling thread, forwarding its output as it arrives.

    The callbacks run in the thread that calls `run`; `send_input`, `stop` and
    `force_stop` may be called from any other thread meanwhile.
    """

    def __init__(
        self,
        cmd: list[str],
        cwd: Path,
        input_lines: list[str] | None = None,
        on_output: Callable[[str, str], None] = _ignore,
        on_error: Callable[[str], None] = _ignore,
    ):
        """Prepare the command.

        Args:
            cmd: Command line of the process
            cwd: Working directory of the process
            input_lines: Answers sent to stdin at startup
            on_output: Receives (text, stream type "stdout"/"stderr") as it arrives
            on_error: Receives the error that prevents starting or stopping the process
        """
        self.cmd = cmd
        self.cwd = cwd
        self.input_lines = input_lines or []
        self._on_output = on_output
        self._on_error = on_error
        self.process: subprocess.Popen | None = None
        self._stop_flag = False
        self._force_requested = threading.Event()
        self._stdout_lines: list[str] = []
        self._stderr_lines: list[str] = []
        self._lock = threading.Lock()

        # Outputs read by the reader threads, forwarded by the thread running the process
        self._output_queue: deque[tuple[str, str]] = deque()
        self._queue_lock = threading.Lock()

    def run(self) -> ProcessResult:
        """Execute the process with parallel stdout/stderr reading, until it exits.

        Returns:
            Outcome of the process; without exit code when it never started
        """
        launch_error = ""
        try:
            logger.debug("Starting process: %s", subprocess.list2cmdline(self.cmd))
            logger.debug("Working directory: %s", self.cwd)

            if self._stop_flag:
                return self._build_result(launch_error)
            self.process = subprocess.Popen(
                self.cmd,
                cwd=str(self.cwd),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.PIPE,
                start_new_session=os.name != "nt",
                errors="replace",
                bufsize=1,
                text=True,
            )

            logger.debug("Process started with PID: %s", self.process.pid)

            stdout_thread = threading.Thread(
                target=self._read_stream,
                args=(self.process.stdout, "stdout", self._stdout_lines),
                name="WeiDU-stdout",
                daemon=True,
            )

            stderr_thread = threading.Thread(
                target=self._read_stream,
                args=(self.process.stderr, "stderr", self._stderr_lines),
                name="WeiDU-stderr",
                daemon=True,
            )

            stdout_thread.start()
            stderr_thread.start()

            # Send pre-configured input lines immediately
            # TODO: It may not work in all cases. Using a pipe command may be necessary, but compatibility and thread management issues need to be considered...
            if self.input_lines:
                threading.Thread(target=self._send_initial_input, daemon=True).start()

            # Forward the queued outputs periodically from this thread
            while self.process.poll() is None:
                if self._force_requested.is_set():
                    self._force_requested.clear()
                    self._terminate_tree()
                if self._stop_flag and not self.process.stdin.closed:
                    self.process.stdin.close()
                self._emit_queued_outputs()
                time.sleep(PROCESS_POLL_SECONDS)

            # Wait for reader threads
            logger.debug("Waiting for reader threads to finish")
            stdout_thread.join(timeout=1.0)
            stderr_thread.join(timeout=1.0)

            # Emit remaining outputs
            self._emit_queued_outputs()

            logger.debug("Process completed with return code: %d", self.process.returncode)

            if self.process.stdin:
                self.process.stdin.close()

        except Exception as ex:
            logger.error("Process execution error: %s", ex)
            launch_error = str(ex)
            self._on_error(launch_error)

        return self._build_result(launch_error)

    def _build_result(self, launch_error: str) -> ProcessResult:
        """Join the captured output once; reader threads may still be appending."""
        with self._lock:
            stdout = "".join(self._stdout_lines)
            stderr = "".join(self._stderr_lines)
            logger.debug(
                "Captured %d stdout chunks, %d stderr chunks",
                len(self._stdout_lines),
                len(self._stderr_lines),
            )

        exit_code = self.process.returncode if self.process else None
        return ProcessResult(exit_code, stdout, stderr, launch_error)

    def _read_stream(self, stream, stream_name: str, buffer: list[str]):
        """Forward a process stream as it arrives, prompts without newline included."""
        try:
            decoder = codecs.getincrementaldecoder(stream.encoding)(errors="replace")
            while True:
                chunk = os.read(stream.fileno(), PROCESS_READ_CHUNK_BYTES)
                output = decoder.decode(chunk, final=not chunk)
                if output:
                    with self._lock:
                        buffer.append(output)
                    self._queue_output(output, stream_name)
                if not chunk:
                    break

        except Exception as e:
            logger.error("Error reading %s: %s", stream_name, e)

        finally:
            with contextlib.suppress(Exception):
                stream.close()

    def _send_initial_input(self) -> None:
        """Send pre-configured input lines at startup."""
        if not self.process or not self.process.stdin:
            logger.warning("Cannot send input: stdin not available")
            return

        try:
            # Small delay to let process start
            threading.Event().wait(0.2)

            for line in self.input_lines:
                self.send_input(line)
                threading.Event().wait(0.05)

        except Exception as e:
            logger.error(f"Error sending initial input: {e}")

    def _queue_output(self, text: str, stream_type: str):
        """Queue output for the thread running the process."""
        with self._queue_lock:
            self._output_queue.append((text, stream_type))

    def _emit_queued_outputs(self) -> None:
        """Forward queued outputs in arrival order, outside the lock.

        Holding the lock while forwarding would block the reader threads for as
        long as the output callback lasts.
        """
        with self._queue_lock:
            outputs, self._output_queue = self._output_queue, deque()

        for text, stream_type in outputs:
            self._on_output(text, stream_type)

    def send_input(self, text: str) -> bool:
        """Send a line to the process stdin; False when it cannot receive it."""
        if not self.process or not self.process.stdin or self.process.stdin.closed:
            return False

        try:
            self.process.stdin.write(text + "\n")
            self.process.stdin.flush()
            logger.debug("Sending input: %s", text)
            return True
        except Exception as e:
            logger.error("Failed to send input: %s", e)
            return False

    def stop(self):
        """Close stdin so that WeiDU ends at its next prompt or once its work is done."""
        self._stop_flag = True

    def force_stop(self) -> None:
        """Terminate the process tree after explicit confirmation."""
        self._force_requested.set()

    def _terminate_tree(self) -> None:
        """Kill WeiDU and its children; a partial modification may need a restore."""
        process = self.process
        if process is None or process.poll() is not None:
            return
        try:
            if os.name == "nt":
                command = Path(os.environ["SYSTEMROOT"]) / "System32" / "taskkill.exe"
                subprocess.run(
                    [str(command), "/PID", str(process.pid), "/T", "/F"],
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    check=True,
                    timeout=10,
                    capture_output=True,
                )
            else:
                os.killpg(process.pid, signal.SIGKILL)
        except (OSError, subprocess.SubprocessError) as error:
            if process.poll() is None:
                self._queue_output(str(error), "stderr")
                self._on_error(str(error))


class ActiveProcess:
    """Runner a worker currently drives, reachable from the interface thread.

    A stop requested before the runner is attached still stops it: the runner
    then ends without starting WeiDU, or closes its stdin as soon as it runs.
    """

    def __init__(self) -> None:
        self._runner: ProcessRunner | None = None
        self._stopped = False
        self._lock = threading.Lock()

    def attach(self, runner: ProcessRunner) -> None:
        """Make the runner the target of the next requests."""
        with self._lock:
            self._runner = runner
            if self._stopped:
                runner.stop()

    def detach(self) -> None:
        """Forget the runner once it has exited."""
        with self._lock:
            self._runner = None

    def stop(self) -> None:
        """Stop the current runner and every runner attached afterwards."""
        with self._lock:
            self._stopped = True
            if self._runner:
                logger.info("Stopping active runner")
                self._runner.stop()

    def force_stop(self) -> None:
        """Terminate the process tree of the current runner."""
        with self._lock:
            if self._runner:
                self._runner.force_stop()

    def is_live(self) -> bool:
        """Whether a WeiDU process is still running."""
        with self._lock:
            runner = self._runner
            return bool(runner and runner.process and runner.process.poll() is None)

    def send_input(self, text: str) -> bool:
        """Send a line to the current process; False when none can receive it."""
        with self._lock:
            if self._runner:
                return self._runner.send_input(text)
        logger.warning("No active runner to send input to")
        return False


class ProcessControlMixin:
    """Stop requests of a worker thread driving WeiDU processes one after another.

    Mixed in before QThread: the interface thread stops the worker and its
    current process through it.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)
        self.is_stopped = False
        self._process = ActiveProcess()

    def stop(self) -> None:
        """Stop after the current process; its stdin is closed to end any prompt."""
        self.is_stopped = True
        self._process.stop()

    def force_stop(self) -> None:
        """Terminate the WeiDU process tree after an explicit confirmation."""
        self._process.force_stop()

    def has_live_process(self) -> bool:
        """Whether a WeiDU process is still running."""
        return self._process.is_live()
