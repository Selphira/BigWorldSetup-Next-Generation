"""Installation configuration persisted in the state file, with the options of each step.

The options are grouped by subject. In the file they stay flat in the
configuration, under the keys the former page options used, so that existing
state files are read unchanged.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field, fields
import logging
import types
from typing import Any, Union, get_args, get_origin, get_type_hints

logger = logging.getLogger(__name__)

# Metadata of an option whose key does not follow the prefix of its group
JSON_KEY = "json_key"


@dataclass
class ValidationOptions:
    """Whether a step lets the user move on despite validation errors or warnings."""

    ignore_errors: bool = False
    ignore_warnings: bool = False


@dataclass
class SelectionOptions(ValidationOptions):
    """Options of the mod selection."""

    # None until the user chooses: the UI language is then offered
    selected_languages: list[str] | None = None
    # Catalogue the selection was made with, to report the changes of a newer one
    catalogue_revision: str | None = None


@dataclass
class OrderOptions(ValidationOptions):
    """Options of the installation order."""

    # Never read back: a copy of a saved order that could not be applied, to recover it
    unmatched_order: dict[int, list[str]] | None = None


@dataclass
class InstallOptions:
    """How the installation batches the components and when it pauses."""

    batch_install: bool = True
    pause_on_error: bool = True
    pause_on_warning: bool = True


@dataclass
class QuickInstallOptions:
    """Quick installation mode and the run it started."""

    enabled: bool = field(default=False, metadata={JSON_KEY: "installation_type_quick_mode"})
    # The quick installation page starts a new run once, when it is next shown
    start_requested: bool = False
    # Mods left out during the run, kept so that a resumed run reports them
    left_out_mods: list[str] = field(default_factory=list)
    # WeiDU.log entries set aside before the run, reported with it
    set_aside_entries: list[str] = field(default_factory=list)


# Prefix of the keys of each group of options in the configuration
OPTION_PREFIXES = {
    "selection": "mod_selection_",
    "order": "install_order_",
    "install": "installation_",
    "quick_install": "quick_install_",
}


@dataclass
class InstallationConfig:
    """Choices of the user that an installation is prepared from."""

    selected_game: str | None = None
    selected_components: list[str] = field(default_factory=list)
    game_folders: dict[str, str] = field(default_factory=dict)
    download_folder: str | None = None
    backup_folder: str | None = None
    languages_order: list[str] = field(default_factory=list)
    # Ordered "mod_id:comp_key" references by sequence index
    install_order: dict[int, list[str]] = field(default_factory=dict)

    selection: SelectionOptions = field(default_factory=SelectionOptions)
    order: OrderOptions = field(default_factory=OrderOptions)
    install: InstallOptions = field(default_factory=InstallOptions)
    quick_install: QuickInstallOptions = field(default_factory=QuickInstallOptions)

    # Settings this version does not know, written back as they were read
    unknown_settings: dict[str, Any] = field(default_factory=dict)

    def reset_workflow(self) -> None:
        """Forget the selection, the order and the options of the steps.

        The installation mode, the game, its folders and the languages order are kept.
        """
        self.selected_components = []
        self.install_order = {}
        self.selection = SelectionOptions()
        self.order = OrderOptions()
        self.install = InstallOptions()
        self.quick_install = QuickInstallOptions(enabled=self.quick_install.enabled)

    # ========================================
    # JSON
    # ========================================

    def to_dict(self) -> dict[str, Any]:
        """Flat copy of the configuration for the state file; options set to None are left out."""
        configuration: dict[str, Any] = dict(self.unknown_settings)
        for name in _plain_settings():
            configuration[name] = getattr(self, name)
        for group, prefix in OPTION_PREFIXES.items():
            options = getattr(self, group)
            for option in fields(options):
                value = getattr(options, option.name)
                if value is not None:
                    configuration[_option_key(option, prefix)] = value
        return copy.deepcopy(configuration)

    @classmethod
    def from_dict(cls, configuration: dict[str, Any]) -> InstallationConfig:
        """Rebuild the configuration; a missing or mistyped setting keeps its default."""
        remaining = dict(configuration)
        config = cls()
        for name in _plain_settings():
            _assign(config, name, remaining.pop(name, None), name)
        for group, prefix in OPTION_PREFIXES.items():
            options = getattr(config, group)
            for option in fields(options):
                key = _option_key(option, prefix)
                _assign(options, option.name, remaining.pop(key, None), key)

        config.install_order = _sequence_orders(config.install_order)
        config.unknown_settings = remaining
        return config


def _plain_settings() -> list[str]:
    """Settings stored under their own name: every field but the groups of options."""
    return [
        item.name
        for item in fields(InstallationConfig)
        if item.name not in OPTION_PREFIXES and item.name != "unknown_settings"
    ]


def _option_key(option: Any, prefix: str) -> str:
    return option.metadata.get(JSON_KEY, prefix + option.name)


def _assign(target: object, name: str, value: Any, key: str) -> None:
    """Set a setting read from the file when its type is the expected one."""
    if value is None:
        return
    expected = get_type_hints(type(target))[name]
    if _matches(value, expected):
        setattr(target, name, value)
    else:
        logger.warning("Setting %s ignored, unexpected value: %r", key, value)


def _matches(value: Any, expected: Any) -> bool:
    """Shallow type check of a JSON value: containers are not inspected."""
    origin = get_origin(expected)
    if origin in (Union, types.UnionType):
        return any(_matches(value, option) for option in get_args(expected))
    kind = origin or expected
    if kind is bool:
        return isinstance(value, bool)
    return isinstance(value, kind) and not isinstance(value, bool)


def _sequence_orders(install_order: dict[Any, list[str]]) -> dict[int, list[str]]:
    """Index the orders by sequence number: JSON stores the numbers as strings."""
    try:
        return {int(index): list(order) for index, order in install_order.items()}
    except (TypeError, ValueError):
        logger.warning("Installation order ignored, unexpected sequences: %r", install_order)
        return {}
