"""Exclusive lock between application instances, held on an open file."""

import os
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl

# Windows locks a byte range: the first byte, even past the end of the empty file
LOCKED_BYTES = 1


class FileLock:
    """Non-blocking exclusive lock on a file, released by the system if the process dies.

    The lock file stays on disk: deleting it on release would let another
    instance lock a file that a third one then recreates and locks too.
    """

    def __init__(self, path: Path):
        self.path = path
        self._fd: int | None = None

    @property
    def is_locked(self) -> bool:
        """Whether this instance holds the lock."""
        return self._fd is not None

    def try_lock(self) -> bool:
        """Take the lock unless another holder has it; True when it is held.

        Raises:
            OSError: The lock file cannot be opened
        """
        if self._fd is not None:
            return True

        fd = os.open(self.path, os.O_RDWR | os.O_CREAT)
        try:
            if os.name == "nt":
                msvcrt.locking(fd, msvcrt.LK_NBLCK, LOCKED_BYTES)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        return True

    def unlock(self) -> None:
        """Release the lock if this instance holds it."""
        if self._fd is None:
            return

        fd, self._fd = self._fd, None
        try:
            if os.name == "nt":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, LOCKED_BYTES)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
