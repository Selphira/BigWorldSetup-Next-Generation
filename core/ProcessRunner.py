"""WeiDU process execution, and the process a worker currently drives and stops."""

import codecs
from collections.abc import Callable
import contextlib
import logging
import os
from pathlib import Path
import subprocess
import threading

from core.ProcessTree import ProcessTree
from core.weidu_types import ProcessResult

PROCESS_READ_CHUNK_BYTES = 4096

# Pauses letting WeiDU reach its first prompt, then read each answer
INITIAL_INPUT_DELAY_SECONDS = 0.2
INPUT_LINE_DELAY_SECONDS = 0.05

# Longest wait for the readers once the process tree is dead and its pipes closed
READER_JOIN_TIMEOUT_SECONDS = 10


logger = logging.getLogger(__name__)


def _ignore(*_args: object) -> None:
    """Default callback: the caller does not follow this event."""


class ProcessRunner:
    """Run one WeiDU process in the calling thread until it exits.

    `on_output` runs in the reader threads as the output arrives; `send_input`,
    `stop` and `force_stop` may be called from any other thread meanwhile.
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
        self._tree: ProcessTree | None = None
        self._stopped = False
        # Guards the process and its stdin against concurrent stop requests and inputs
        self._control_lock = threading.Lock()
        self._stdout_lines: list[str] = []
        self._stderr_lines: list[str] = []
        self._output_lock = threading.Lock()

    def run(self) -> ProcessResult:
        """Execute the process, reading stdout and stderr in parallel, until it exits.

        Whatever happens, the process tree is dead and its output read on return.

        Returns:
            Outcome of the process; without exit code when it never started
        """
        launch_error = ""
        threads: list[threading.Thread] = []
        try:
            with self._control_lock:
                if self._stopped:
                    return self._build_result(launch_error)
                logger.debug("Starting process: %s", subprocess.list2cmdline(self.cmd))
                logger.debug("Working directory: %s", self.cwd)
                self._tree = ProcessTree(self.cmd, self.cwd)
                self.process = self._tree.process
            logger.debug("Process started with PID: %s", self.process.pid)

            threads = [
                self._start_thread("stdout", self._read_stream, self.process.stdout, "stdout"),
                self._start_thread("stderr", self._read_stream, self.process.stderr, "stderr"),
            ]
            if self.input_lines:
                threads.append(self._start_thread("stdin", self._send_initial_input))

            self.process.wait()
            logger.debug("Process completed with return code: %d", self.process.returncode)

        except Exception as error:
            logger.error("Process execution error: %s", error)
            launch_error = str(error)
            self._on_error(launch_error)

        finally:
            self._close_stdin()
            if self._tree:
                self._tree.close()
            for thread in threads:
                thread.join(READER_JOIN_TIMEOUT_SECONDS)
                if thread.is_alive():
                    logger.warning("%s still running after the process ended", thread.name)

        return self._build_result(launch_error)

    @staticmethod
    def _start_thread(
        stream_name: str, target: Callable[..., None], *args: object
    ) -> threading.Thread:
        thread = threading.Thread(
            target=target, args=args, name=f"WeiDU-{stream_name}", daemon=True
        )
        thread.start()
        return thread

    def _build_result(self, launch_error: str) -> ProcessResult:
        """Join the captured output once; a late reader may still be appending."""
        with self._output_lock:
            stdout = "".join(self._stdout_lines)
            stderr = "".join(self._stderr_lines)

        exit_code = self.process.returncode if self.process else None
        return ProcessResult(exit_code, stdout, stderr, launch_error)

    def _read_stream(self, stream, stream_name: str) -> None:
        """Forward a process stream as it arrives, prompts without newline included."""
        buffer = self._stdout_lines if stream_name == "stdout" else self._stderr_lines
        try:
            decoder = codecs.getincrementaldecoder(stream.encoding)(errors="replace")
            while True:
                chunk = os.read(stream.fileno(), PROCESS_READ_CHUNK_BYTES)
                output = decoder.decode(chunk, final=not chunk)
                if output:
                    with self._output_lock:
                        buffer.append(output)
                    self._on_output(output, stream_name)
                if not chunk:
                    break

        except Exception as error:
            logger.error("Error reading %s: %s", stream_name, error)

        finally:
            with contextlib.suppress(Exception):
                stream.close()

    def _send_initial_input(self) -> None:
        """Send the pre-configured answers once WeiDU had time to ask."""
        # TODO: It may not work in all cases. Using a pipe command may be necessary, but compatibility and thread management issues need to be considered...
        pause = threading.Event()
        pause.wait(INITIAL_INPUT_DELAY_SECONDS)
        for line in self.input_lines:
            if not self.send_input(line):
                return
            pause.wait(INPUT_LINE_DELAY_SECONDS)

    def send_input(self, text: str) -> bool:
        """Send a line to the process stdin; False when it cannot receive it."""
        with self._control_lock:
            stdin = self.process.stdin if self.process else None
            if not stdin or stdin.closed:
                return False
            try:
                stdin.write(text + "\n")
                stdin.flush()
            except OSError as error:
                logger.error("Failed to send input: %s", error)
                return False
        logger.debug("Sending input: %s", text)
        return True

    def stop(self) -> None:
        """Close stdin so that WeiDU ends at its next prompt or once its work is done.

        Requested before the start, the process is not launched at all.
        """
        with self._control_lock:
            self._stopped = True
        self._close_stdin()

    def force_stop(self) -> None:
        """Kill WeiDU and its children; a partial modification may need a restore."""
        with self._control_lock:
            tree = self._tree
        if tree is None:
            return
        try:
            tree.kill()
        except OSError as error:
            logger.error("Could not kill the process tree: %s", error)
            self._on_error(str(error))

    def _close_stdin(self) -> None:
        with self._control_lock:
            if self.process and self.process.stdin and not self.process.stdin.closed:
                with contextlib.suppress(OSError):
                    self.process.stdin.close()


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
