"""Translated texts describing a mod of the synchronization window and its result.

The run reports codes and arguments (status, reason, step, source, findings);
these functions turn them into the texts of the window language.
"""

from __future__ import annotations

import html

from core.mod_definition.ComponentChanges import ComponentChanges
from core.TranslationManager import tr
from util.mod_sync.models.source_check import SourceProvider
from util.mod_sync.models.sync_progress import ModEntry, SyncStep
from util.mod_sync.models.sync_result import (
    ModSyncResult,
    ReviewFinding,
    SourceKind,
    SyncStatus,
)

# Statuses whose new version was written to the definition
APPLIED_STATUSES = frozenset({SyncStatus.CREATED, SyncStatus.UPDATED})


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


def provider_text(provider: SourceProvider) -> str:
    return tr(f"mod_sync.provider.{provider.value}")


def version_text(previous_version: str | None, result: ModSyncResult | None) -> str:
    """Stored version, or the change of version a created or updated mod received.

    Args:
        previous_version: Version of the stored definition, None for a new mod
        result: Result of the mod, None while it is not processed
    """
    if result is None or result.status not in APPLIED_STATUSES:
        return previous_version or ""

    if not result.version or result.version == result.previous_version:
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
    """One-line message of a processed mod: its reason, else its component changes."""
    return reason_text(result) or "; ".join(component_change_texts(result.component_changes))


def finding_text(finding: ReviewFinding) -> str:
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


def mod_tooltip(entry: ModEntry, language: str, result: ModSyncResult | None) -> str:
    """Rich text describing a mod and, once processed, everything its result reports."""
    lines = [
        f"<b>{html.escape(entry.name_in(language))}</b> ({html.escape(entry.tp2_name)})",
    ]
    if version := version_text(entry.version, result):
        lines.append(html.escape(tr("mod_sync.details.version", version=version)))
    if result is None:
        return "<br>".join(lines)

    if result.source is not None:
        lines.append(
            html.escape(tr("mod_sync.details.source", source=source_text(result.source)))
        )

    status = status_text(result.status)
    reason = reason_text(result)
    lines.append(
        html.escape(
            tr("mod_sync.details.status_reason", status=status, reason=reason)
            if reason
            else tr("mod_sync.details.status", status=status)
        )
    )
    lines.extend(
        f"• {html.escape(finding_text(finding))}" for finding in result.review_findings
    )
    lines.extend(
        f"• {html.escape(text)}" for text in component_change_texts(result.component_changes)
    )
    return "<br>".join(lines)


def _joined(*parts: str | None) -> str:
    """Join the non-empty parts of a message with the separator of the window language."""
    return tr("mod_sync.separator").join(part for part in parts if part)
