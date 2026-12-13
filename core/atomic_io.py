"""JSON and text files: uniform reads, atomic replacement and setting aside unreadable ones."""

from collections.abc import Callable
from datetime import datetime
import glob
import json
import logging
import os
from pathlib import Path
import tempfile
import time
from typing import Any, TypeVar

# Unreadable persisted files are renamed "<name><suffix><timestamp>" for diagnosis
UNREADABLE_FILE_SUFFIX = ".unreadable-"
UNREADABLE_FILE_STAMP_FORMAT = "%Y%m%d-%H%M%S"

# Windows refuses access while an antivirus or the indexer briefly holds a file
SHARING_RETRY_ATTEMPTS = 5
SHARING_RETRY_DELAY_SECONDS = 0.1


logger = logging.getLogger(__name__)

DefaultT = TypeVar("DefaultT")
ResultT = TypeVar("ResultT")


def _retry_while_shared(operation: Callable[[], ResultT]) -> ResultT:
    """Run a file operation again while another process briefly holds the file."""
    for attempt in range(1, SHARING_RETRY_ATTEMPTS + 1):
        try:
            return operation()
        except PermissionError:
            if attempt == SHARING_RETRY_ATTEMPTS:
                raise
            time.sleep(SHARING_RETRY_DELAY_SECONDS * attempt)
    raise AssertionError("unreachable")


def read_json(path: Path) -> Any:
    """Content of a UTF-8 JSON file.

    Raises:
        OSError: The file cannot be read; FileNotFoundError when it is missing
        ValueError: The file is no valid JSON
    """
    return json.loads(_retry_while_shared(lambda: path.read_text(encoding="utf-8")))


def read_json_object(path: Path) -> dict[str, Any]:
    """Content of a JSON file holding an object; same errors as `read_json`."""
    content = read_json(path)
    if not isinstance(content, dict):
        raise ValueError(f"{path.name} is not a JSON object")
    return content


def read_json_or(path: Path, default: DefaultT, what: str) -> Any | DefaultT:
    """Content of a JSON file, `default` when it is missing or unreadable.

    Only an unreadable file is logged, described by `what`: a missing one is expected.
    """
    try:
        return read_json(path)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as error:
        logger.warning("Unreadable %s %s: %s", what, path, error)
        return default


def write_text_atomic(path: Path, text: str) -> None:
    """Flush a sibling temporary file before replacing the destination."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        _retry_while_shared(lambda: temporary.replace(path))
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_json_atomic(path: Path, value: object) -> None:
    """Replace a JSON file atomically, indented and keeping non-ASCII characters."""
    write_text_atomic(path, json.dumps(value, indent=2, ensure_ascii=False))


def set_aside_unreadable(path: Path) -> Path:
    """Rename an unreadable file next to itself, keeping it for diagnosis.

    Errors are propagated: each caller decides whether a failure is fatal.

    Returns:
        New path of the set-aside file
    """
    stamp = datetime.now().strftime(UNREADABLE_FILE_STAMP_FORMAT)
    target = path.with_name(f"{path.name}{UNREADABLE_FILE_SUFFIX}{stamp}")
    path.rename(target)
    return target


def set_aside_files(path: Path) -> list[Path]:
    """Files set aside for `path` by `set_aside_unreadable`, oldest first."""
    return sorted(path.parent.glob(f"{glob.escape(path.name)}{UNREADABLE_FILE_SUFFIX}*"))
