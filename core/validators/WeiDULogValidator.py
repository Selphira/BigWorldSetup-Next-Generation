"""Validation of a WeiDU.log chosen to reproduce an installation."""

import logging
from pathlib import Path

from core.TranslationManager import tr
from core.validators.FolderValidator import FolderValidator, ValidationResult
from core.WeiDULogParser import WeiDULogParser

logger = logging.getLogger(__name__)


class WeiDULogValidator(FolderValidator):
    """Validates that a path is a readable WeiDU.log listing at least one component."""

    def validate(self, path: str) -> ValidationResult:
        if not path:
            return False, tr("validation.file_required")

        log = Path(path)
        if not log.is_file():
            return False, tr("validation.file_not_exist")

        try:
            result = WeiDULogParser().parse_file(log, strict=True)
        except (OSError, ValueError) as error:
            logger.warning("Unreadable WeiDU.log %s: %s", log, error)
            return False, tr("validation.weidu_log_unreadable")

        if not result.entries:
            return False, tr("validation.weidu_log_empty")
        return True, ""
