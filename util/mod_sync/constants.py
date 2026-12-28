"""Locations and settings shared by the modules of mod_sync."""

from pathlib import Path

from constants import BASE_CATALOGUE_DIR, CATALOGUE_MODS_DIR_NAME, DEV_DIR, PROJECT_ROOT

# Definitions mod_sync writes, and its working files: default directory of the
# archives it downloads, files it extracts from them to read the TP2 and the INI,
# cache of the LCC pages, date and source of the last successful check of each mod,
# overrides decided by hand (pins, ignored LCC entries, forced names)
MOD_SYNC_DEFINITIONS_DIR: Path = BASE_CATALOGUE_DIR / CATALOGUE_MODS_DIR_NAME
MOD_SYNC_DEV_DIR: Path = DEV_DIR / "mod_sync"
MOD_SYNC_ARCHIVES_DIR: Path = MOD_SYNC_DEV_DIR / "archives"
MOD_SYNC_EXTRACTED_DIR: Path = MOD_SYNC_DEV_DIR / "extracted"
MOD_SYNC_LCC_CACHE_DIR: Path = MOD_SYNC_DEV_DIR / "lcc"
MOD_SYNC_SOURCE_CHECKS_FILE: Path = MOD_SYNC_DEV_DIR / "source_checks.json"
MOD_SYNC_RULE_REPORT_FILE: Path = MOD_SYNC_DEV_DIR / "rules_report.json"
MOD_SYNC_OVERRIDES_FILE: Path = MOD_SYNC_DEV_DIR / "overrides.json"

# FORBID_COMPONENT declarations of the TP2 that mean an installation order
MOD_SYNC_ORDER_FORBIDS_FILE = PROJECT_ROOT / "util" / "mod_sync" / "order_forbids.json"
MOD_SYNC_RULE_EXCLUSIONS_FILE = PROJECT_ROOT / "util" / "mod_sync" / "rule_exclusions.json"

# Setting of the UI language of the tool, apart from the application one
MOD_SYNC_LANGUAGE_SETTING = "language"

# Key of the LCC data of a mod listing all its archive links, kept or ignored
LCC_ARCHIVE_LINKS_KEY = "archive_links"
