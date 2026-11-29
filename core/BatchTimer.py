"""Time taken by each component of a batch installed by a single WeiDU process."""

from collections.abc import Callable
import time


class BatchTimer:
    """Split the duration of one WeiDU process between the components it installs.

    A component lasts from its detected start to the start of the next one; the
    last one lasts until the process ends. A duration whose start or end was not
    detected stays unknown rather than being guessed.
    """

    def __init__(self, count: int, clock: Callable[[], float] = time.monotonic):
        """
        Args:
            count: Number of components launched by the process
            clock: Monotonic clock in seconds
        """
        self._clock = clock
        self._starts: list[float | None] = [None] * count
        self._end: float | None = None

    def start(self, index: int) -> None:
        """Record that WeiDU reached the component at this launch index."""
        if 0 <= index < len(self._starts) and self._starts[index] is None:
            self._starts[index] = self._clock()

    def stop(self) -> None:
        """Record that the process ended."""
        self._end = self._clock()

    def durations(self) -> list[float | None]:
        """Seconds taken by each component, in launch order."""
        ends = self._starts[1:] + [self._end]
        return [
            None if start is None or end is None else max(end - start, 0.0)
            for start, end in zip(self._starts, ends, strict=True)
        ]
