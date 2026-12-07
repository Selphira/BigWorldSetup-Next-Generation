"""Log file: INFO and above by default, DEBUG too on request."""

from collections.abc import Iterator
import logging
from pathlib import Path

import pytest

import main


@pytest.fixture
def root_logger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[logging.Logger]:
    """The root logger configured in a temporary folder; its handlers and level come back."""
    monkeypatch.setattr(main, "LOG_DIR", tmp_path)
    root = logging.getLogger()
    previous = (root.level, list(root.handlers))
    try:
        yield root
    finally:
        for handler in root.handlers:
            if handler not in previous[1]:
                handler.close()
        root.handlers[:] = previous[1]
        root.setLevel(previous[0])


def _logged_lines(tmp_path: Path) -> str:
    logging.getLogger("bws.test").debug("debug detail")
    logging.getLogger("bws.test").info("info step")
    for handler in logging.getLogger().handlers:
        handler.flush()
    return (tmp_path / main.LOG_FILE_NAME).read_text(encoding="utf-8")


def test_log_file_skips_debug_records_by_default(
    root_logger: logging.Logger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "DEBUG_LOG_ENABLED", False)

    main.setup_logging()
    lines = _logged_lines(tmp_path)

    assert "info step" in lines
    assert "debug detail" not in lines
    assert not root_logger.isEnabledFor(logging.DEBUG)


def test_log_file_keeps_debug_records_on_request(
    root_logger: logging.Logger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "DEBUG_LOG_ENABLED", True)

    main.setup_logging()

    assert "debug detail" in _logged_lines(tmp_path)
