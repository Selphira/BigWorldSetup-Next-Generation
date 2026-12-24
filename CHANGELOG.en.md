# Changelog

## 1.0.1-beta

### Fixes

- [Selection] [Order] Importing a selection or an order from a JSON file works again, components of the order that are not selected are ignored.
- [Installation] The installation language of mods follows the whole priority order defined by the user.
- [Installation] Portraits of non-WeiDU mods are copied to the portraits folder (in the user directory for the Enhanced Editions) instead of override.

## 1.0.0-beta

### New features

- [General] Interface language chosen at first launch.
- [Simplified mode] **Simplified** installation mode based on one WeiDU.log per game, with a summary of the detected issues before the installation starts; the whole process can be run in a single click.
- [Selection] Missing mods already extracted in the game folder can be added to the catalogue.
- [Selection] Keep this component: searches for a compatible combination to resolve a selection conflict.
- [Selection] Detailed report when importing a selection.
- [Selection] New "Information" rule for components that adapt to the presence of another mod.
- [Order] Move commands on the order page: up, down, to top, to bottom, before or after a given row.
- [Order] One-click fix of order conflicts from the conflict panel.
- [Download] Progress, speed and remaining time of each download.
- [Download] Association of a manually downloaded archive, and acceptance of an archive that differs from the catalogue.
- [Installation] Support for non-WeiDU mods, which can be uninstalled like any other mod.
- [Installation] System notification when the installation awaits a decision or finishes.
- [Installation] Component table on the Installation page, with status, duration and number of attempts.
- [Installation] Uninstall, set aside or requeue a component during the installation.
- [Installation] "Launch the game" button at the end of the installation.

### Improvements

- [General] Catalogue update at startup no longer blocks the interface and can be skipped.
- [General] Translation coverage shown for partially translated languages.
- [General] Confirmation before quitting while a task is running.
- [General] Safer saving of progress.
- [General] Performance optimizations.
- [Configuration] Check of the game, download and backup folders: they can no longer overlap.
- [Catalogue] More accurate reading of TP2 files, including included files.
- [Catalogue] Rules declared in the TP2 and INI files of mods are taken into account.
- [Selection] Collapsible category panel, highlighted search and multi-author filter on the selection page.
- [Order] Numbered rows, automatic scrolling during drag and drop, clearer conflicts and circular dependencies reported on the order page.
- [Download] Automatic verification of existing archives.
- [Download] Resume of interrupted downloads and automatic retries.
- [Download] [Extraction] Clearer download and extraction error messages.
- [Extraction] Archive content checked before anything is written.
- [Extraction] Extraction of nested archives.
- [Extraction] Check of the expected components after extraction.
- [Installation] Installation can be resumed at any time, even after closing the application.
- [Installation] Component status established from WeiDU.log, the DEBUG file and the WeiDU exit code; when in doubt, the user is asked to decide.
- [Installation] WeiDU errors and warnings attached to the related component.
- [Backups] Backups verified on creation and on restoration.
- [Backups] Backup name and notes entered at creation.
- [Backups] Recovery of an interrupted restoration at the next startup.
- [Linux] Better detection of WeiDU, 7-Zip and mod programs.

### Fixes

- [General] Various bug fixes.
- [Download] A web page returned instead of an archive is no longer saved as an archive.
- [Installation] Stopping an installation also stops the programs launched by WeiDU.
- [Linux] Mod files found regardless of the case of their name.
- [Linux] Execute permissions restored after extraction.
