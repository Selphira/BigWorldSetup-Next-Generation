"""Platform of the machine, as the catalogue names it, and how it runs programs."""

from functools import cache
import os
from pathlib import Path
import platform
import stat

# Catalogue name of each operating system; an unknown one is treated as Windows
PLATFORM_BY_SYSTEM = {"windows": "windows", "linux": "linux", "darwin": "macos"}
DEFAULT_PLATFORM = "windows"
IS_WINDOWS: bool = os.name == "nt"
EXECUTABLE_SUFFIX: str = ".exe" if IS_WINDOWS else ""
EXECUTE_PERMISSIONS = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH


@cache
def current_platform() -> str:
    """Catalogue name of the platform the application runs on."""
    return PLATFORM_BY_SYSTEM.get(platform.system().lower(), DEFAULT_PLATFORM)


def is_program(path: Path) -> bool:
    """Whether a file is a program of the platform: a .exe on Windows, else executable."""
    if not path.is_file():
        return False
    if IS_WINDOWS:
        return path.suffix.lower() == EXECUTABLE_SUFFIX
    return not path.suffix and os.access(path, os.X_OK)


def make_executable(path: Path) -> None:
    """Allow a program to run outside Windows; an archive extraction loses that permission.

    Raises:
        OSError: The permission cannot be changed
    """
    if IS_WINDOWS:
        return
    mode = path.stat().st_mode
    if mode & EXECUTE_PERMISSIONS != EXECUTE_PERMISSIONS:
        path.chmod(mode | EXECUTE_PERMISSIONS)
