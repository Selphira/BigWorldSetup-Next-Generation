"""Archive extraction utilities for mod synchronization.

This package provides:
- SelectiveExtractor: Extract only the files read when parsing
"""

from util.mod_sync.extractors.selective_extractor import SelectiveExtractor

__all__ = [
    "SelectiveExtractor",
]
