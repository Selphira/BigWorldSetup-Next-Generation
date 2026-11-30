from PySide6.QtWidgets import QProgressBar

from constants import PROGRESS_IDLE_FORMAT, PROGRESS_PERCENT_MAXIMUM


class TaskProgressBar(QProgressBar):
    """Progress bar of a page running a batch of jobs or a single long operation."""

    def start(self, total: int, text_format: str | None = None) -> None:
        """Count from zero up to total jobs, with a new text format if given."""
        self.setRange(0, total)
        self.setValue(0)
        if text_format is not None:
            self.setFormat(text_format)

    def extend(self, count: int) -> None:
        """Add jobs to the running batch."""
        self.setMaximum(self.maximum() + count)

    def advance(self) -> None:
        """Count one more finished job."""
        self.setValue(self.value() + 1)

    def start_busy(self) -> None:
        """Show an operation whose progress is not known."""
        self.setRange(0, 0)

    def start_percent(self) -> None:
        """Count percentages, as reported by show_ratio."""
        self.start(PROGRESS_PERCENT_MAXIMUM)

    def show_ratio(self, message: str, current: int, total: int) -> None:
        """Show a message with its percentage, or the message alone when total is unknown."""
        if total > 0:
            percent = int((current / total) * PROGRESS_PERCENT_MAXIMUM)
            self.setValue(percent)
            self.setFormat(f"{message} ({percent}%)")
        else:
            self.setFormat(message)

    def reset_idle(self) -> None:
        """Empty the bar and restore its plain percentage format."""
        self.setFormat(PROGRESS_IDLE_FORMAT)
        self.reset()
