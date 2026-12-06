"""Keyed jobs run one after another off the interface thread."""

import logging

from PySide6.QtCore import QThread, Signal

logger = logging.getLogger(__name__)


class SequentialJobWorker[JobT, ResultT](QThread):
    """Runs `_run_job` on each job in turn; a failed job is reported and the next one runs.

    Cancelling takes effect between two jobs: the job in progress is completed
    so that it never leaves a partial result.

    Signals:
        job_started: Key of the job and the job itself
        job_completed: Key of the job and its result
        job_failed: Key of the job and the error message
        all_completed: Every job ran, failed or was skipped by a cancellation
    """

    job_started = Signal(str, object)
    job_completed = Signal(str, object)
    job_failed = Signal(str, str)
    all_completed = Signal()

    # Failures logged without their traceback
    expected_errors: tuple[type[Exception], ...] = ()

    def __init__(self, jobs: dict[str, JobT]) -> None:
        super().__init__()
        self.jobs = jobs
        self._is_cancelled = False

    def run(self) -> None:
        try:
            self._run_jobs()
        except Exception as error:
            logger.error(f"Critical error in {type(self).__name__}: {error}")
        self.all_completed.emit()

    def cancel(self) -> None:
        """Skip the jobs not started yet."""
        self._is_cancelled = True

    def _run_job(self, job: JobT) -> ResultT:
        raise NotImplementedError

    def _run_jobs(self) -> None:
        for key, job in self.jobs.items():
            if self._is_cancelled:
                break

            self.job_started.emit(key, job)
            try:
                result = self._run_job(job)
            except Exception as error:
                logger.error(
                    f"Job {key} of {type(self).__name__} failed: {error}",
                    exc_info=not isinstance(error, self.expected_errors),
                )
                self.job_failed.emit(key, str(error))
            else:
                self.job_completed.emit(key, result)
