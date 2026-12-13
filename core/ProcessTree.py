"""A launched process together with every process it starts, killed as one."""

import contextlib
import os
from pathlib import Path
import signal
import subprocess
import threading

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    # Windows API values (winnt.h)
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
    PROCESS_SET_QUOTA = 0x0100
    PROCESS_TERMINATE = 0x0001
    KILLED_EXIT_CODE = 1

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            (name, ctypes.c_uint64)
            for name in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.CloseHandle.restype = wintypes.BOOL

    def _check(succeeded: object) -> None:
        if not succeeded:
            raise ctypes.WinError(ctypes.get_last_error())

    def _create_job() -> int:
        """Job whose processes all die once its last handle is closed."""
        job = _kernel32.CreateJobObjectW(None, None)
        _check(job)
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        try:
            _check(
                _kernel32.SetInformationJobObject(
                    job,
                    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                    ctypes.byref(limits),
                    ctypes.sizeof(limits),
                )
            )
        except OSError:
            _kernel32.CloseHandle(job)
            raise
        return job

    def _assign(job: int, pid: int) -> None:
        process = _kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
        _check(process)
        try:
            _check(_kernel32.AssignProcessToJobObject(job, process))
        finally:
            _kernel32.CloseHandle(process)


class ProcessTree:
    """Start a console process without window; it and its descendants end together.

    On Windows the process joins a job closed with this object, or by the system
    when the application dies: no WeiDU outlives the application to modify the
    game behind a resumed run. Elsewhere it leads a new session, killed as a group.
    """

    def __init__(self, cmd: list[str], cwd: Path):
        """Launch the process with piped standard streams.

        Raises:
            OSError: The process cannot start, or cannot be tied to the application
        """
        self._lock = threading.Lock()
        self._job: int | None = _create_job() if os.name == "nt" else None

        try:
            self.process = subprocess.Popen(
                cmd,
                cwd=str(cwd),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.PIPE,
                start_new_session=os.name != "nt",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                errors="replace",
                bufsize=1,
                text=True,
            )
        except BaseException:
            self._release_job()
            raise

        if self._job is not None:
            # Assigned right after the start: WeiDU starts no child within that time.
            try:
                _assign(self._job, self.process.pid)
            except BaseException:
                self.process.kill()
                self._release_job()
                raise

    def kill(self) -> None:
        """Kill the process and its descendants still running.

        Raises:
            OSError: The system refused
        """
        with self._lock:
            if self._job is not None:
                _check(_kernel32.TerminateJobObject(self._job, KILLED_EXIT_CODE))
            elif os.name != "nt":
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(self.process.pid, signal.SIGKILL)

    def close(self) -> None:
        """Kill what is still running and release the job; idempotent."""
        if os.name == "nt":
            self._release_job()
        else:
            self.kill()

    def _release_job(self) -> None:
        """Close the job; the system kills the processes it still holds."""
        with self._lock:
            job, self._job = self._job, None
        if job is not None:
            _kernel32.CloseHandle(job)
