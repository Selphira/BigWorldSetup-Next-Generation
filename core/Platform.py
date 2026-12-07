"""Platform of the machine, as the catalogue names it."""

from functools import cache
import platform

# Catalogue name of each operating system; an unknown one is treated as Windows
PLATFORM_BY_SYSTEM = {"windows": "windows", "linux": "linux", "darwin": "macos"}
DEFAULT_PLATFORM = "windows"


@cache
def current_platform() -> str:
    """Catalogue name of the platform the application runs on."""
    return PLATFORM_BY_SYSTEM.get(platform.system().lower(), DEFAULT_PLATFORM)
