"""Translated texts describing a mod of the synchronization table and its result.

The run reports codes and arguments (status, reason, step, source, component
changes, review findings); these functions turn them into the texts of the
window language.
"""

from __future__ import annotations

from core.mod_definition.ComponentChanges import ComponentChanges
from core.TranslationManager import tr
from util.mod_sync.models.sync_progress import SyncStep
from util.mod_sync.models.sync_result import (
    ModSyncResult,
    ReviewFinding,
    SourceKind,
    SyncStatus,
)

# Separator of the parts of a message: its reason or changes, then its findings
MESSAGE_PARTS_SEPARATOR = "; "


def status_text(status: SyncStatus) -> str:
    return tr(f"mod_sync.status.{status.value}")


def step_text(step: SyncStep, percent: int | None = None) -> str:
    """Step of a mod in progress, with the progress of the step when reported."""
    step_name = tr(f"mod_sync.step.{step.value}")
    if percent is None:
        return step_name
    return tr("mod_sync.progress.step_percent", step=step_name, percent=percent)


def source_text(source: SourceKind | None) -> str:
    return tr(f"mod_sync.source.{source.value}") if source is not None else ""


def version_text(previous_version: str | None, result: ModSyncResult | None) -> str:
    """Stored version, or the change of version a created or updated mod received.

    Args:
        previous_version: Version of the stored definition, None for a new mod
        result: Result of the mod, None while it is not processed
    """
    if result is None or not result.status.wrote_definition:
        return previous_version or ""

    if not result.new_version_applied:
        return result.version or ""
    if result.previous_version is None:
        return tr("mod_sync.version.created", version=result.version)
    return tr(
        "mod_sync.version.changed", previous=result.previous_version, version=result.version
    )


def reason_text(result: ModSyncResult) -> str:
    """Why the mod ended with its status, followed by the untranslated cause if any."""
    reason = (
        tr(f"mod_sync.reason.{result.reason.value}", **result.reason_arguments)
        if result.reason is not None
        else ""
    )
    return _joined(reason, result.detail)


def result_message(result: ModSyncResult) -> str:
    """One-line message of a processed mod: its reason, else its component changes,
    followed by its review findings."""
    outcome = reason_text(result) or MESSAGE_PARTS_SEPARATOR.join(
        component_change_texts(result.component_changes)
    )
    return MESSAGE_PARTS_SEPARATOR.join(
        part for part in (outcome, *map(finding_text, result.review_findings)) if part
    )


def result_tooltip(result: ModSyncResult) -> str:
    """Message of a processed mod, one part per line, each finding followed by its page."""
    outcome = reason_text(result)
    lines = [outcome] if outcome else component_change_texts(result.component_changes)
    for finding in result.review_findings:
        lines.append(finding_text(finding))
        if finding.link:
            lines.append(finding.link)
    return "\n".join(lines)


def finding_text(finding: ReviewFinding) -> str:
    """Observation to review, its page left to the tooltip and the context menu."""
    return tr(f"mod_sync.review.{finding.kind.value}", **finding.arguments)


def component_change_texts(changes: ComponentChanges) -> list[str]:
    """One text per kind of component change to review."""
    sections = (
        ("added", changes.added),
        ("removed", changes.removed),
        ("kept_subs", changes.kept_subs),
    )
    return [
        tr(f"mod_sync.components.{kind}", components=", ".join(keys))
        for kind, keys in sections
        if keys
    ]


def _joined(*parts: str | None) -> str:
    """Join the non-empty parts of a message with the separator of the window language."""
    return tr("mod_sync.separator").join(part for part in parts if part)
