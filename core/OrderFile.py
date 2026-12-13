"""Import and export of installation orders: JSON documents and WeiDU.log."""

import json
import logging
from pathlib import Path

from core.atomic_io import read_json, write_json_atomic
from core.ComponentReference import ComponentReference
from core.models.PauseEntry import PauseEntry
from core.WeiDULogParser import WeiDULogParser

logger = logging.getLogger(__name__)


class OrderFileError(Exception):
    """Raised when an order file cannot be read, parsed or written."""


# ============================================================================
# Import
# ============================================================================


def import_json(file_path: str | Path) -> dict[int, list[ComponentReference]]:
    """Import order from JSON file.

    Args:
        file_path: Path to JSON file

    Returns:
        Dict mapping sequence index to list of component references

    Raises:
        OrderFileError: If the file cannot be read or its format is invalid
    """
    logger.info(f"Importing order from JSON: {file_path}")

    try:
        data = read_json(Path(file_path))
    except FileNotFoundError as e:
        raise OrderFileError(f"File not found: {file_path}") from e
    except PermissionError as e:
        raise OrderFileError(f"Permission denied: {file_path}") from e
    except json.JSONDecodeError as e:
        raise OrderFileError(f"Invalid JSON: {e}") from e
    except Exception as e:
        raise OrderFileError(f"Error reading file: {e}") from e

    result = _parse_order(data)

    total_components = sum(len(refs) for refs in result.values())
    logger.info(
        f"Successfully imported {total_components} components from {len(result)} sequence(s)"
    )
    return result


def _parse_order(data: object) -> dict[int, list[ComponentReference]]:
    """Read the references of each sequence of an order document."""
    if not isinstance(data, dict):
        raise OrderFileError("Root must be an object")

    result: dict[int, list[ComponentReference]] = {}

    for key, value in data.items():
        try:
            seq_idx = int(key)
        except ValueError as e:
            raise OrderFileError(f"Invalid sequence key '{key}': must be an integer") from e

        if not isinstance(value, list):
            raise OrderFileError(f"Sequence {seq_idx} must be a list")

        try:
            result[seq_idx] = [ComponentReference.from_string(entry) for entry in value]
        except Exception as e:
            raise OrderFileError(
                f"Invalid component reference in sequence {seq_idx}: {e}"
            ) from e

    return result


def import_weidu_log(file_path: str | Path) -> list[ComponentReference]:
    """Import order from WeiDU.log file.

    Args:
        file_path: Path to WeiDU.log file

    Returns:
        Components of the log, in installation order

    Raises:
        OrderFileError: If the log is missing, unreadable or cannot be parsed
    """
    logger.info(f"Importing order from WeiDU.log: {file_path}")

    try:
        log_entries = WeiDULogParser().parse_file(file_path, strict=True)
        references = ComponentReference.from_string_list(log_entries.get_component_ids())
    except FileNotFoundError as e:
        raise OrderFileError(f"WeiDU.log not found: {file_path}") from e
    except (OSError, ValueError) as e:
        raise OrderFileError(f"Cannot read WeiDU.log {file_path}: {e}") from e
    except Exception as e:
        logger.error(f"Error parsing WeiDU.log: {e}", exc_info=True)
        raise OrderFileError(f"Failed to parse WeiDU.log: {e}") from e

    logger.info(f"Successfully imported {len(references)} components from WeiDU.log")
    return references


# ============================================================================
# Export
# ============================================================================


def export_json(order: dict[int, list[ComponentReference]], file_path: str | Path) -> None:
    """Export order to JSON file.

    The destination is replaced atomically: a failed write leaves any
    previous export intact instead of a truncated file.

    Args:
        order: Dict mapping sequence index to list of component references
        file_path: Path to output JSON file

    Raises:
        OrderFileError: If the file cannot be written
    """
    logger.info(f"Exporting order to JSON: {file_path}")

    data = {
        str(seq_idx): [str(reference) for reference in references]
        for seq_idx, references in order.items()
    }
    try:
        write_json_atomic(Path(file_path), data)
    except PermissionError as e:
        raise OrderFileError(f"Permission denied: {file_path}") from e
    except Exception as e:
        raise OrderFileError(f"Error writing file: {e}") from e

    total_components = sum(len(refs) for refs in order.values())
    logger.info(f"Successfully exported {total_components} components to {file_path}")


# ============================================================================
# Statistics
# ============================================================================


def order_statistics(order: dict[int, list[ComponentReference]]) -> dict[str, int]:
    """Count the sequences, entries, pauses and components of an order."""
    total_components = sum(len(references) for references in order.values())
    pauses = sum(
        1
        for references in order.values()
        for reference in references
        if PauseEntry.is_pause(reference.comp_key)
    )

    return {
        "sequence_count": len(order),
        "total_components": total_components,
        "pause_count": pauses,
        "component_count": total_components - pauses,
    }
