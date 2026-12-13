"""Progress of a long file operation measured in bytes over all of its steps."""

from collections.abc import Callable

BACKUP_PROGRESS_SCALE = 1000  # progress steps reported over a whole operation


ProgressCallback = Callable[[str, int, int], None]


class ByteProgress:
    """Report the bytes processed by every step of an operation on a single scale.

    The callback receives (message, current, total) with a fixed total. It is only
    called when the message or the reported step changes, so hashing a large file
    moves the bar steadily without sending one report per chunk.
    """

    def __init__(self, callback: ProgressCallback) -> None:
        self._callback: ProgressCallback = callback
        self._total_bytes: int = 0
        self._done_bytes: int = 0
        self._message: str = ""
        self._last_report: tuple[str, int] | None = None

    def expect(self, total_bytes: int) -> None:
        """Set the bytes the whole operation will process, before any step advances."""
        self._total_bytes = total_bytes

    def show(self, message: str) -> None:
        self._message = message
        self._report()

    def advance(self, byte_count: int) -> None:
        self._done_bytes += byte_count
        self._report()

    def complete(self, message: str) -> None:
        self._total_bytes = max(self._total_bytes, 1)
        self._done_bytes = self._total_bytes
        self.show(message)

    def _report(self) -> None:
        current = 0
        if self._total_bytes:
            done_bytes = min(self._done_bytes, self._total_bytes)
            current = done_bytes * BACKUP_PROGRESS_SCALE // self._total_bytes

        report = (self._message, current)
        if report == self._last_report:
            return

        self._last_report = report
        self._callback(self._message, current, BACKUP_PROGRESS_SCALE)
